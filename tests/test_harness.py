import base64
import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pinax.agents import validate_agent, AgentError, load_agents
from pinax.briefings import BriefingStore
from pinax.cases import CaseStore, CaseError
from pinax.collate import build_facts
from pinax.grounding import validate_briefing, validate_field_report
from pinax.harness import extract_json, synthesise
from pinax.models import ModelError, model_available, resolve_model, select_model, validate_model
from pinax.reports import ReportStore, ReportError, ReportConflict
from pinax.scheduler import ModelSlot, SlotBusy

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def agent(aid="demo-agent", **extra):
    base = {
        "schema": 1, "id": aid, "name": aid.title(),
        "model": {"family": "minicpm5", "name": "MiniCPM5-1B"},
        "metrics": {"accuracy": {"unit": "ratio", "direction": "up"}},
    }
    base.update(extra)
    return base


def report(aid, rid, received_at, **extra):
    base = {
        "schema": 1, "id": rid, "agent": aid, "kind": "run", "summary": "a run happened",
        "received_at": received_at,
    }
    base.update(extra)
    return base


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ReportStore(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_report_is_validated_stored_and_reloaded(self):
        report, dup = self.store.add("demo", {
            "schema": 1, "kind": "eval", "summary": "eval200: 42% top-1",
            "metrics": {"accuracy": 0.42, "n": 200}, "outcome": "ok",
            "details": {"notes": "held out"},
        })
        self.assertFalse(dup)
        self.assertTrue(report["id"].startswith("r-"))
        again = ReportStore(self.root)
        loaded = again.get(report["id"])
        self.assertEqual(loaded["summary"], "eval200: 42% top-1")
        self.assertEqual(loaded["metrics"]["accuracy"], 0.42)

    def test_report_id_is_idempotent_and_conflict_is_rejected(self):
        first, _ = self.store.add("demo", {"schema": 1, "id": "fixed", "kind": "note", "summary": "hello"})
        same, dup = self.store.add("demo", {"schema": 1, "id": "fixed", "kind": "note", "summary": "hello"})
        self.assertTrue(dup)
        self.assertEqual(same["id"], first["id"])
        with self.assertRaises(ReportConflict):
            self.store.add("demo", {"schema": 1, "id": "fixed", "kind": "note", "summary": "different"})

    def test_same_report_id_for_another_agent_conflicts(self):
        self.store.add("demo", {"schema": 1, "id": "shared", "kind": "note", "summary": "hello"})
        with self.assertRaises(ReportConflict):
            self.store.add("other", {"schema": 1, "id": "shared", "kind": "note", "summary": "hello"})

    def test_bad_reports_are_rejected(self):
        bad = [
            {"schema": 1, "kind": "nope", "summary": "x"},
            {"schema": 1, "kind": "run", "summary": ""},
            {"schema": 1, "kind": "run", "summary": "x", "metrics": {"accuracy": True}},
            {"schema": 1, "kind": "run", "summary": "x", "metrics": {"accuracy": float("nan")}},
            {"schema": 1, "kind": "run", "summary": "x", "wut": 1},
            {"schema": 1, "kind": "run", "summary": "x", "outcome": "great"},
        ]
        for payload in bad:
            with self.subTest(payload=payload):
                with self.assertRaises(ReportError):
                    self.store.add("demo", payload)

    def test_corrupt_file_is_skipped_with_a_warning(self):
        bad_dir = self.root / "data" / "reports" / "demo"
        bad_dir.mkdir(parents=True)
        (bad_dir / "broken.json").write_text("{not json")
        store = ReportStore(self.root)
        self.assertEqual(store.count(), 0)
        self.assertTrue(store.warnings)


class GroundingTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {
            "F:a:metric:accuracy": {"id": "F:a:metric:accuracy", "agent": "a", "type": "fact",
                                    "text": "a accuracy latest 0.42 over 3 values", "values": [0.42, 3.0]},
            "R:r1": {"id": "R:r1", "agent": "a", "type": "report", "text": "eval report",
                     "values": [0.42]},
            "F:b:summary": {"id": "F:b:summary", "agent": "b", "type": "fact",
                            "text": "b summary", "values": [2.0]},
            "S:run1": {"id": "S:run1", "agent": None, "type": "stage",
                       "text": "stage result for 0.42", "values": [0.42]},
        }

    def test_valid_briefing_blocks_are_kept(self):
        parsed = {
            "summary": {"text": "Accuracy is 42% across 3 evaluations.", "evidence": ["F:a:metric:accuracy"]},
            "observations": [{"text": "Agent a reports accuracy.", "evidence": ["R:r1"]}],
            "feedback": [{"agent": "a", "text": "Keep measuring accuracy.", "confidence": "medium",
                          "evidence": ["F:a:metric:accuracy"]}],
        }
        kept, errors = validate_briefing(parsed, self.evidence, {"a", "b"})
        self.assertEqual(errors, [])
        self.assertEqual(kept["feedback"][0]["agent"], "a")

    def test_uncited_and_unsupported_blocks_are_dropped(self):
        parsed = {
            "summary": {"text": "Accuracy is 99% now.", "evidence": ["F:a:metric:accuracy"]},
            "observations": [{"text": "No evidence.", "evidence": []},
                             {"text": "Unknown id.", "evidence": ["F:nope"]}],
            "feedback": [{"agent": "b", "text": "Use b.", "confidence": "high",
                          "evidence": ["F:a:metric:accuracy"]}],
        }
        kept, errors = validate_briefing(parsed, self.evidence, {"a", "b"})
        self.assertIsNone(kept["summary"])
        self.assertEqual(kept["observations"], [])
        self.assertEqual(kept["feedback"], [])
        self.assertTrue(any("not supported" in e for e in errors))
        self.assertTrue(any("must cite evidence for agent" in e for e in errors))

    def test_field_report_requires_titled_confident_findings_and_grounded_numbers(self):
        parsed = {
            "summary": {"text": "Two items were reviewed.", "evidence": ["F:b:summary"]},
            "findings": [{"title": "Finding", "text": "Accuracy 42%.", "confidence": "high",
                          "evidence": ["F:a:metric:accuracy"]}],
            "actions": [{"text": "Measure again.", "evidence": ["S:run1"]}],
            "open_questions": [{"text": "What changed?", "evidence": ["F:b:summary"]}],
        }
        kept, errors = validate_field_report(parsed, self.evidence)
        self.assertEqual(errors, [])
        self.assertEqual(kept["findings"][0]["title"], "Finding")
        bad = {"summary": {"text": "Two items.", "evidence": ["F:b:summary"]},
               "findings": [{"title": "Finding", "text": "Accuracy 99%.", "confidence": "high",
                             "evidence": ["F:a:metric:accuracy"]}],
               "actions": [], "open_questions": []}
        kept, errors = validate_field_report(bad, self.evidence)
        self.assertEqual(kept["findings"], [])
        self.assertTrue(errors)

    def test_negative_and_grouped_numbers_are_checked(self):
        evidence = {
            "F:neg": {"id": "F:neg", "agent": "a", "type": "fact", "text": "value 5", "values": [5.0]},
            "F:big": {"id": "F:big", "agent": "a", "type": "fact", "text": "count 1000", "values": [1000.0]},
        }
        parsed = {"summary": {"text": "The value is -5.", "evidence": ["F:neg"]},
                  "observations": [], "feedback": []}
        kept, errors = validate_briefing(parsed, evidence, {"a"})
        self.assertIsNone(kept["summary"])
        self.assertTrue(any("not supported" in e for e in errors))
        parsed = {"summary": {"text": "The count is 1,000.", "evidence": ["F:big"]},
                  "observations": [], "feedback": []}
        kept, errors = validate_briefing(parsed, evidence, {"a"})
        self.assertEqual(errors, [])
        self.assertEqual(kept["summary"]["text"], "The count is 1,000.")

    def test_field_action_must_cite_item_or_stage_evidence(self):
        evidence = {
            "D:intake": {"id": "D:intake", "agent": None, "type": "derived", "text": "2 items", "values": [2.0]},
            "I:item-1": {"id": "I:item-1", "agent": None, "type": "item", "text": "pH 6.4", "values": [6.4]},
        }
        parsed = {
            "summary": {"text": "Two items.", "evidence": ["D:intake"]},
            "findings": [],
            "actions": [{"text": "Do nothing.", "evidence": ["D:intake"]},
                        {"text": "Retest pH.", "evidence": ["I:item-1"]}],
            "open_questions": [],
        }
        kept, errors = validate_field_report(parsed, evidence)
        self.assertEqual(len(kept["actions"]), 1)
        self.assertEqual(kept["actions"][0]["evidence"], ["I:item-1"])
        self.assertTrue(any("item or stage evidence" in e for e in errors))

    def test_synthesis_retries_once_then_degrades_to_facts_only(self):
        good = json.dumps({
            "summary": {"text": "Accuracy is 42%.", "evidence": ["F:a:metric:accuracy"]},
            "observations": [], "feedback": [],
        })
        calls = []
        def call(messages):
            calls.append(messages)
            return "not json" if len(calls) == 1 else good
        result = synthesise(call, "briefing", self.evidence, {"note": "x"}, {"a", "b"})
        self.assertEqual(result["status"], "synthesised")
        self.assertEqual(result["attempts"], 2)

        calls.clear()
        def bad_call(messages):
            calls.append(messages)
            return "never json"
        result = synthesise(bad_call, "briefing", self.evidence, {"note": "x"}, {"a", "b"})
        self.assertEqual(result["status"], "facts-only")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(len(calls), 2)

    def test_extract_json_handles_fences(self):
        self.assertEqual(extract_json('```json\n{"a": 1}\n```'), {"a": 1})

    def test_extract_json_accepts_trailing_commentary(self):
        self.assertEqual(extract_json('{"a": 1}\n\nNote: done.'), {"a": 1})
        self.assertEqual(extract_json('Here is the result: {"a": {"b": 2}} trailing'), {"a": {"b": 2}})


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def remote(mid="remote-eval", priority=100, key_env="TEST_REMOTE_KEY", roles=None):
        return {
            "schema": 1, "id": mid, "name": "Remote Evaluator", "family": "minicpm5",
            "roles": roles or ["curator", "evaluator"], "priority": priority,
            "provider": {
                "type": "openai-compatible", "base_url": "https://api.example.com/v1",
                "served_as": "RemoteModel", "api_key_env": key_env,
                "sampling": {"temperature": 0.2, "chat_template_kwargs": {"enable_thinking": False}},
            },
        }

    @staticmethod
    def local(mid="local-fallback", priority=10, roles=None):
        return {
            "schema": 1, "id": mid, "name": "Local", "family": "minicpm5",
            "roles": roles or ["curator"], "priority": priority, "artifacts": [],
            "launch": {
                "api": "http://127.0.0.1:9999/v1",
                "processes": [{"name": "server", "argv": ["true"]}],
            },
        }

    def test_remote_provider_manifest_is_valid(self):
        validate_model(self.remote())
        validate_model(self.local())
        resolved = resolve_model(self.remote(), self.root)
        self.assertEqual(resolved["provider"], "openai-compatible")
        self.assertTrue(resolved["installed"])
        self.assertEqual(resolved["processes"], [])
        self.assertEqual(resolved["api"], "https://api.example.com/v1")

    def test_bad_provider_manifests_are_rejected(self):
        base = self.remote()
        bad = []
        for mutate in (
            lambda m: m["provider"].update(type="something-else"),
            lambda m: m["provider"].update(base_url="ftp://example.com"),
            lambda m: m["provider"].update(base_url="http://example.com/v1"),
            lambda m: m["provider"].update(base_url="https://user:pass@example.com/v1"),
            lambda m: m["provider"].update(base_url="https://example.com/v1?x=1"),
            lambda m: m["provider"].update(api_key_env="lowercase"),
            lambda m: m.update(launch={"api": "http://127.0.0.1:1/v1", "processes": [{"name": "x", "argv": ["x"]}]}),
            lambda m: m.update(artifacts=[{"id": "a", "label": "A", "kind": "model", "path": "a", "url": "https://x/a"}]),
            lambda m: m.update(roles=["Bad Role"]),
            lambda m: m.update(priority="high"),
            lambda m: m.update(unknown=1),
        ):
            candidate = json.loads(json.dumps(base))
            mutate(candidate)
            bad.append(candidate)
        for candidate in bad:
            with self.subTest(candidate=candidate):
                with self.assertRaises(ModelError):
                    validate_model(candidate)

    def test_priority_availability_roles_and_override(self):
        models = {"remote-eval": self.remote(), "local-fallback": self.local()}
        # A key alone never makes a remote role eligible: PINAX_REMOTE_ROLES
        # defaults to empty, so selection stays local.
        chosen, reason = select_model(models, self.root, "curator", env={"TEST_REMOTE_KEY": "set"})
        self.assertEqual(chosen, "local-fallback")
        self.assertIn("PINAX_REMOTE_ROLES", reason)
        allowed = {"TEST_REMOTE_KEY": "set", "PINAX_REMOTE_ROLES": "curator,evaluator"}
        chosen, reason = select_model(models, self.root, "curator", env=allowed)
        self.assertEqual(chosen, "remote-eval")
        self.assertIn("priority 100", reason)
        chosen, _ = select_model(models, self.root, "curator", override="local-fallback", env=allowed)
        self.assertEqual(chosen, "local-fallback")
        chosen, _ = select_model(models, self.root, "evaluator", env=allowed)
        self.assertEqual(chosen, "remote-eval")
        # An override naming a remote model whose role is not allowed gets no
        # model and never falls through to normal selection.
        chosen, reason = select_model(models, self.root, "curator", override="remote-eval",
                                      env={"TEST_REMOTE_KEY": "set"})
        self.assertIsNone(chosen)
        self.assertIn("rejected", reason)
        self.assertIn("PINAX_REMOTE_ROLES", reason)
        chosen, _ = select_model(models, self.root, "nobody", env=allowed)
        self.assertIsNone(chosen)

    def test_uninstalled_managed_model_is_not_available(self):
        model = self.local()
        model["artifacts"] = [{"id": "w", "label": "Weights", "kind": "model", "path": "w.gguf",
                               "bytes": 10, "url": "https://example.com/w.gguf"}]
        available, detail = model_available(model, self.root, env={})
        self.assertFalse(available)
        self.assertIn("not installed", detail)


class CollateTests(unittest.TestCase):
    def test_facts_and_evidence_are_computed(self):
        agents = {"a": agent("a"), "b": agent("b"), "c": agent("c")}
        reports = [
            report("a", "r1", (NOW - timedelta(hours=3)).isoformat(),
                   metrics={"accuracy": 0.4}, errors=[{"code": "photo_gate", "message": "dark", "count": 2}]),
            report("a", "r2", (NOW - timedelta(hours=2)).isoformat(),
                   metrics={"accuracy": 0.5}, errors=[{"code": "photo_gate", "message": "dark", "count": 1}],
                   feedback_on=["fb-x-01"]),
            report("b", "r3", (NOW - timedelta(hours=1)).isoformat(), kind="error",
                   summary="failed", outcome="failed",
                   errors=[{"code": "photo_gate", "message": "dark", "count": 1}]),
        ]
        facts, evidence = build_facts(reports, agents, NOW - timedelta(days=1), NOW,
                                      stale_hours=72, now=NOW)
        a = facts["agents"]["a"]
        self.assertEqual(a["reports"], 2)
        self.assertEqual(a["metrics"]["accuracy"]["latest"], 0.5)
        self.assertEqual(a["metrics"]["accuracy"]["mean"], 0.45)
        self.assertEqual(a["metrics"]["accuracy"]["trend"], "up")
        self.assertEqual(a["metrics"]["accuracy"]["assessment"], "improved")
        self.assertEqual(a["errors"][0]["count"], 3)
        self.assertEqual(a["feedback_followups"], {"fb-x-01": 1})
        self.assertFalse(a["stale"])
        self.assertTrue(facts["agents"]["c"]["stale"])
        self.assertFalse(facts["agents"]["b"]["stale"])
        self.assertIn("photo_gate", facts["cross_agent"]["shared_errors"])
        self.assertIn("F:a:metric:accuracy", evidence)
        self.assertIn("R:r2", evidence)
        metric_evidence = evidence["F:a:metric:accuracy"]
        self.assertIn("latest 0.5", metric_evidence["text"])
        self.assertIn("0.45", metric_evidence["text"])
        self.assertIn("improved", metric_evidence["text"])

    def test_undeclared_metric_gets_numbers_but_no_assessment(self):
        agents = {"a": agent("a")}
        reports = [report("a", "r1", NOW.isoformat(), metrics={"odd_metric": 1}),
                   report("a", "r2", NOW.isoformat(), metrics={"odd_metric": 2})]
        facts, _ = build_facts(reports, agents, NOW - timedelta(days=1), NOW, stale_hours=72, now=NOW)
        metric = facts["agents"]["a"]["metrics"]["odd_metric"]
        self.assertEqual(metric["latest"], 2)
        self.assertIsNone(metric["assessment"])


class CaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = CaseStore(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_case_and_photo_item_are_stored_and_persisted(self):
        case = self.store.create({"title": "North paddock", "grower": "Sam", "site": "Block 2", "crop": "tomato"})
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
        item = self.store.add_item(case["id"], {
            "kind": "leaf_photo", "label": "Lower leaf", "captured_at": "2026-12-24T08:00:00Z",
            "data": {"crop": "tomato"}, "files": [{"name": "../../leaf.png",
                                                   "content_b64": base64.b64encode(png).decode()}],
        })
        self.assertEqual(item["files"][0]["name"], "leaf.png")
        self.assertEqual(item["files"][0]["sha256"], hashlib.sha256(png).hexdigest())
        reloaded = CaseStore(self.root).get(case["id"])
        self.assertEqual(reloaded["status"], "needs_run")
        self.assertEqual(reloaded["revision"], 1)
        self.assertTrue(self.store.item_path(case["id"], item).is_file())
        self.store.add_item(case["id"], {"kind": "note", "data": {"text": "Leaves curl at midday"}})
        self.assertEqual(self.store.get(case["id"])["revision"], 2)

    def test_bad_items_are_rejected(self):
        case = self.store.create({"title": "Case"})
        bad = [
            {"kind": "leaf_photo"},  # no image
            {"kind": "note", "data": {}},  # no text
            {"kind": "question", "data": {"text": "?", "country": "australia"}},
            {"kind": "soil_test"},  # no data or file
            {"kind": "leaf_photo", "files": [{"name": "x.png", "content_b64": base64.b64encode(b"not an image").decode()}]},
            {"kind": "note", "data": {"text": "x"}, "extra": 1},
        ]
        for payload in bad:
            with self.subTest(payload=payload):
                with self.assertRaises(CaseError):
                    self.store.add_item(case["id"], payload)


class SchedulerTests(unittest.TestCase):
    def test_jobs_run_one_at_a_time_and_interactive_reader_is_evicted(self):
        from pinax.jobs import JobManager
        jobs = JobManager()
        evicted = []
        slot = ModelSlot(evict=lambda owner: evicted.append(owner))
        try:
            slot.acquire_interactive("reader-a")
            with self.assertRaises(SlotBusy):
                slot.acquire_interactive("reader-b")
            timeline = []
            def fn(job):
                timeline.append(("start", job.id))
                time.sleep(0.05)
                timeline.append(("end", job.id))
                job.finish("succeeded", phase="done")
            j1 = jobs.create("case1", "case")
            j2 = jobs.create("case2", "case")
            slot.submit(j1, fn)
            slot.submit(j2, fn)
            deadline = time.time() + 5
            while (j1.state == "running" or j2.state == "running") and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(evicted, ["reader-a"])
            self.assertEqual([x[0] for x in timeline], ["start", "end", "start", "end"])
            self.assertEqual([x[1] for x in timeline], [j1.id, j1.id, j2.id, j2.id])
            self.assertFalse(slot.snapshot()["busy"])
            slot.acquire_interactive("reader-c")
            self.assertTrue(slot.snapshot()["interactive"])
            slot.release_interactive("reader-c")
            self.assertFalse(slot.snapshot()["busy"])
        finally:
            slot.shutdown()

    def test_snapshot_is_json_serializable_while_a_job_is_running(self):
        # Regression: /api/scheduler must be JSON-serializable while a job holds
        # the slot; the live Job object and queue closures stay internal.
        from pinax.jobs import JobManager
        jobs = JobManager()
        slot = ModelSlot()
        block = threading.Event()
        try:
            j1 = jobs.create("a", "case")
            j2 = jobs.create("b", "evaluation")
            slot.submit(j1, lambda job: (block.wait(2), job.finish("succeeded")))
            slot.submit(j2, lambda job: job.finish("succeeded"))
            deadline = time.time() + 2
            snap = {}
            while time.time() < deadline:
                snap = slot.snapshot()
                if snap.get("busy"):
                    break
                time.sleep(0.01)
            self.assertTrue(snap.get("busy"))
            self.assertEqual(snap["current"]["owner"], j1.id)
            self.assertNotIn("job", snap["current"])
            encoded = json.dumps(snap)
            self.assertIn(j2.id, encoded)
            self.assertNotIn("object at 0x", encoded)
            block.set()
            deadline = time.time() + 2
            while j1.state == "running" and time.time() < deadline:
                time.sleep(0.01)
            self.assertFalse(slot.snapshot()["busy"])
        finally:
            block.set()
            slot.shutdown()

    def test_queued_job_can_be_cancelled(self):
        from pinax.jobs import JobManager
        jobs = JobManager()
        slot = ModelSlot()
        try:
            block = threading.Event()
            j1 = jobs.create("a", "case")
            j2 = jobs.create("b", "case")
            slot.submit(j1, lambda job: (block.wait(2), job.finish("succeeded")))
            slot.submit(j2, lambda job: job.finish("succeeded"))
            time.sleep(0.05)
            self.assertTrue(slot.cancel(j2.id))
            self.assertEqual(j2.state, "failed")
            self.assertIn("cancelled", j2.error)
            block.set()
            deadline = time.time() + 2
            while j1.state == "running" and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(j1.state, "succeeded")
        finally:
            slot.shutdown()


class BriefingStoreTests(unittest.TestCase):
    def test_feedback_lookup_and_reload(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            root = Path(tmp.name)
            store = BriefingStore(root)
            store.save({"id": "brief-1", "generated_at": "2026-12-24T00:00:00Z",
                        "agents": ["a"], "synthesis": {"status": "synthesised"},
                        "feedback": [{"id": "fb-1-01", "agent": "a", "text": "hi", "evidence": ["F:a:summary"],
                                      "confidence": "medium"}]})
            again = BriefingStore(root)
            self.assertEqual(len(again.feedback_for("a")), 1)
            self.assertEqual(again.feedback_for("b"), [])
            self.assertEqual(again.get("brief-1")["id"], "brief-1")
            self.assertEqual(again.list()[0]["id"], "brief-1")
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
