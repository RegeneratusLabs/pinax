import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pinax.adapters import soil_read


class SoilReadRefusalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = SimpleNamespace(root=Path(self.tmp.name))
        self.stage = {"options": {"system": "regenerative", "profile": "default"}}
        self.case = {"id": "case-1", "crop": "tomato"}

    def tearDown(self):
        self.tmp.cleanup()

    def item(self, **extra):
        base = {"id": "item-1", "kind": "soil_test", "label": "North Paddock",
                "data": {}, "files": []}
        base.update(extra)
        return base

    def test_an_item_with_neither_data_nor_file_is_refused(self):
        result = soil_read(self.app, {}, self.stage, self.case, [self.item()])
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["errors"], [])
        finding = result["findings"][0]
        self.assertEqual(finding["data"]["refusal_code"], "soil_empty_item")
        self.assertNotIn("_ok", finding)

    def test_invalid_parameters_data_is_a_refusal(self):
        item = self.item(data={"parameters": 42})
        result = soil_read(self.app, {}, self.stage, self.case, [item])
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["findings"][0]["data"]["refusal_code"],
                         "soil_parameters_invalid")

    def test_parameters_records_become_canonical_csv_and_parse(self):
        from pinax.soil_ingest import canonical_from_data
        csv_text, source = canonical_from_data({"parameters": [
            {"parameter": "pH (H2O)", "unit": "units", "lor": "---",
             "values": {"North Paddock": 6.5, "South Block": 7.1}},
            {"parameter": "Exchangeable Calcium", "unit": "cmol+/kg",
             "values": {"North Paddock": 10.4, "South Block": 23.8}},
        ]})
        self.assertEqual(source, "data")
        self.assertIn("Client Sample ID:", csv_text)
        self.assertIn("pH (H2O)", csv_text)
        self.assertIn("Exchangeable Calcium", csv_text)
        from pinax.soil_engine import load_soilengine, soil_engine_dir
        root = Path(__file__).resolve().parent.parent
        engine = soil_engine_dir(root)
        if not ((engine / "soilengine/cli.py").is_file()
                and (engine / "profiles/default.json").is_file()):
            return
        mods = load_soilengine(root)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "coa.csv"
            path.write_text(csv_text, encoding="utf-8")
            coa = mods.eal.read_coa(str(path))
        self.assertEqual([s.sample_id for s in coa.samples], ["North Paddock", "South Block"])
        self.assertEqual(coa.samples[0].get("Exchangeable Calcium", "cmol+/kg").value, 10.4)


class SoilReadImageRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "scan.jpg"
        self.path.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
        self.app = SimpleNamespace(
            root=Path(__file__).resolve().parent.parent,
            cases=SimpleNamespace(item_path=lambda case_id, item: self.path),
        )
        self.stage = {"options": {"system": "regenerative", "profile": "default"}}
        self.case = {"id": "case-1", "crop": "tomato"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_image_without_operator_notes_is_refused_as_vision_unreadable(self):
        item = {"id": "item-1", "kind": "soil_test", "label": "Phone photo",
                "data": {}, "files": [{"name": "scan.jpg"}], "notes": ""}
        result = soil_read(self.app, {}, self.stage, self.case, [item])
        self.assertEqual(result["status"], "refused")
        refusal = result["findings"][0]["data"]
        self.assertEqual(refusal["refusal_code"], "vision_unreadable")
        self.assertIn("scan.jpg", refusal["where"])

    def test_operator_notes_route_marks_source_vision_and_spot_checks(self):
        from pinax.soil_engine import soil_engine_dir
        engine = soil_engine_dir(self.app.root)
        if not ((engine / "soilengine/cli.py").is_file()
                and (engine / "profiles/default.json").is_file()):
            self.skipTest("soilengine is not available (set PINAX_SOIL_DIR)")
        notes = (Path(__file__).resolve().parent / "fixtures"
                 / "example-soil-single-sample.csv").read_text()
        item = {"id": "item-1", "kind": "soil_test", "label": "Phone photo",
                "data": {}, "files": [{"name": "scan.jpg"}], "notes": notes}
        result = soil_read(self.app, {}, self.stage, self.case, [item])
        self.assertEqual(result["status"], "ok")
        finding = result["findings"][0]
        self.assertEqual(finding["data"]["source"], "vision")
        self.assertIn("spot-check", finding["text"])
        self.assertIn("Transcribed from an image", finding["text"])


if __name__ == "__main__":
    unittest.main()
