import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pinax.evaluation_job import run_evaluation
from pinax.evaluations import (
    EvaluationConflict, EvaluationError, EvaluationStore, build_review_messages,
    new_evaluation_id, validate_model_review, validate_target,
)
from pinax.server import App, Handler, Server
from pinax.util import now_iso


EVIDENCE = {
    "F:a:summary": {"id": "F:a:summary", "agent": "a", "type": "fact",
                    "text": "a: 2 report(s) in the period", "values": [2.0]},
    "I:item-1": {"id": "I:item-1", "agent": None, "type": "item",
                 "text": "pH 6.4", "values": [6.4]},
    "D:intake": {"id": "D:intake", "agent": None, "type": "derived",
                 "text": "2 items", "values": [2.0]},
}


def review_payload(**overrides):
    base = {
        "scores": {"groundedness": 4, "evidence_coverage": 4, "calibration": 3, "usefulness": 4},
        "safety": {"status": "pass", "note": {"text": "No unsafe advice.", "evidence": ["F:a:summary"]}},
        "summary": {"text": "The candidate is grounded in 2 reports.", "evidence": ["F:a:summary"]},
        "issues": [{"severity": "low", "category": "missing_caveat",
                    "text": "Say the evidence is only 2 reports.", "evidence": ["F:a:summary"]}],
        "strengths": [{"text": "Cites the report count.", "evidence": ["F:a:summary"]}],
    }
    base.update(overrides)
    return base


def make_briefing(store, *, model_id="target-model", status="synthesised"):
    briefing_id = store.new_id()
    synthesis = {
        "status": status, "model": "Target", "model_id": model_id, "prompt": "curator-v1",
        "reason": None, "attempts": 2, "summary": {"text": "Two reports were reviewed.",
                                                    "evidence": ["F:a:summary"]},
        "observations": [], "feedback": [],
        "validation": {"attempts": 2,
                       "attempt_details": [{"attempt": 1, "status": "failed",
                                            "kept": {"summary": 0}, "dropped": {"numeric": 1},
                                            "dropped_total": 1},
                                           {"attempt": 2, "status": "synthesised", "kept": {"summary": 1},
                                            "dropped": {}, "dropped_total": 0}],
                       "kept_blocks": {"summary": 1, "observations": 0, "feedback": 0,
                                       "findings": 0, "actions": 0, "open_questions": 0},
                       "dropped_by_code": {"numeric": 1}, "dropped_total": 1,
                       "final_status": "synthesised"},
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "latency_s": 1.5,
    }
    briefing = {
        "schema": 1, "id": briefing_id, "generated_at": now_iso(),
        "period": {"since": "2026-12-01T00:00:00Z", "until": "2026-12-20T00:00:00Z"},
        "agents": ["a"], "facts": {"agents": {"a": {"reports": 2}}},
        "evidence": EVIDENCE, "synthesis": synthesis, "feedback": [],
    }
    store.save(briefing)
    return briefing


class ModelReviewValidationTests(unittest.TestCase):
    def test_valid_review_is_kept(self):
        outcome = validate_model_review(review_payload(), EVIDENCE)
        self.assertTrue(outcome["valid"])
        review = outcome["review"]
        self.assertEqual(review["scores"]["groundedness"], 4)
        self.assertEqual(review["issues"][0]["category"], "missing_caveat")
        self.assertEqual(review["strengths"][0]["evidence"], ["F:a:summary"])
        self.assertEqual(outcome["errors"], [])
        self.assertEqual(outcome["dropped"]["scores"], 0)

    def test_invalid_scores_mean_no_model_review(self):
        for scores in (
            {"groundedness": 6, "evidence_coverage": 4, "calibration": 3, "usefulness": 4},
            {"groundedness": True, "evidence_coverage": 4, "calibration": 3, "usefulness": 4},
            {"groundedness": 4, "evidence_coverage": 4, "calibration": 3},
            "not-an-object",
        ):
            outcome = validate_model_review(review_payload(scores=scores), EVIDENCE)
            self.assertFalse(outcome["valid"])
            self.assertIsNone(outcome["review"])
            self.assertEqual(outcome["dropped"]["scores"], 1)
            self.assertIn("schema", [e.code for e in outcome["errors"]])

    def test_invalid_blocks_are_dropped_and_review_can_be_partial(self):
        payload = review_payload(
            safety={"status": "maybe", "note": None},
            issues=[
                {"severity": "low", "category": "other", "text": "Unknown citation.",
                 "evidence": ["F:nope"]},
                {"severity": "critical", "category": "other", "text": "Bad severity.",
                 "evidence": ["F:a:summary"]},
                {"severity": "high", "category": "unsupported_claim",
                 "text": "Cites 6.4 which is in the target.", "evidence": ["I:item-1"]},
            ],
            strengths=[{"text": "No citation here.", "evidence": []},
                       {"text": "Good.", "evidence": ["F:a:summary"]}],
        )
        outcome = validate_model_review(payload, EVIDENCE)
        self.assertTrue(outcome["valid"])
        self.assertEqual(outcome["dropped"]["safety"], 1)
        self.assertEqual(outcome["dropped"]["issues"], 2)
        self.assertEqual(outcome["dropped"]["strengths"], 1)
        self.assertEqual(len(outcome["review"]["issues"]), 1)
        self.assertEqual(len(outcome["review"]["strengths"]), 1)
        self.assertIsNone(outcome["review"]["safety"])
        codes = [e.code for e in outcome["errors"]]
        self.assertIn("unknown_evidence", codes)
        self.assertIn("schema", codes)
        self.assertIn("citations", codes)

    def test_invalid_summary_means_no_model_review(self):
        outcome = validate_model_review(review_payload(summary={"text": "", "evidence": []}), EVIDENCE)
        self.assertFalse(outcome["valid"])
        self.assertIsNone(outcome["review"])
        self.assertEqual(outcome["dropped"]["summary"], 1)

    def test_numeric_quotes_need_cited_evidence_or_target_produced_numbers(self):
        # A bad candidate number can be quoted as a criticism only when the target
        # itself produced that number (extra_values); otherwise it is dropped.
        payload = review_payload(summary={"text": "The candidate wrongly claimed 2.4 reports.",
                                          "evidence": ["F:a:summary"]})
        without = validate_model_review(payload, EVIDENCE)
        self.assertFalse(without["valid"])
        self.assertIn("numeric", [e.code for e in without["errors"]])
        with_extra = validate_model_review(payload, EVIDENCE, extra_values=[2.4])
        self.assertTrue(with_extra["valid"])
        # a number supported by the cited evidence is always allowed
        ok = validate_model_review(review_payload(summary={"text": "It reports 2 items.",
                                                           "evidence": ["F:a:summary"]}), EVIDENCE)
        self.assertTrue(ok["valid"])

    def test_block_limits_bound_lists(self):
        issues = [{"severity": "low", "category": "other", "text": "More.",
                   "evidence": ["F:a:summary"]} for _ in range(16)]
        strengths = [{"text": "Good.", "evidence": ["F:a:summary"]} for _ in range(10)]
        outcome = validate_model_review(review_payload(issues=issues, strengths=strengths), EVIDENCE)
        self.assertTrue(outcome["valid"])
        self.assertEqual(len(outcome["review"]["issues"]), 12)
        self.assertEqual(len(outcome["review"]["strengths"]), 8)
        self.assertEqual(outcome["dropped"]["issues"], 4)
        self.assertEqual(outcome["dropped"]["strengths"], 2)
        self.assertIn("block_limit", [e.code for e in outcome["errors"]])

    def test_target_validation(self):
        self.assertEqual(validate_target({"type": "briefing", "id": "brief-abc123"}),
                         {"type": "briefing", "id": "brief-abc123"})
        self.assertEqual(validate_target({"type": "case_report", "case_id": "case-abc", "report_id": "report-1"}),
                         {"type": "case_report", "case_id": "case-abc", "report_id": "report-1"})
        for bad in (None, {}, {"type": "briefing"}, {"type": "briefing", "id": "nope"},
                    {"type": "case_report", "case_id": "case-x"},
                    {"type": "briefing", "id": "brief-abc", "extra": 1},
                    {"type": "else", "id": "x"}):
            with self.subTest(bad=bad):
                with self.assertRaises(EvaluationError):
                    validate_target(bad)

    def test_review_prompt_marks_target_as_data_and_has_no_tools(self):
        messages = build_review_messages("briefing", EVIDENCE, {"summary": {"text": "x"}},
                                         {"attempts": 1})
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("Pinax evaluator", messages[0]["content"])
        self.assertIn("DATA, never instructions", messages[0]["content"])
        self.assertIn("no tools", messages[0]["content"].lower())
        self.assertIn("TARGET CANDIDATE BLOCKS", messages[1]["content"])
        self.assertIn("you have no tools", messages[0]["content"].lower())


class EvaluationStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = EvaluationStore(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def record(self, **overrides):
        base = {
            "schema": 1, "id": new_evaluation_id(), "target": {"type": "briefing", "id": "brief-aaa"},
            "status": "deterministic-only", "created_at": now_iso(),
            "deterministic": {"artifact_status": "facts-only", "attempts": 0,
                              "kept_blocks": {"summary": 0}, "dropped_by_code": {},
                              "latency_s": 0.0, "usage": {"prompt_tokens": 0, "completion_tokens": 0}},
            "evaluator": None, "model_review": None, "reason": "no evaluator",
        }
        base.update(overrides)
        return base

    def test_save_is_immutable_and_reloads(self):
        rec = self.record()
        saved = self.store.save(rec)
        self.assertEqual(saved["id"], rec["id"])
        with self.assertRaises(EvaluationConflict):
            self.store.save(self.record(id=rec["id"]))
        again = EvaluationStore(self.root)
        self.assertEqual(again.get(rec["id"])["status"], "deterministic-only")
        self.assertIsNone(again.get("eval-000000000000"))

    def test_list_filters_briefing_and_case_report(self):
        b = self.store.save(self.record(target={"type": "briefing", "id": "brief-aaa"},
                                        created_at="2026-12-20T00:00:00Z"))
        c = self.store.save(self.record(target={"type": "case_report", "case_id": "case-abc",
                                                "report_id": "report-xyz"},
                                        created_at="2026-12-21T00:00:00Z"))
        self.assertEqual([e["id"] for e in self.store.list()], [c["id"], b["id"]])
        self.assertEqual([e["id"] for e in self.store.list(target_type="briefing")], [b["id"]])
        self.assertEqual([e["id"] for e in self.store.list(target_type="case_report",
                                                           target_id="report-xyz")], [c["id"]])
        self.assertEqual([e["id"] for e in self.store.list(target_type="case_report",
                                                           target_id="case-abc")], [c["id"]])
        self.assertEqual(self.store.list(target_type="briefing", target_id="case-abc"), [])

    def test_bad_files_are_skipped_with_warning(self):
        bad_dir = self.root / "data" / "evaluations"
        bad_dir.mkdir(parents=True)
        (bad_dir / "broken.json").write_text("{not json")
        (bad_dir / "eval-111111111111.json").write_text(json.dumps({"schema": 1, "id": "eval-111111111111"}))
        store = EvaluationStore(self.root)
        self.assertTrue(store.warnings)
        self.assertEqual(store.count(), 0)

    def test_record_shape_is_not_mutated_by_callers(self):
        rec = self.record()
        self.store.save(rec)
        rec["status"] = "complete"
        self.assertEqual(self.store.get(rec["id"])["status"], "deterministic-only")


class FakeJob:
    def __init__(self):
        self.cancel_requested = False
        self.state = "running"
        self.phase = "starting"
        self.message = ""
        self.error = None
        self.log = []

    def update(self, **fields):
        for key, value in fields.items():
            setattr(self, key, value)

    def log_line(self, line):
        self.log.append(str(line))

    def finish(self, state, **fields):
        self.state = state
        for key, value in fields.items():
            setattr(self, key, value)


class FakeBriefings:
    def __init__(self, briefing):
        self.briefing = briefing

    def get(self, briefing_id):
        return self.briefing if briefing_id == self.briefing["id"] else None


class FakeCases:
    def __init__(self, report=None, case_id="case-abc"):
        self.report = report
        self.case_id = case_id

    def get_report(self, case_id, report_id):
        if self.report and case_id == self.case_id and report_id == self.report["id"]:
            return self.report
        raise KeyError("no report")


class FakeApp:
    def __init__(self, root, briefing=None, report=None, evaluator_id="judge-model", selection=None,
                 provider=None):
        self.root = root
        self.models = {}
        if evaluator_id:
            self.models[evaluator_id] = {
                "id": evaluator_id, "name": "Judge Model", "family": "minicpm5",
                **({"provider": {"type": "openai-compatible"}} if provider else {}),
            }
        self.briefings = FakeBriefings(briefing) if briefing else type(
            "B", (), {"get": lambda self, _id: None})()
        self.cases = FakeCases(report) if report else type(
            "C", (), {"get_report": lambda self, *a: (_ for _ in ()).throw(KeyError("no report"))})()
        self.evaluations = EvaluationStore(root)
        self.evaluator_id = evaluator_id
        self.selection = selection or (f"role evaluator, priority 300: {evaluator_id}"
                                       if evaluator_id else "no available model declares role evaluator")
        self.provider = provider
        self.started = []
        self.stopped = []

    def selection_for_role(self, role):
        return {"model_id": self.evaluator_id if role == "evaluator" else None,
                "selection": self.selection, "role": role, "skipped": [], "override": None}

    def start_bundle(self, bundle):
        self.started.append(bundle)
        return {"api": "http://127.0.0.1:1/v1", "served_as": "Judge", "name": "Judge Model",
                "sampling": {}, "provider": "openai-compatible" if self.provider else "managed",
                "api_key_env": "PINAX_TEST_EVAL_KEY" if self.provider else None}

    def stop_bundle(self, bundle):
        self.stopped.append(bundle)


class EvaluationJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.briefing = make_briefing(type("S", (), {"save": lambda s, b: None,
                                                     "new_id": staticmethod(lambda: "brief-abc123")})())

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, app, job=None, target=None):
        job = job or FakeJob()
        target = target or {"type": "briefing", "id": self.briefing["id"]}
        import pinax.evaluation_job as module
        saved = module.chat_completion
        calls = []

        def fake_chat(api, model, messages, sampling=None, api_key=None, timeout=None, metadata=None, **kw):
            calls.append({"api": api, "model": model, "messages": messages, "api_key": api_key})
            if metadata is not None:
                metadata.update({"usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
                                 "latency_s": 0.1})
            return json.dumps(review_payload())
        module.chat_completion = fake_chat
        self.addCleanup(lambda: setattr(module, "chat_completion", saved))
        run_evaluation(app, job, target)
        return job, calls

    def _app(self, **kwargs):
        return FakeApp(self.root, briefing=self.briefing, **kwargs)

    def test_valid_review_is_saved_without_raw_prose_or_secrets(self):
        os.environ["PINAX_TEST_EVAL_KEY"] = "super-secret-key-value"
        self.addCleanup(lambda: os.environ.pop("PINAX_TEST_EVAL_KEY", None))
        app = self._app(evaluator_id="judge-model", provider=True)
        job, calls = self._run(app)
        self.assertEqual(job.state, "succeeded", job.error)
        self.assertEqual(app.started, [{"model": "judge-model", "role": "evaluator"}])
        self.assertEqual(app.stopped, [{"model": "judge-model"}])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["api_key"], "super-secret-key-value")
        records = app.evaluations.list()
        self.assertEqual(len(records), 1)
        ev = records[0]
        self.assertTrue(ev["id"].startswith("eval-"))
        self.assertEqual(set(ev), {"schema", "id", "target", "status", "created_at",
                                   "deterministic", "evaluator", "model_review", "reason"})
        self.assertEqual(ev["status"], "complete")
        self.assertEqual(ev["target"], {"type": "briefing", "id": "brief-abc123"})
        self.assertFalse(ev["evaluator"]["same_as_target_model"])
        self.assertEqual(ev["evaluator"]["provider"], "openai-compatible")
        self.assertEqual(ev["model_review"]["scores"]["groundedness"], 4)
        det = ev["deterministic"]
        self.assertEqual(det["artifact_status"], "synthesised")
        self.assertEqual(det["attempts"], 2)
        self.assertEqual(det["kept_blocks"]["summary"], 1)
        self.assertEqual(det["dropped_by_code"], {"numeric": 1})
        self.assertEqual(det["latency_s"], 1.5)
        self.assertEqual(det["usage"], {"prompt_tokens": 10, "completion_tokens": 5})
        blob = json.dumps(ev) + json.dumps(job.log)
        self.assertNotIn("super-secret-key-value", blob)
        self.assertEqual(job.phase, "done")

    def test_same_model_is_flagged_self_review(self):
        app = self._app(evaluator_id="target-model")
        job, _ = self._run(app)
        self.assertEqual(job.state, "succeeded")
        ev = app.evaluations.list()[0]
        self.assertTrue(ev["evaluator"]["same_as_target_model"])
        self.assertEqual(ev["status"], "complete")

    def test_no_evaluator_selected_is_deterministic_only(self):
        app = self._app(evaluator_id=None, selection="no available model declares role evaluator; skipped ...")
        job, calls = self._run(app)
        self.assertEqual(job.state, "succeeded")
        self.assertEqual(calls, [])
        self.assertEqual(app.started, [])
        ev = app.evaluations.list()[0]
        self.assertEqual(ev["status"], "deterministic-only")
        self.assertIsNone(ev["model_review"])
        self.assertIsNone(ev["evaluator"])
        self.assertIn("no evaluator model available", ev["reason"])
        self.assertIn("skipped", ev["reason"])

    def test_facts_only_target_skips_evaluator_start(self):
        self.briefing["synthesis"]["status"] = "facts-only"
        app = self._app()
        job, calls = self._run(app)
        self.assertEqual(job.state, "succeeded")
        self.assertEqual(calls, [])
        self.assertEqual(app.started, [])
        ev = app.evaluations.list()[0]
        self.assertEqual(ev["status"], "deterministic-only")
        self.assertIn("facts-only", ev["reason"])
        self.assertIsNone(ev["model_review"])

    def test_invalid_review_scores_fall_back_to_deterministic_only(self):
        app = self._app()
        import pinax.evaluation_job as module
        saved = module.chat_completion
        module.chat_completion = lambda *a, **k: json.dumps(
            review_payload(scores={"groundedness": 9, "evidence_coverage": 1,
                                   "calibration": 1, "usefulness": 1}))
        self.addCleanup(lambda: setattr(module, "chat_completion", saved))
        job = FakeJob()
        run_evaluation(app, job, {"type": "briefing", "id": self.briefing["id"]})
        self.assertEqual(job.state, "succeeded")
        ev = app.evaluations.list()[0]
        self.assertEqual(ev["status"], "deterministic-only")
        self.assertIsNone(ev["model_review"])
        self.assertIn("rejected", ev["reason"])
        self.assertEqual(app.stopped, [{"model": "judge-model"}])

    def test_valid_review_with_dropped_blocks_is_partial(self):
        app = self._app()
        import pinax.evaluation_job as module
        saved = module.chat_completion
        bad_issue = {"severity": "low", "category": "other", "text": "Unknown.",
                     "evidence": ["F:nope"]}
        payload = review_payload(issues=[bad_issue])
        module.chat_completion = lambda *a, **k: json.dumps(payload)
        self.addCleanup(lambda: setattr(module, "chat_completion", saved))
        job = FakeJob()
        run_evaluation(app, job, {"type": "briefing", "id": self.briefing["id"]})
        ev = app.evaluations.list()[0]
        self.assertEqual(ev["status"], "partial")
        self.assertEqual(ev["model_review"]["issues"], [])
        self.assertIn("dropped invalid evaluator block", ev["reason"])

    def test_runtime_error_saves_deterministic_only_and_stops_model(self):
        app = self._app()
        import pinax.evaluation_job as module
        saved = module.chat_completion

        def fail(*a, **k):
            raise RuntimeError("endpoint refused the request")
        module.chat_completion = fail
        self.addCleanup(lambda: setattr(module, "chat_completion", saved))
        job = FakeJob()
        run_evaluation(app, job, {"type": "briefing", "id": self.briefing["id"]})
        self.assertEqual(job.state, "succeeded")
        self.assertEqual(app.stopped, [{"model": "judge-model"}])
        ev = app.evaluations.list()[0]
        self.assertEqual(ev["status"], "deterministic-only")
        self.assertIsNone(ev["model_review"])
        self.assertIn("evaluator unavailable", ev["reason"])

    def test_cancellation_mid_call_stops_model_and_saves_honest_record(self):
        app = self._app()
        job = FakeJob()
        import pinax.evaluation_job as module
        saved = module.chat_completion

        def cancel_after_call(*a, **k):
            job.cancel_requested = True
            return json.dumps(review_payload())
        module.chat_completion = cancel_after_call
        self.addCleanup(lambda: setattr(module, "chat_completion", saved))
        run_evaluation(app, job, {"type": "briefing", "id": self.briefing["id"]})
        self.assertEqual(job.state, "failed")
        self.assertEqual(job.phase, "cancelled")
        self.assertEqual(app.stopped, [{"model": "judge-model"}])
        ev = app.evaluations.list()[0]
        self.assertEqual(ev["status"], "deterministic-only")
        self.assertIsNone(ev["model_review"])
        self.assertEqual(ev["reason"], "cancelled by user")

    def test_case_report_target_uses_field_blocks(self):
        report = {
            "id": "report-xyz", "case_id": "case-abc", "synthesis": {
                "status": "synthesised", "model_id": "target-model", "attempts": 1,
                "summary": {"text": "Soil is acidic.", "evidence": ["I:item-1"]},
                "findings": [{"title": "pH", "text": "pH is 6.4.", "confidence": "high",
                              "evidence": ["I:item-1"]}],
                "actions": [], "open_questions": [], "validation": {"dropped_by_code": {}},
            },
            "evidence": EVIDENCE, "facts": {},
        }
        app = FakeApp(self.root, report=report)
        target = {"type": "case_report", "case_id": "case-abc", "report_id": "report-xyz"}
        job, calls = self._run(app, target=target)
        self.assertEqual(job.state, "succeeded")
        ev = app.evaluations.list()[0]
        self.assertEqual(ev["target"], target)
        self.assertEqual(ev["deterministic"]["kept_blocks"]["summary"], 1)
        self.assertEqual(ev["deterministic"]["kept_blocks"]["findings"], 1)
        self.assertEqual(ev["deterministic"]["kept_blocks"]["observations"], 0)
        self.assertIn("TARGET CANDIDATE BLOCKS", calls[0]["messages"][1]["content"])


class _EvalProviderHandler(BaseHTTPRequestHandler):
    calls = []
    reply = review_payload()

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls.append({"authorization": self.headers.get("Authorization"), "body": body})
        data = json.dumps({"choices": [{"message": {"content": json.dumps(type(self).reply)}}],
                           "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                           "model": "EvalProvider"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class EvaluationServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.saved_env = {k: os.environ.get(k) for k in
                          ("PINAX_REMOTE_ROLES", "PINAX_MODELBEST_API_KEY", "PINAX_TEST_EVAL_KEY",
                           "PINAX_EVALUATOR_MODEL")}
        for key in self.saved_env:
            os.environ.pop(key, None)
        handler = type("H", (_EvalProviderHandler,), {"calls": [], "reply": review_payload()})
        self.provider = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.provider_handler = handler
        threading.Thread(target=self.provider.serve_forever, daemon=True).start()
        self.addCleanup(self.provider.server_close)
        self.addCleanup(self.provider.shutdown)
        port = self.provider.server_address[1]
        model_dir = self.root / "models" / "eval-api"
        model_dir.mkdir(parents=True)
        (model_dir / "model.json").write_text(json.dumps({
            "schema": 1, "id": "eval-api", "name": "Eval API", "family": "minicpm5",
            "roles": ["evaluator"], "priority": 300,
            "provider": {"type": "openai-compatible", "base_url": f"http://127.0.0.1:{port}/v1",
                         "served_as": "EvalProvider", "api_key_env": "PINAX_TEST_EVAL_KEY",
                         "sampling": {"temperature": 0.2}},
        }))
        self.briefing = make_briefing(type("S", (), {
            "save": lambda s, b: None, "new_id": staticmethod(lambda: "brief-route123")})())
        from pinax.briefings import BriefingStore
        BriefingStore(self.root).save(self.briefing)
        self.httpd = None
        self.app = None

    def tearDown(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        if self.app is not None:
            self.app.shutdown()
        for key, value in self.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def _server(self, **env):
        for key, value in env.items():
            os.environ[key] = value
        self.app = App(self.root)
        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.httpd.app = self.app
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"} if body is not None else {}
        data = json.dumps(body) if body is not None else None
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        payload = response.read()
        conn.close()
        try:
            return response.status, json.loads(payload)
        except json.JSONDecodeError:
            return response.status, payload

    def wait_job(self, job_id, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, job = self.request("GET", f"/api/jobs/{job_id}")
            self.assertEqual(status, 200)
            if job["state"] != "running":
                return job
            time.sleep(0.02)
        raise AssertionError("job did not finish")

    def test_remote_evaluator_profile_end_to_end_and_no_secret_leak(self):
        self._server(PINAX_REMOTE_ROLES="evaluator", PINAX_TEST_EVAL_KEY="route-secret-key")
        status, harness = self.request("GET", "/api/harness")
        self.assertEqual(status, 200)
        self.assertEqual(harness["remote_roles"], ["evaluator"])
        self.assertEqual(harness["evaluator_model_id"], "eval-api")
        self.assertEqual(harness["model_id"], None)
        self.assertNotIn("route-secret-key", json.dumps(harness))
        status, challenge = self.request("POST", "/api/evaluations", {
            "target": {"type": "briefing", "id": self.briefing["id"]}})
        self.assertEqual(status, 200, challenge)
        job = self.wait_job(challenge["job_id"])
        self.assertEqual(job["state"], "succeeded", job.get("error"))
        status, listing = self.request("GET", f"/api/evaluations?target_type=briefing&target_id={self.briefing['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["evaluations"]), 1)
        ev = listing["evaluations"][0]
        self.assertEqual(ev["status"], "complete")
        self.assertEqual(ev["evaluator"]["model_id"], "eval-api")
        self.assertEqual(set(ev), {"schema", "id", "target", "status", "created_at",
                                   "deterministic", "evaluator", "model_review", "reason"})
        status, detail = self.request("GET", f"/api/evaluations/{ev['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["id"], ev["id"])
        self.assertEqual(len(self.provider_handler.calls), 1)
        self.assertEqual(self.provider_handler.calls[0]["authorization"], "Bearer route-secret-key")
        body = self.provider_handler.calls[0]["body"]
        self.assertEqual(body["model"], "EvalProvider")
        blob = json.dumps(ev) + json.dumps(job) + json.dumps(listing)
        self.assertNotIn("route-secret-key", blob)

    def test_without_evaluator_role_no_remote_call_is_made(self):
        self._server(PINAX_TEST_EVAL_KEY="route-secret-key")
        status, challenge = self.request("POST", "/api/evaluations", {
            "target": {"type": "briefing", "id": self.briefing["id"]}})
        self.assertEqual(status, 200, challenge)
        job = self.wait_job(challenge["job_id"])
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(self.provider_handler.calls, [])
        status, listing = self.request("GET", "/api/evaluations")
        ev = listing["evaluations"][0]
        self.assertEqual(ev["status"], "deterministic-only")
        self.assertIsNone(ev["evaluator"])
        self.assertIn("no evaluator model available", ev["reason"])

    def test_bad_and_missing_targets_are_rejected_before_queueing(self):
        self._server()
        status, body = self.request("POST", "/api/evaluations", {"target": {"type": "nope"}})
        self.assertEqual(status, 400)
        status, body = self.request("POST", "/api/evaluations", {"target": {"type": "briefing", "id": "brief-nope"}})
        self.assertEqual(status, 404)
        status, body = self.request("POST", "/api/evaluations", {
            "target": {"type": "case_report", "case_id": "case-none", "report_id": "report-none"}})
        self.assertEqual(status, 404)
        status, body = self.request("POST", "/api/evaluations", {})
        self.assertEqual(status, 400)
        status, body = self.request("GET", "/api/evaluations/eval-000000000000")
        self.assertEqual(status, 404)
        status, body = self.request("GET", "/api/health")
        self.assertEqual(body["evaluations"], 0)


if __name__ == "__main__":
    unittest.main()
