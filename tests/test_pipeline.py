import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import urllib.request
from pathlib import Path

from pinax.briefing_job import run_briefing
from pinax.models import resolve_model
from pinax.server import App
from pinax.util import collect_numbers

FAKE_ENGINE = r'''
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
            self._json({"data": [{"id": "demo-engine"}]})
        else:
            self.send_error(404)
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/read" and body.get("image_b64"):
            self._json({"kind": "reading", "answer": "This plant suggests dry soil.",
                        "species": "Demo weed", "common": "Demo weed",
                        "facts": {"moisture": "dry"}, "verification": {"ok": True}})
        else:
            self._json({"kind": "error", "message": "need an image"}, 400)

ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''

FAKE_MODEL = r'''
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
        elif self.path == "/_requests":
            self._json({"requests": REQUESTS})
        elif self.path == "/v1/models":
            self._json({"data": [{"id": "FakeCurator"}]})
        else:
            self.send_error(404)
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        REQUESTS.append({"authorization": self.headers.get("Authorization"), "body": body})
        messages = body.get("messages") or []
        system = messages[0]["content"] if messages else ""
        payload = {"evidence": {}, "facts": {}}
        for message in messages:
            content = message.get("content", "")
            marker = "EVIDENCE PACKET (JSON)\n"
            if marker in content:
                payload = json.loads(content.split(marker, 1)[1])
                break
        evidence = payload.get("evidence") or {}
        keys = list(evidence)
        first = keys[0] if keys else ""
        if '"feedback"' in system:
            candidate = next((k for k, v in evidence.items() if v.get("agent")), None)
            out = {
                "summary": {"text": "Fleet summary from the cited evidence.", "evidence": [first]},
                "observations": [{"text": "Agents reported in the period.", "evidence": [first]}],
                "feedback": ([{"agent": evidence[candidate]["agent"], "text": "Review the cited result.",
                               "evidence": [candidate], "confidence": "medium"}] if candidate else []),
            }
        else:
            stages = [k for k, v in evidence.items() if v.get("type") == "stage"]
            out = {
                "summary": {"text": "Field synthesis from the cited evidence.", "evidence": [first]},
                "findings": [{"title": "Stage summary", "text": "See the cited stage result.",
                              "confidence": "medium", "evidence": [k]} for k in stages[:2]],
                "actions": [],
                "open_questions": [],
            }
        self._json({"choices": [{"message": {"content": json.dumps(out)}}]})

ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_job(app, job_id, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = app.job(job_id)
        if job["state"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish: {app.job(job_id)}")


def write_agent(root: Path, pack_id: str, stage_handler: str = "augury.read"):
    d = root / "agents" / "augury-narrator"
    d.mkdir(parents=True)
    (d / "agent.json").write_text(json.dumps({
        "schema": 1, "id": "augury-narrator", "name": "AUGURY narrator", "pack": pack_id,
        "model": {"family": "minicpm-v", "name": "MiniCPM-V 4.7 1B", "version": "test"},
        "metrics": {"latency_s": {"unit": "seconds", "direction": "down"}},
        "stage": {"id": "weed-reading", "name": "Weed reading", "accepts": ["weed_photo"],
                  "order": 10, "handler": stage_handler, "bundle": {"pack": pack_id}},
    }))


def write_pack(root: Path, pack_id: str, port: int):
    engine = root / "engine"
    engine.mkdir(exist_ok=True)
    (engine / "server.py").write_text(FAKE_ENGINE)
    pack_dir = root / "packs" / pack_id
    pack_dir.mkdir(parents=True)
    (pack_dir / "pack.json").write_text(json.dumps({
        "schema": 1, "id": pack_id, "name": "Demo reader", "tagline": "Test.",
        "summary": "A fake engine for tests.", "kind": "vision",
        "engine": {"python": sys.executable, "default_dir": "engine", "require": ["server.py"]},
        "acquisition": "download",
        "artifacts": [],
        "launch": {"processes": [{
            "name": "web", "argv": [sys.executable, "server.py", str(port)],
            "health": f"http://127.0.0.1:{port}/health",
            "verify": [{"url": f"http://127.0.0.1:{port}/v1/models", "contains": "demo-engine"}],
            "startup_timeout_s": 10,
        }], "ui": f"http://127.0.0.1:{port}/"},
    }))


def write_model(root: Path, model_port: int):
    d = root / "models" / "fake-curator"
    d.mkdir(parents=True)
    (d / "model.json").write_text(json.dumps({
        "schema": 1, "id": "fake-curator", "name": "FakeCurator", "family": "minicpm5",
        "served_as": "FakeCurator", "license": "Apache-2.0", "memory_mb": 100,
        "artifacts": [],
        "launch": {
            "api": f"http://127.0.0.1:{model_port}/v1",
            "sampling": {"temperature": 0.2, "top_p": 0.95, "min_p": 0.0},
            "processes": [{
                "name": "server", "argv": [sys.executable, "model_server.py", str(model_port)],
                "health": f"http://127.0.0.1:{model_port}/health",
                "verify": [{"url": f"http://127.0.0.1:{model_port}/v1/models", "contains": "FakeCurator"}],
                "startup_timeout_s": 10,
            }],
        },
    }))
    model_dir = root / "data" / "models" / "fake-curator"
    model_dir.mkdir(parents=True)
    (model_dir / "model_server.py").write_text(FAKE_MODEL)


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.pack_port = free_port()
        self.model_port = free_port()
        write_pack(self.root, "demo", self.pack_port)
        write_agent(self.root, "demo")
        write_model(self.root, self.model_port)
        import os
        self._old_curator = os.environ.get("PINAX_CURATOR_MODEL")
        os.environ["PINAX_CURATOR_MODEL"] = "fake-curator"
        self.app = App(self.root)

    def tearDown(self):
        import os
        self.app.shutdown()
        if self._old_curator is None:
            os.environ.pop("PINAX_CURATOR_MODEL", None)
        else:
            os.environ["PINAX_CURATOR_MODEL"] = self._old_curator
        self.tmp.cleanup()

    def add_photo(self, case_id):
        return self.app.add_case_item(case_id, {
            "kind": "weed_photo", "label": "Weed in rows",
            "data": {"region": "Australia"},
            "files": [{"name": "weed.png", "content_b64": base64.b64encode(PNG).decode()}],
        })

    def test_case_runs_stage_then_synthesis_and_stops_every_model(self):
        case = self.app.create_case({"title": "North paddock", "grower": "Sam", "crop": "tomato"})
        self.add_photo(case["id"])
        job_id = self.app.submit_case_run(case["id"])["job_id"]
        job = wait_job(self.app, job_id)
        self.assertEqual(job["state"], "succeeded", job.get("error"))
        view = self.app.case_view(case["id"])
        self.assertEqual(view["status"], "complete")
        self.assertEqual(len(view["runs"]), 1)
        run = view["runs"][0]
        self.assertEqual(run["status"], "ok")
        self.assertEqual(run["agent"], "augury-narrator")
        self.assertTrue(run["report_id"])
        self.assertEqual(len(view["plan"]), 1)
        report = view["latest_report_data"]
        self.assertEqual(report["synthesis"]["status"], "synthesised")
        self.assertEqual(report["synthesis"]["model_id"], "fake-curator")
        self.assertTrue(report["synthesis"]["findings"])
        self.assertTrue(report["evidence"])
        self.assertEqual(self.app.view(self.app.packs["demo"])["active"], False)
        self.assertFalse(self.app.slot.snapshot()["busy"])
        reports = self.app.reports.list(agent="augury-narrator")
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["outcome"], "ok")
        self.assertEqual(reports[0]["run"], case["id"])
        # Everything model-backed is stopped after the run.
        model_spec = resolve_model(self.app.models["fake-curator"], self.root)
        self.assertFalse(self.app.supervisor.status("model:fake-curator", model_spec["processes"])[0]["running"])

    def test_rerun_reuses_unchanged_stage_and_report(self):
        case = self.app.create_case({"title": "Reuse case"})
        self.add_photo(case["id"])
        first = wait_job(self.app, self.app.submit_case_run(case["id"])["job_id"])
        self.assertEqual(first["state"], "succeeded")
        view1 = self.app.case_view(case["id"])
        report1 = view1["latest_report_data"]["id"]
        run1 = view1["runs"][0]["id"]
        second = wait_job(self.app, self.app.submit_case_run(case["id"])["job_id"])
        self.assertEqual(second["state"], "succeeded")
        view2 = self.app.case_view(case["id"])
        self.assertEqual(view2["latest_report_data"]["id"], report1)
        self.assertEqual(len(view2["runs"]), 1)
        self.assertEqual(view2["runs"][0]["id"], run1)
        self.assertEqual(len(self.app.reports.list(agent="augury-narrator")), 1)

    def test_adding_data_reruns_only_synthesis(self):
        case = self.app.create_case({"title": "Growing case"})
        self.add_photo(case["id"])
        wait_job(self.app, self.app.submit_case_run(case["id"])["job_id"])
        report1 = self.app.case_view(case["id"])["latest_report_data"]["id"]
        self.app.add_case_item(case["id"], {"kind": "note", "data": {"text": "Leaves curl at midday"}})
        wait_job(self.app, self.app.submit_case_run(case["id"])["job_id"])
        view = self.app.case_view(case["id"])
        self.assertEqual(len(view["runs"]), 1)
        self.assertNotEqual(view["latest_report_data"]["id"], report1)
        self.assertEqual(len(self.app.reports.list(agent="augury-narrator")), 1)

    def test_feedback_appears_in_briefing_after_reports(self):
        case = self.app.create_case({"title": "Briefing case"})
        self.add_photo(case["id"])
        wait_job(self.app, self.app.submit_case_run(case["id"])["job_id"])
        job_id = self.app.submit_briefing({"agents": ["augury-narrator"]})["job_id"]
        job = wait_job(self.app, job_id)
        self.assertEqual(job["state"], "succeeded", job.get("error"))
        briefings = self.app.briefing_list()
        self.assertEqual(len(briefings), 1)
        briefing = self.app.briefing_detail(briefings[0]["id"])
        self.assertEqual(briefing["synthesis"]["status"], "synthesised")
        self.assertEqual(len(briefing["feedback"]), 1)
        self.assertEqual(briefing["feedback"][0]["agent"], "augury-narrator")
        feedback = self.app.agent_feedback("augury-narrator")
        self.assertEqual(len(feedback), 1)
        self.assertIn("brief-", feedback[0]["id"] + feedback[0]["briefing_id"])
        self.assertFalse(self.app.slot.snapshot()["busy"])

    def test_cancelled_briefing_fails_without_saving_a_briefing(self):
        job = self.app.jobs.create("briefings", "briefing")
        job.cancel_requested = True
        before = len(self.app.briefing_list())
        run_briefing(self.app, job)
        self.assertEqual(job.state, "failed")
        self.assertEqual(job.phase, "cancelled")
        self.assertIn("cancelled", job.error)
        self.assertEqual(len(self.app.briefing_list()), before)

    def test_crashed_reader_is_reaped_and_can_be_activated_again(self):
        activated = self.app.activate("demo")
        self.assertTrue(activated["active"])
        self.assertIsNotNone(self.app._interactive_pack)
        managed = self.app.supervisor._managed["demo"]
        managed[0].proc.kill()
        managed[0].proc.wait(timeout=5)
        restarted = self.app.activate("demo")
        self.assertTrue(restarted["active"])
        self.app.deactivate("demo")
        self.assertIsNone(self.app._interactive_pack)
        self.assertFalse(self.app.slot.snapshot()["busy"])

    def test_memory_guard_refuses_an_oversized_bundle(self):
        import os
        from pinax.pipeline import BundleError
        os.environ["PINAX_MODEL_MEMORY_MB"] = "50"
        try:
            with self.assertRaises(BundleError) as ctx:
                self.app.start_bundle({"pack": "demo", "memory_mb": 500})
            self.assertIn("PINAX_MODEL_MEMORY_MB", str(ctx.exception))
        finally:
            os.environ.pop("PINAX_MODEL_MEMORY_MB", None)

    def test_missing_curator_degrades_to_facts_only(self):
        # Remove the model manifest from a fresh app on the same root.
        own = App(self.root)
        own.models.pop("fake-curator", None)
        try:
            case = own.create_case({"title": "No curator"})
            self.add_photo_for(own, case["id"])
            job = wait_job(own, own.submit_case_run(case["id"])["job_id"])
            self.assertEqual(job["state"], "succeeded")
            view = own.case_view(case["id"])
            self.assertEqual(view["status"], "needs_attention")
            self.assertEqual(view["latest_report_data"]["synthesis"]["status"], "facts-only")
            self.assertIn("no model called", view["latest_report_data"]["synthesis"]["reason"])
            self.assertEqual(len(view["runs"]), 1)
        finally:
            own.shutdown()

    def test_deterministic_stage_starts_and_stops_no_bundle(self):
        from pinax.adapters import HANDLERS
        calls = []

        def deterministic(app, agent, stage, case, items):
            calls.append("ran")
            item = items[0]
            return {
                "status": "ok",
                "findings": [{
                    "id": "find-deterministic", "item_id": item["id"],
                    "title": "Deterministic", "text": "Computed without a model.",
                    "data": {"value": 42}, "citations": [],
                }],
                "errors": [],
            }

        HANDLERS["test.deterministic"] = deterministic
        agent_dir = self.root / "agents" / "det-reader"
        agent_dir.mkdir(parents=True)
        (agent_dir / "agent.json").write_text(json.dumps({
            "schema": 1, "id": "det-reader", "name": "Deterministic reader",
            "model": {"family": "none", "name": "no model"},
            "stage": {"id": "det-stage", "name": "Deterministic stage",
                      "accepts": ["soil_test"], "order": 5,
                      "handler": "test.deterministic"},
        }))
        try:
            self.app.reload_agents()
            started, stopped = [], []
            real_start, real_stop = self.app.start_bundle, self.app.stop_bundle

            def record_start(bundle):
                started.append(bundle)
                return real_start(bundle)

            def record_stop(bundle):
                stopped.append(bundle)
                return real_stop(bundle)

            self.app.start_bundle = record_start
            self.app.stop_bundle = record_stop
            case = self.app.create_case({"title": "Deterministic case"})
            self.app.add_case_item(case["id"], {
                "kind": "soil_test", "label": "North Paddock",
                "data": {"coa_csv": "Parameter,Unit,LOR,---\npH (H2O),units,---,6.5\n"},
            })
            job = wait_job(self.app, self.app.submit_case_run(case["id"])["job_id"])
            self.assertEqual(job["state"], "succeeded", job.get("error"))
            self.assertEqual(calls, ["ran"])
            view = self.app.case_view(case["id"])
            self.assertEqual(len(view["runs"]), 1)
            self.assertEqual(view["runs"][0]["status"], "ok")
            self.assertEqual(view["runs"][0]["bundle"], None)
            # The only bundle started/stopped is the curator's synthesis model;
            # the deterministic stage neither starts nor stops one.
            self.assertTrue(started)
            self.assertTrue(all("model" in bundle and "pack" not in bundle for bundle in started))
            self.assertEqual(len(stopped), len(started))
        finally:
            HANDLERS.pop("test.deterministic", None)

    def test_skill_is_injected_into_the_pipeline_field_prompt(self):
        from pinax.adapters import HANDLERS
        import pinax.pipeline as pipeline_mod

        old_skills = os.environ.get("PINAX_SKILLS_DIR")
        self.addCleanup(lambda: os.environ.pop("PINAX_SKILLS_DIR", None)
                        if old_skills is None else os.environ.__setitem__("PINAX_SKILLS_DIR", old_skills))

        def deterministic(app, agent, stage, case, items):
            item = items[0]
            return {
                "status": "ok",
                "findings": [{
                    "id": "find-skill", "item_id": item["id"], "title": "Skill stage",
                    "text": "Staged deterministically.", "data": {"rate": 12}, "citations": [],
                }],
                "errors": [],
            }

        HANDLERS["test.deterministic"] = deterministic
        self.addCleanup(HANDLERS.pop, "test.deterministic", None)
        with tempfile.TemporaryDirectory() as td:
            skill = Path(td) / "soil" / "test-skill" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("SKILL-MARKER: narrate, never calculate a rate.\n")
            os.environ["PINAX_SKILLS_DIR"] = td
            agent_dir = self.root / "agents" / "skill-reader"
            agent_dir.mkdir(parents=True)
            (agent_dir / "agent.json").write_text(json.dumps({
                "schema": 1, "id": "skill-reader", "name": "Skill reader",
                "model": {"family": "none", "name": "no model"},
                "skill": "soil/test-skill",
                "stage": {"id": "skill-stage", "name": "Skill stage",
                          "accepts": ["soil_test"], "order": 5,
                          "handler": "test.deterministic"},
            }))
            self.app.reload_agents()
            captured = []
            real_synthesise = pipeline_mod.synthesise

            def wrapped(call, kind, evidence, facts=None, agent_ids=None, on_log=None, skills=None):
                def capture(messages):
                    captured.append(messages)
                    return call(messages)
                return real_synthesise(capture, kind, evidence, facts, agent_ids,
                                       on_log=on_log, skills=skills)

            pipeline_mod.synthesise = wrapped
            self.addCleanup(setattr, pipeline_mod, "synthesise", real_synthesise)
            case = self.app.create_case({"title": "Skill case", "crop": "tomato"})
            self.app.add_case_item(case["id"], {
                "kind": "soil_test", "label": "North Paddock",
                "data": {"coa_csv": "Parameter,Unit,LOR,---\npH (H2O),units,---,6.5\n"},
            })
            job = wait_job(self.app, self.app.submit_case_run(case["id"])["job_id"])
            self.assertEqual(job["state"], "succeeded", job.get("error"))
        self.assertTrue(captured)
        system = captured[0][0]["content"]
        self.assertIn("DOMAIN SKILL (prose, register and routing only)", system)
        self.assertIn("SKILL-MARKER: narrate, never calculate a rate.", system)
        self.assertIn("8. Preserve caveats", system)
        self.assertIn("EVIDENCE PACKET (JSON)", captured[0][1]["content"])

    def test_soil_test_fixture_runs_soil_read_and_feeds_evidence(self):
        from pinax.soil_engine import soil_engine_dir
        engine = soil_engine_dir(Path(__file__).resolve().parent.parent)
        if not ((engine / "soilengine/cli.py").is_file()
                and (engine / "profiles/default.json").is_file()):
            self.skipTest("soilengine is not available (set PINAX_SOIL_DIR)")
        # The app uses a throwaway root, so point the stage at the checkout
        # discovered from the repository instead of its default sibling.
        old_soil_dir = os.environ.get("PINAX_SOIL_DIR")
        os.environ["PINAX_SOIL_DIR"] = str(engine)

        def restore_soil_dir():
            if old_soil_dir is None:
                os.environ.pop("PINAX_SOIL_DIR", None)
            else:
                os.environ["PINAX_SOIL_DIR"] = old_soil_dir

        self.addCleanup(restore_soil_dir)
        fixture = (Path(__file__).resolve().parent / "fixtures"
                   / "example-soil-multi-sample.csv").read_text()
        agent_dir = self.root / "agents" / "soil-reader-test"
        agent_dir.mkdir(parents=True)
        (agent_dir / "agent.json").write_text(json.dumps({
            "schema": 1, "id": "soil-reader-test", "name": "Soil reader test",
            "model": {"family": "none", "name": "deterministic soilengine"},
            "stage": {"id": "soil-reading-test", "name": "Soil test reading",
                      "accepts": ["soil_test"], "order": 5,
                      "handler": "soil.read",
                      "options": {"system": "regenerative", "profile": "default"}},
        }))
        self.app.reload_agents()
        case = self.app.create_case({"title": "Soil case", "crop": "tomato"})
        self.app.add_case_item(case["id"], {
            "kind": "soil_test", "label": "North Paddock",
            "data": {"coa_csv": fixture},
        })
        job = wait_job(self.app, self.app.submit_case_run(case["id"])["job_id"])
        self.assertEqual(job["state"], "succeeded", job.get("error"))
        view = self.app.case_view(case["id"])
        plan_entry = [p for p in view["plan"] if p["agent"] == "soil-reader-test"][0]
        self.assertEqual(plan_entry["model"]["family"], "none")
        self.assertNotIn("bundle", plan_entry["stage"])
        run = [r for r in view["runs"] if r["agent"] == "soil-reader-test"][0]
        self.assertEqual(run["status"], "ok")
        self.assertIsNone(run["bundle"])
        findings = run["findings"]
        self.assertEqual(len(findings), 3)
        for finding in findings:
            self.assertIn("rule_codes", finding["data"])
            self.assertIsInstance(finding["data"]["rule_codes"], list)
            self.assertIn("program", finding["data"])
            self.assertIn("ideal_ppm", finding["data"])
        evidence = view["latest_report_data"]["evidence"]
        stage_ids = [eid for eid in evidence if eid.startswith("S:")]
        self.assertTrue(stage_ids, list(evidence))
        values = [value for eid in stage_ids for value in evidence[eid]["values"]]
        program_numbers = [line["kg_ha"] for finding in findings
                           for line in finding["data"]["program"]]
        self.assertTrue(program_numbers)
        for number in program_numbers:
            self.assertTrue(any(abs(number - value) < 1e-9 for value in values), number)
        ideal_numbers = [value for finding in findings
                         for value in finding["data"]["ideal_ppm"].values()]
        for number in ideal_numbers:
            self.assertTrue(any(abs(number - value) < 1e-9 for value in values), number)

    def add_photo_for(self, app, case_id):
        return app.add_case_item(case_id, {
            "kind": "weed_photo", "files": [{"name": "weed.png", "content_b64": base64.b64encode(PNG).decode()}],
        })


class RemoteProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.port = free_port()
        script = self.root / "model_server.py"
        script.write_text(FAKE_MODEL)
        self.proc = subprocess.Popen([sys.executable, str(script), str(self.port)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise AssertionError("fake remote provider did not start")

        model_dir = self.root / "models" / "remote-curator"
        model_dir.mkdir(parents=True)
        (model_dir / "model.json").write_text(json.dumps({
            "schema": 1, "id": "remote-curator", "name": "Remote Curator",
            "family": "minicpm5", "served_as": "FakeCurator",
            "roles": ["curator", "evaluator"], "priority": 100,
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{self.port}/v1",
                "served_as": "FakeCurator",
                "api_key_env": "PINAX_TEST_REMOTE_KEY",
                "sampling": {"temperature": 0.2, "top_p": 0.95, "min_p": 0.0,
                             "max_tokens": 1200,
                             "chat_template_kwargs": {"enable_thinking": False}},
            },
        }))
        agent_dir = self.root / "agents" / "remote-demo"
        agent_dir.mkdir(parents=True)
        (agent_dir / "agent.json").write_text(json.dumps({
            "schema": 1, "id": "remote-demo", "name": "Remote demo",
            "model": {"family": "minicpm5", "name": "MiniCPM5-1B"},
        }))
        self._saved = {k: os.environ.get(k) for k in
                       ("PINAX_TEST_REMOTE_KEY", "PINAX_CURATOR_MODEL", "PINAX_REMOTE_ROLES")}
        os.environ["PINAX_TEST_REMOTE_KEY"] = "test-key"
        os.environ["PINAX_REMOTE_ROLES"] = "curator,evaluator"
        os.environ.pop("PINAX_CURATOR_MODEL", None)
        self.app = App(self.root)

    def tearDown(self):
        self.app.shutdown()
        self.proc.terminate()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=3)
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_first_pick_remote_provider_drives_a_briefing_without_a_local_process(self):
        harness = self.app.harness_view()
        self.assertEqual(self.app.curator_model_id, "remote-curator")
        self.assertTrue(harness["configured"])
        self.assertTrue(harness["available"])
        self.assertEqual(harness["model"]["provider"], "openai-compatible")
        self.assertEqual(harness["model"]["processes"], [])
        self.app.reports.add("remote-demo", {
            "schema": 1, "kind": "eval", "summary": "eval: 42% top-1", "outcome": "ok",
            "metrics": {"accuracy": 0.42, "n": 50},
        })
        job = wait_job(self.app, self.app.submit_briefing({})["job_id"])
        self.assertEqual(job["state"], "succeeded", job.get("error"))
        briefing = self.app.briefing_detail(self.app.briefing_list()[0]["id"])
        self.assertEqual(briefing["synthesis"]["model_id"], "remote-curator")
        self.assertIn(briefing["synthesis"]["status"], ("synthesised", "partial"))
        self.assertEqual(len(briefing["feedback"]), 1)
        self.assertEqual(briefing["feedback"][0]["agent"], "remote-demo")
        self.assertFalse(self.app.slot.snapshot()["busy"])
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/_requests", timeout=5) as response:
            requests = json.loads(response.read().decode())["requests"]
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["authorization"], "Bearer test-key")
        self.assertEqual(requests[0]["body"]["model"], "FakeCurator")
        self.assertEqual(requests[0]["body"]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(requests[0]["body"]["max_tokens"], 1200)

    def test_missing_provider_key_skips_the_remote_model(self):
        os.environ.pop("PINAX_TEST_REMOTE_KEY", None)
        other = App(self.root)
        try:
            harness = other.harness_view()
            self.assertFalse(harness["available"])
            self.assertIn("PINAX_TEST_REMOTE_KEY", other.curator_selection)
            # With no fallback declared, no model is selected; the unavailable
            # provider is still shown as a display candidate so the Agents
            # view can name the missing key.
            self.assertIsNone(other.curator_model_id)
            self.assertEqual(harness["curator"]["display_model_id"], "remote-curator")
            self.assertEqual(harness["model"]["provider"], "openai-compatible")
            self.assertTrue(harness["curator"]["override"] is None)
        finally:
            other.shutdown()


if __name__ == "__main__":
    unittest.main()
