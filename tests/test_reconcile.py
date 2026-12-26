import json
import tempfile
import unittest
from pathlib import Path

from pinax.cases import CaseError, CaseNotFound, CaseStore
from pinax.util import now_iso


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dir = self.root / "data" / "cases"

    def tearDown(self):
        self.tmp.cleanup()

    def seed_case(self, case_id, status, runs=None, reports=None):
        d = self.dir / case_id
        (d / "runs").mkdir(parents=True)
        (d / "reports").mkdir(parents=True)
        run_ids = []
        for run in runs or []:
            (d / "runs" / f"{run['id']}.json").write_text(json.dumps(run))
            run_ids.append(run["id"])
        report_ids = []
        for report in reports or []:
            (d / "reports" / f"{report['id']}.json").write_text(json.dumps(report))
            report_ids.append(report["id"])
        case = {
            "schema": 1, "id": case_id, "title": "Seeded", "created_at": "2026-12-20T00:00:00Z",
            "updated_at": "2026-12-20T00:00:00Z", "revision": 1, "status": status,
            "items": [], "runs": run_ids, "reports": report_ids,
            "latest_report": report_ids[-1] if report_ids else None,
        }
        (d / "case.json").write_text(json.dumps(case))
        return case

    def test_stale_running_case_and_run_become_failed_with_reason(self):
        self.seed_case("case-stale", "running", runs=[
            {"id": "run-stale", "case_id": "case-stale", "status": "running",
             "stage_name": "Weed reading", "started_at": "2026-12-20T00:00:00Z"},
            {"id": "run-done", "case_id": "case-stale", "status": "ok",
             "stage_name": "Soil", "finished_at": "2026-12-20T00:01:00Z"},
        ])
        self.seed_case("case-complete", "complete", runs=[
            {"id": "run-ok", "case_id": "case-complete", "status": "ok", "finished_at": "2026-12-20T00:01:00Z"},
        ])
        store = CaseStore(self.root)
        stale = store.get("case-stale")
        self.assertEqual(stale["status"], "failed")
        self.assertIn("interrupted", stale["last_error"])
        self.assertIn("restarted", stale["last_error"])
        runs = {r["id"]: r for r in store.runs("case-stale")}
        self.assertEqual(runs["run-stale"]["status"], "failed")
        self.assertIn("interrupted", runs["run-stale"]["error"])
        self.assertIn("restarted", runs["run-stale"]["error"])
        self.assertIn("finished_at", runs["run-stale"])
        self.assertEqual(runs["run-done"]["status"], "ok")
        complete = store.get("case-complete")
        self.assertEqual(complete["status"], "complete")
        self.assertNotIn("last_error", complete)
        # the reconciliation is persisted, not just in memory
        raw = json.loads((self.dir / "case-stale" / "case.json").read_text())
        self.assertEqual(raw["status"], "failed")
        raw_run = json.loads((self.dir / "case-stale" / "runs" / "run-stale.json").read_text())
        self.assertEqual(raw_run["status"], "failed")
        # a second load is stable and does not rewrite the completed case
        again = CaseStore(self.root)
        self.assertEqual(again.get("case-stale")["status"], "failed")
        self.assertEqual(again.get("case-complete")["status"], "complete")

    def test_case_with_running_status_and_no_runs_is_reconciled(self):
        self.seed_case("case-bare", "running")
        store = CaseStore(self.root)
        self.assertEqual(store.get("case-bare")["status"], "failed")
        self.assertIn("run analysis again", store.get("case-bare")["last_error"])

    def test_get_report_only_returns_reports_belonging_to_the_case(self):
        report = {"id": "report-abc", "case_id": "case-a", "synthesis": {"status": "facts-only"}}
        self.seed_case("case-a", "complete", reports=[report])
        self.seed_case("case-b", "complete")
        store = CaseStore(self.root)
        self.assertEqual(store.get_report("case-a", "report-abc")["id"], "report-abc")
        with self.assertRaises(CaseError):
            store.get_report("case-b", "report-abc")
        with self.assertRaises(CaseError):
            store.get_report("case-a", "report-missing")
        with self.assertRaises(CaseNotFound):
            store.get_report("case-nope", "report-abc")
        # a listed report whose file is missing is not silently returned
        (self.dir / "case-a" / "reports" / "report-abc.json").unlink()
        with self.assertRaises(CaseError):
            CaseStore(self.root).get_report("case-a", "report-abc")


if __name__ == "__main__":
    unittest.main()
