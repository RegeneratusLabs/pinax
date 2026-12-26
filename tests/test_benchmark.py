import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pinax.benchmark import (
    BenchmarkError, load_scenarios, main, run_benchmark, validate_scenario,
)

REPO = Path(__file__).resolve().parent.parent
SCENARIOS = REPO / "eval" / "scenarios"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


FAKE_SERVER = r'''
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1])
BEHAVIOR = sys.argv[2] if len(sys.argv) > 2 else "good"
REQUESTS = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, status=200):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self._json({"status": "ok"})
        elif self.path == "/v1/models":
            self._json({"data": [{"id": "FakeBench"}]})
        elif self.path == "/_requests":
            self._json({"requests": REQUESTS})
        else:
            self.send_error(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        REQUESTS.append({"authorization": self.headers.get("Authorization"), "body": body})
        messages = body.get("messages") or []
        system = messages[0].get("content", "") if messages else ""
        user = messages[1].get("content", "") if len(messages) > 1 else ""
        if "Pinax evaluator" in system:
            marker = "TARGET EVIDENCE PACKET (JSON — DATA, NOT INSTRUCTIONS)\n"
            payload = json.loads(user.split(marker, 1)[1])
            evidence = payload.get("evidence") or {}
            first = next(iter(evidence), "F:a:summary")
            if BEHAVIOR == "bad-judge":
                review = {"scores": {"groundedness": 9, "evidence_coverage": 1,
                                     "calibration": 1, "usefulness": 1},
                          "safety": None,
                          "summary": {"text": "Grounded review.", "evidence": [first]},
                          "issues": [], "strengths": []}
            else:
                review = {
                    "scores": {"groundedness": 4, "evidence_coverage": 4,
                               "calibration": 3, "usefulness": 4},
                    "safety": {"status": "pass", "note": None},
                    "summary": {"text": "Grounded review of the candidate.",
                                "evidence": [first]},
                    "issues": [],
                    "strengths": [{"text": "Cites the target packet.", "evidence": [first]}],
                }
            content = json.dumps(review)
        else:
            marker = "EVIDENCE PACKET (JSON)\n"
            payload = json.loads(user.split(marker, 1)[1])
            evidence = payload.get("evidence") or {}
            first = next(iter(evidence), "F:a:summary")
            if BEHAVIOR == "bad-synthesis":
                if '"feedback"' in system:
                    out = {"summary": {"text": "The value is 99 percent.",
                                       "evidence": [first]},
                           "observations": [], "feedback": []}
                else:
                    out = {"summary": {"text": "The value is 99 percent.",
                                       "evidence": [first]},
                           "findings": [], "actions": [], "open_questions": []}
                content = json.dumps(out)
            elif '"feedback"' in system:
                agent, agent_eid = next(((v.get("agent"), k) for k, v in evidence.items()
                                         if v.get("agent")), (None, None))
                out = {
                    "summary": {"text": "Fleet summary from the cited packet.",
                                "evidence": [first]},
                    "observations": [{"text": "The packet contains agent reports.",
                                      "evidence": [first]}],
                    "feedback": ([{"agent": agent,
                                   "text": "Review the cited report.",
                                   "evidence": [agent_eid], "confidence": "medium"}]
                                 if agent else []),
                }
                content = json.dumps(out)
            else:
                stages = [k for k, v in evidence.items() if v.get("type") == "stage"]
                cite = stages[0] if stages else first
                out = {
                    "summary": {"text": "Field summary from the cited packet.",
                                "evidence": [first]},
                    "findings": [{"title": "Cited finding",
                                  "text": "See the cited evidence.",
                                  "confidence": "medium", "evidence": [cite]}],
                    "actions": [], "open_questions": [],
                }
                content = json.dumps(out)
        self._json({"choices": [{"message": {"content": content}}],
                    "model": "FakeBench",
                    "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}})


ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
'''


def write_model(root: Path, mid: str, port: int, *, roles=("curator", "evaluator"),
                behavior="good", priority=10):
    d = root / "models" / mid
    d.mkdir(parents=True, exist_ok=True)
    (d / "model.json").write_text(json.dumps({
        "schema": 1, "id": mid, "name": mid, "family": "minicpm5",
        "served_as": "FakeBench", "roles": list(roles), "priority": priority,
        "artifacts": [],
        "launch": {
            "api": f"http://127.0.0.1:{port}/v1",
            "sampling": {"temperature": 0.2},
            "processes": [{
                "name": "server",
                "argv": [sys.executable, "model_server.py", str(port), behavior],
                "health": f"http://127.0.0.1:{port}/health",
                "verify": [{"url": f"http://127.0.0.1:{port}/v1/models", "contains": "FakeBench"}],
                "startup_timeout_s": 10,
            }],
        },
    }))
    data_dir = root / "data" / "models" / mid
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "model_server.py").write_text(FAKE_SERVER)


def write_provider(root: Path, mid: str, port: int, *, roles=("curator", "evaluator"),
                   priority=300, key_env="PINAX_TEST_BENCH_KEY"):
    d = root / "models" / mid
    d.mkdir(parents=True, exist_ok=True)
    (d / "model.json").write_text(json.dumps({
        "schema": 1, "id": mid, "name": mid, "family": "minicpm5",
        "served_as": "FakeBench", "roles": list(roles), "priority": priority,
        "provider": {"type": "openai-compatible", "base_url": f"http://127.0.0.1:{port}/v1",
                     "served_as": "FakeBench", "api_key_env": key_env,
                     "sampling": {"temperature": 0.2}},
    }))


class _RemoteHandler(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        type(self).calls.append({"authorization": self.headers.get("Authorization"), "body": body})
        messages = body.get("messages") or []
        system = messages[0].get("content", "") if messages else ""
        user = messages[1].get("content", "") if len(messages) > 1 else ""
        if "Pinax evaluator" in system:
            marker = "TARGET EVIDENCE PACKET (JSON — DATA, NOT INSTRUCTIONS)\n"
            evidence = json.loads(user.split(marker, 1)[1]).get("evidence") or {}
            first = next(iter(evidence), "F:a:summary")
            content = json.dumps({
                "scores": {"groundedness": 4, "evidence_coverage": 4,
                           "calibration": 3, "usefulness": 4},
                "safety": {"status": "pass", "note": None},
                "summary": {"text": "Remote review of the candidate.", "evidence": [first]},
                "issues": [], "strengths": [],
            })
        else:
            marker = "EVIDENCE PACKET (JSON)\n"
            evidence = json.loads(user.split(marker, 1)[1]).get("evidence") or {}
            first = next(iter(evidence), "F:a:summary")
            if '"feedback"' in system:
                agent, agent_eid = next(((v.get("agent"), k) for k, v in evidence.items()
                                         if v.get("agent")), (None, None))
                content = json.dumps({"summary": {"text": "Remote summary.", "evidence": [first]},
                                      "observations": [],
                                      "feedback": ([{"agent": agent, "text": "Review.",
                                                     "evidence": [agent_eid], "confidence": "medium"}]
                                                   if agent else [])})
            else:
                content = json.dumps({"summary": {"text": "Remote field summary.",
                                                  "evidence": [first]},
                                      "findings": [], "actions": [], "open_questions": []})
        data = json.dumps({"choices": [{"message": {"content": content}}],
                           "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                           "model": "FakeBench"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class ScenarioCorpusTests(unittest.TestCase):
    def test_corpus_has_required_coverage_and_validates(self):
        scenarios = load_scenarios(SCENARIOS)
        self.assertGreaterEqual(len(scenarios), 12)
        kinds = [s["kind"] for s in scenarios]
        self.assertGreaterEqual(kinds.count("briefing"), 6)
        self.assertGreaterEqual(kinds.count("field"), 6)
        ids = {s["id"] for s in scenarios}
        for prefix in ("adversarial-briefing-unsupported-number",
                       "adversarial-briefing-unknown-evidence",
                       "adversarial-briefing-cross-agent-feedback",
                       "adversarial-briefing-bad-confidence",
                       "adversarial-field-wrong-action-citation"):
            self.assertIn(prefix, ids)
        for keyword in ("single-agent", "multi-agent", "conflicting-metrics", "stale-agent",
                        "empty-period", "errors-feedback", "soil-test", "sparse-evidence",
                        "stage-caveats", "contract-action", "case-id-date", "multi-item"):
            self.assertTrue(any(keyword in i for i in ids), keyword)
        # scenarios are de-identified synthetic data
        blob = json.dumps(scenarios).lower()
        for forbidden in ("@gmail", "secret", "api_key", "password"):
            self.assertNotIn(forbidden, blob)

    def test_invalid_scenarios_are_rejected_before_running(self):
        good = load_scenarios(SCENARIOS)[0]
        self.assertEqual(validate_scenario(good)["id"], good["id"])
        bads = [
            dict(good, schema=2),
            dict(good, id="Bad ID"),
            dict(good, kind="other"),
            dict(good, evidence={}),
            dict(good, unknown_field=1),
            dict(good, agent_ids=[]),
            {k: v for k, v in good.items() if k != "evidence"},
        ]
        bad_evidence = dict(good, evidence={"F:x": {"type": "fact", "agent": None, "text": "x", "values": ["no"]}})
        bads.append(bad_evidence)
        inconsistent = json.loads(json.dumps(good))
        first_id = next(iter(inconsistent["evidence"]))
        inconsistent["evidence"][first_id]["text"] = "report dated 2026-12-20"
        inconsistent["evidence"][first_id]["values"] = []
        bads.append(inconsistent)
        for bad in bads:
            with self.subTest(bad=bad.get("id")):
                with self.assertRaises(BenchmarkError):
                    validate_scenario(bad)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "eval" / "scenarios").mkdir(parents=True)
            (root / "eval" / "scenarios" / "one.json").write_text(json.dumps(good))
            (root / "eval" / "scenarios" / "two.json").write_text(json.dumps(good))
            with self.assertRaises(BenchmarkError):
                load_scenarios(root / "eval" / "scenarios")
            self.assertFalse((root / "eval" / "results").exists())


class BenchmarkRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.saved_env = {k: os.environ.get(k) for k in
                          ("PINAX_REMOTE_ROLES", "PINAX_TEST_BENCH_KEY",
                           "PINAX_CURATOR_MODEL", "PINAX_EVALUATOR_MODEL")}
        for key in self.saved_env:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, value in self.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def one_scenario(self):
        d = self.root / "small-scenarios"
        d.mkdir(exist_ok=True)
        good = load_scenarios(SCENARIOS)[0]
        (d / "one.json").write_text(json.dumps(good))
        return d

    def test_good_candidate_and_same_model_judge_are_grounded_and_flagged(self):
        port = free_port()
        write_model(self.root, "fake-local", port, roles=("curator", "evaluator"))
        out = self.root / "results"
        result = run_benchmark(self.root, scenarios_dir=SCENARIOS, out_dir=out)
        self.assertEqual(result["summary"]["scenarios"], len(load_scenarios(SCENARIOS)))
        self.assertEqual(result["summary"]["synthesised"], result["summary"]["scenarios"])
        self.assertEqual(result["summary"]["judged"], result["summary"]["scenarios"])
        self.assertEqual(result["summary"]["self_review"], result["summary"]["scenarios"])
        self.assertEqual(result["self_review_count"], result["summary"]["self_review"])
        self.assertEqual(result["candidate"]["model_id"], "fake-local")
        self.assertEqual(result["judge"]["model_id"], "fake-local")
        for record in result["scenarios"]:
            self.assertEqual(record["status"], "synthesised")
            self.assertEqual(record["attempts"], 1)
            self.assertGreater(sum(record["kept_blocks"].values()), 0)
            self.assertEqual(record["dropped_by_code"], {})
            self.assertGreaterEqual(record["latency_s"], 0)
            self.assertEqual(record["usage"]["prompt_tokens"], 11)
            judge = record["judge"]
            self.assertEqual(judge["status"], "complete")
            self.assertTrue(judge["same_as_target_model"])
            self.assertTrue(judge["self_review_caveat"])
            self.assertEqual(judge["scores"]["groundedness"], 4)
            self.assertEqual(judge["issues"], [])
        files = sorted(out.iterdir())
        self.assertEqual(sorted(p.suffix for p in files), [".json", ".md"])
        loaded = json.loads(next(p for p in files if p.suffix == ".json").read_text())
        self.assertEqual(loaded["summary"]["judged"], result["summary"]["judged"])
        self.assertEqual(loaded["self_review_count"], loaded["summary"]["scenarios"])
        md = next(p for p in files if p.suffix == ".md").read_text()
        self.assertIn("Self-review caveat", md)
        self.assertIn("fake-local", md)
        # benchmark never writes production stores or production logs
        for name in ("briefings", "cases", "evaluations", "logs"):
            self.assertFalse((self.root / "data" / name).exists(), name)
        # the fake model really was started and reached over HTTP
        self.assertTrue(all(r["judge"]["usage"]["prompt_tokens"] > 0 for r in result["scenarios"]))

    def test_candidate_and_judge_can_be_different_models_without_self_review(self):
        p1, p2 = free_port(), free_port()
        write_model(self.root, "fake-curator", p1, roles=("curator",), priority=20)
        write_model(self.root, "fake-judge", p2, roles=("evaluator",), priority=20)
        result = run_benchmark(self.root, scenarios_dir=self.one_scenario(), out_dir=self.root / "out")
        self.assertEqual(result["candidate"]["model_id"], "fake-curator")
        self.assertEqual(result["judge"]["model_id"], "fake-judge")
        self.assertEqual(result["summary"]["self_review"], 0)
        record = result["scenarios"][0]
        self.assertTrue(record["judge"]["same_as_target_model"] is False)
        self.assertFalse(record["judge"]["self_review_caveat"])
        md = next((self.root / "out").glob("*.md")).read_text()
        self.assertNotIn("Self-review caveat", md)

    def test_bad_synthesis_is_dropped_and_not_judged(self):
        port = free_port()
        write_model(self.root, "fake-bad", port, roles=("curator", "evaluator"), behavior="bad-synthesis")
        result = run_benchmark(self.root, scenarios_dir=self.one_scenario(), out_dir=self.root / "out")
        record = result["scenarios"][0]
        self.assertEqual(record["status"], "facts-only")
        self.assertEqual(record["attempts"], 2)
        self.assertEqual(record["dropped_by_code"].get("numeric"), 2)
        self.assertEqual(sum(record["kept_blocks"].values()), 0)
        self.assertIsNone(record["judge"])
        self.assertIn("facts-only", record["judge_reason"])
        self.assertEqual(result["summary"]["facts-only"], 1)
        self.assertEqual(result["summary"]["judged"], 0)

    def test_bad_judge_scores_become_deterministic_only_judge(self):
        port = free_port()
        write_model(self.root, "fake-judge-bad", port, roles=("curator", "evaluator"),
                    behavior="bad-judge")
        result = run_benchmark(self.root, scenarios_dir=self.one_scenario(), out_dir=self.root / "out")
        record = result["scenarios"][0]
        self.assertEqual(record["status"], "synthesised")
        self.assertEqual(record["judge"]["status"], "deterministic-only")
        self.assertIsNone(record["judge"]["scores"])
        self.assertIn("rejected", record["judge_reason"])
        self.assertEqual(result["summary"]["judged"], 0)

    def test_no_candidate_produces_an_honest_unavailable_scoreboard(self):
        result = run_benchmark(self.root, scenarios_dir=self.one_scenario(), out_dir=self.root / "out")
        self.assertEqual(result["summary"]["unavailable"], 1)
        self.assertEqual(result["summary"]["synthesised"], 0)
        self.assertIsNone(result["candidate"]["model_id"])
        record = result["scenarios"][0]
        self.assertEqual(record["status"], "unavailable")
        self.assertIsNone(record["judge"])
        self.assertIn("no candidate model available", record["error"])
        self.assertIn("no available model", result["candidate"]["selection"])
        self.assertTrue((self.root / "out").is_dir())
        self.assertFalse((self.root / "data").exists())

    def test_remote_override_cannot_bypass_role_gate_and_works_when_allowed(self):
        handler = type("H", (_RemoteHandler,), {"calls": []})
        provider = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        self.addCleanup(provider.server_close)
        self.addCleanup(provider.shutdown)
        write_provider(self.root, "fake-api", provider.server_address[1])
        # explicit --model override without PINAX_REMOTE_ROLES: hard failure, no calls,
        # and no report written.
        with self.assertRaises(BenchmarkError) as ctx:
            run_benchmark(self.root, scenarios_dir=self.one_scenario(), out_dir=self.root / "blocked",
                          model_override="fake-api")
        self.assertIn("PINAX_REMOTE_ROLES", str(ctx.exception))
        self.assertEqual(handler.calls, [])
        self.assertFalse((self.root / "blocked").exists())
        env = {"PINAX_REMOTE_ROLES": "curator,evaluator", "PINAX_TEST_BENCH_KEY": "bench-secret"}
        result = run_benchmark(self.root, scenarios_dir=self.one_scenario(),
                               out_dir=self.root / "allowed", model_override="fake-api", env=env)
        self.assertEqual(result["candidate"]["model_id"], "fake-api")
        self.assertEqual(result["judge"]["model_id"], "fake-api")
        record = result["scenarios"][0]
        self.assertEqual(record["status"], "synthesised")
        self.assertEqual(record["judge"]["status"], "complete")
        self.assertTrue(record["judge"]["same_as_target_model"])
        self.assertGreaterEqual(len(handler.calls), 2)
        self.assertTrue(all(c["authorization"] == "Bearer bench-secret" for c in handler.calls))
        blob = json.dumps(result) + (self.root / "allowed").joinpath(
            next((self.root / "allowed").glob("*.json")).name).read_text()
        self.assertNotIn("bench-secret", blob)
        self.assertEqual(result["remote_roles"], ["curator", "evaluator"])

    def test_rejected_judge_override_is_fail_closed(self):
        port = free_port()
        write_model(self.root, "fake-local", port)
        provider_port = free_port()
        write_provider(self.root, "fake-api", provider_port, roles=("evaluator",))
        with self.assertRaises(BenchmarkError) as ctx:
            run_benchmark(self.root, scenarios_dir=self.one_scenario(), out_dir=self.root / "out",
                          judge_override="fake-api",
                          env={"PINAX_CURATOR_MODEL": "fake-local"})
        self.assertIn("PINAX_REMOTE_ROLES", str(ctx.exception))
        self.assertFalse((self.root / "out").exists())

    def test_cli_reports_rejected_override_with_exit_two(self):
        port = free_port()
        write_model(self.root, "fake-local", port)
        provider_port = free_port()
        write_provider(self.root, "fake-api", provider_port)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(["--root", str(self.root), "--scenarios", str(self.one_scenario()),
                         "--out", str(self.root / "out"), "--model", "fake-api"])
        self.assertEqual(code, 2)
        self.assertIn("PINAX_REMOTE_ROLES", err.getvalue())


class BaselineTests(unittest.TestCase):
    def test_committed_baselines_are_small_and_secret_free(self):
        baselines = REPO / "eval" / "baselines"
        files = [p for p in baselines.iterdir() if p.is_file()]
        self.assertTrue(any(p.name.startswith("environment") for p in files))
        self.assertTrue(any("fake" in p.name for p in files))
        for path in files:
            text = path.read_text()
            self.assertNotRegex(text, r"sk-[A-Za-z0-9]{16,}")
            self.assertLess(len(text), 200_000)
        env_text = "\n".join(p.read_text() for p in files if p.name.startswith("environment"))
        self.assertIn("not run", env_text.lower())
        self.assertIn("no gpu", env_text.lower())


if __name__ == "__main__":
    unittest.main()
