import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pinax.soil_engine import load_soilengine, soil_engine_dir
from pinax.soil_verify import verify_coa

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"


def engine_available():
    engine = soil_engine_dir(ROOT)
    return ((engine / "soilengine/cli.py").is_file()
            and (engine / "profiles/default.json").is_file())


def verify_text(mods, text):
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "coa.csv"
        path.write_text(text, encoding="utf-8")
        return verify_coa(path, mods)


class SoilGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not engine_available():
            raise unittest.SkipTest("soilengine is not available (set PINAX_SOIL_DIR)")
        cls.mods = load_soilengine(ROOT)

    def test_the_three_fixtures_pass_the_gate(self):
        for name in ("example-soil-multi-sample.csv",
                     "example-soil-single-sample.csv",
                     "example-soil-no-texture-no-depth.csv"):
            with self.subTest(fixture=name):
                result = verify_coa(FIX / name, self.mods)
                self.assertEqual(result["status"], "ok")
                for sample in result["samples"]:
                    self.assertEqual(sample["status"], "ok", sample)
                    self.assertEqual(sample["checks"], 4)
                    self.assertNotIn("failures", sample)

    def test_a_mutated_digit_fails_and_names_the_row(self):
        text = (FIX / "example-soil-multi-sample.csv").read_text()
        mutated = text.replace(",<0.05,10.4,23.8,24", ",<0.05,104,23.8,24")
        self.assertNotEqual(mutated, text)
        result = verify_text(self.mods, mutated)
        self.assertEqual(result["status"], "failed")
        failed = result["samples"][0]
        self.assertEqual(failed["sample"], "North Paddock")
        self.assertEqual(failed["status"], "failed")
        rows = {failure["row"] for failure in failed["failures"]}
        checks = {failure["check"] for failure in failed["failures"]}
        self.assertIn("Exchangeable Calcium / mg/kg", rows)
        self.assertIn("unit_triplet", checks)
        for failure in failed["failures"]:
            self.assertIn("value", failure)
            self.assertIn("expected", failure)
        # The untouched samples in the same certificate still pass.
        self.assertEqual([s["status"] for s in result["samples"][1:]], ["ok", "ok"])

    def test_a_mutated_kg_ha_triplet_fails_the_unit_row(self):
        text = (FIX / "example-soil-multi-sample.csv").read_text()
        # Change only the first sample's reported kg/ha for Ca.
        mutated = text.replace(",5200,11900,12000", ",9999,11900,12000")
        result = verify_text(self.mods, mutated)
        self.assertEqual(result["status"], "failed")
        failures = result["samples"][0]["failures"]
        self.assertTrue(any(f["check"] == "unit_triplet"
                            and f["row"] == "Exchangeable Calcium / kg/ha"
                            for f in failures), failures)

    def test_per_sample_derived_factors_pass_the_gate(self):
        text = (FIX / "example-soil-multi-sample.csv").read_text()
        # South Block uses its own derived factor (2.175) instead of 2.5.
        replacements = {
            ",5200,11900,12000": ",5200,10353,12000",
            ",1020,1839,360": ",1020,1600.8,360",
            ",526.5,1862.2,390": ",526.5,1620.375,390",
            ",80.5,166.7,920": ",80.5,145.725,920",
        }
        for old, new in replacements.items():
            self.assertIn(old, text)
            text = text.replace(old, new)
        result = verify_text(self.mods, text)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual([s["status"] for s in result["samples"]], ["ok", "ok", "ok"])

    def test_a_single_kg_ha_pair_is_skipped_rather_than_reconciled_with_itself(self):
        text = (FIX / "example-soil-single-sample.csv").read_text()
        text = text.replace("** Rayment & Lyons 18F1,Exchangeable Calcium,kg/ha,<22,4260",
                            "** Rayment & Lyons 18F1,Exchangeable Calcium,kg/ha,<22,999999")
        for old_line, new_line in (
            ("** Rayment & Lyons 18F1,Exchangeable Magnesium,kg/ha,<2,1990",
             "** Rayment & Lyons 18F1,Exchangeable Magnesium,kg/ha,<2,---"),
            ("** Rayment & Lyons 18F1,Exchangeable Potassium,kg/ha,<112,160",
             "** Rayment & Lyons 18F1,Exchangeable Potassium,kg/ha,<112,---"),
            ("** Rayment & Lyons 18F1,Exchangeable Sodium,kg/ha,<33,372",
             "** Rayment & Lyons 18F1,Exchangeable Sodium,kg/ha,<33,---"),
        ):
            self.assertIn(old_line, text)
            text = text.replace(old_line, new_line)
        result = verify_text(self.mods, text)
        self.assertEqual(result["status"], "ok", result)
        sample = result["samples"][0]
        self.assertEqual(sample["checks"], 4)
        self.assertFalse(any(f["row"].endswith("/ kg/ha")
                             for f in sample.get("failures", [])))

    def test_an_unreadable_cell_fails_plausibility(self):
        header = "Parameter,Unit,Method Reference,LOR,---\n"
        csv_text = header + 'Exchangeable Calcium,cmol+/kg,** RL,<0.05,"1,23,4"\n'
        result = verify_text(self.mods, csv_text)
        self.assertEqual(result["status"], "failed")
        failures = result["samples"][0]["failures"]
        self.assertTrue(any(f["check"] == "plausibility"
                            and f["row"] == "Exchangeable Calcium / cmol+/kg"
                            for f in failures), failures)

    def test_negative_and_over_max_readings_fail_plausibility(self):
        header = "Parameter,Unit,Method Reference,LOR,---\n"
        for raw in ("-5", "999999999999"):
            with self.subTest(raw=raw):
                csv_text = header + f"Exchangeable Calcium,cmol+/kg,** RL,<0.05,{raw}\n"
                result = verify_text(self.mods, csv_text)
                self.assertEqual(result["status"], "failed")
                failures = result["samples"][0]["failures"]
                self.assertTrue(any(f["check"] == "plausibility"
                                    and f["row"] == "Exchangeable Calcium / cmol+/kg"
                                    for f in failures), failures)

    def test_below_lor_does_not_fail_as_a_zero(self):
        header = "Parameter,Unit,Method Reference,LOR,---\n"
        csv_text = header + "Boron - CaCl2 extractable,mg/kg,** RL,<0.1,< 0.1\n"
        result = verify_text(self.mods, csv_text)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["samples"][0]["status"], "ok")

    def _read(self, coa_csv):
        from pinax.adapters import soil_read
        app = SimpleNamespace(root=ROOT)
        stage = {"options": {"system": "regenerative", "profile": "default"}}
        case = {"id": "case-1", "crop": "tomato"}
        item = {"id": "item-1", "kind": "soil_test", "label": "North Paddock",
                "data": {"coa_csv": coa_csv}, "files": []}
        return soil_read(app, {}, stage, case, [item])

    def test_plant_tissue_file_is_refused_not_coerced(self):
        result = self._read((FIX / "example-plant-tissue.csv").read_text())
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["errors"], [])
        finding = result["findings"][0]
        self.assertEqual(finding["data"]["refusal_code"], "soil_plant_tissue")
        self.assertNotIn("program", finding["data"])

    def test_a_failed_gate_refuses_the_sample_with_the_row_details(self):
        text = (FIX / "example-soil-multi-sample.csv").read_text()
        mutated = text.replace(",<0.05,10.4,23.8,24", ",<0.05,104,23.8,24")
        result = self._read(mutated)
        self.assertEqual(result["status"], "ok")  # two other samples still pass
        passed = [f for f in result["findings"] if "program" in f["data"]]
        self.assertEqual(len(passed), 2)
        gate = [f for f in result["findings"] if f["data"].get("verify", {}).get("status") == "failed"]
        self.assertEqual(len(gate), 1)
        data = gate[0]["data"]
        self.assertNotIn("program", data)
        self.assertNotIn("rule_codes", data)
        failure = data["verify"]["failures"][0]
        self.assertIn(failure["row"], gate[0]["text"])
        self.assertIn("value", failure)
        self.assertIn("expected", failure)

    def test_a_passing_sample_carries_verify_ok_and_checks(self):
        result = self._read((FIX / "example-soil-single-sample.csv").read_text())
        self.assertEqual(result["status"], "ok")
        finding = result["findings"][0]
        self.assertEqual(finding["data"]["verify"], {"status": "ok", "checks": 4})
        self.assertIn("program", finding["data"])


if __name__ == "__main__":
    unittest.main()
