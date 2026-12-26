import base64
import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from pinax.server import App, Handler, Server

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def write_agent(root: Path, agent_id: str, **extra):
    d = root / "agents" / agent_id
    d.mkdir(parents=True, exist_ok=True)
    agent = {
        "schema": 1, "id": agent_id, "name": agent_id.title(),
        "model": {"family": "minicpm5", "name": "MiniCPM5-1B"},
        "metrics": {"accuracy": {"unit": "ratio", "direction": "up"}},
    }
    agent.update(extra)
    (d / "agent.json").write_text(json.dumps(agent))


class HarnessServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_agent(self.root, "demo-agent")
        self.app = App(self.root)
        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.httpd.app = self.app
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.app.shutdown()
        self.tmp.cleanup()

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"} if body is not None else {}
        data = json.dumps(body) if body is not None else None
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        payload = response.read()
        conn.close()
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            parsed = payload
        return response.status, parsed

    def raw_get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", path)
        response = conn.getresponse()
        headers = {k.lower(): v for k, v in response.getheaders()}
        body = response.read()
        conn.close()
        return response.status, headers, body

    def wait_job(self, job_id, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, job = self.request("GET", f"/api/jobs/{job_id}")
            self.assertEqual(status, 200)
            if job["state"] != "running":
                return job
            time.sleep(0.02)
        raise AssertionError("job did not finish")

    def test_report_routes_validate_and_persist(self):
        status, body = self.request("POST", "/api/agents/demo-agent/reports", {
            "schema": 1, "kind": "eval", "summary": "eval: 42% accuracy",
            "metrics": {"accuracy": 0.42, "n": 50}, "outcome": "ok",
        })
        self.assertEqual(status, 201, body)
        rid = body["id"]
        status, again = self.request("POST", "/api/agents/demo-agent/reports", {
            "schema": 1, "id": rid, "kind": "eval", "summary": "eval: 42% accuracy",
            "metrics": {"accuracy": 0.42, "n": 50}, "outcome": "ok",
        })
        self.assertEqual(status, 200)
        self.assertTrue(again["duplicate"])
        status, conflict = self.request("POST", "/api/agents/demo-agent/reports", {
            "schema": 1, "id": rid, "kind": "note", "summary": "different",
        })
        self.assertEqual(status, 409)
        status, bad = self.request("POST", "/api/agents/demo-agent/reports", {
            "schema": 1, "kind": "run", "summary": "x", "metrics": {"x": True},
        })
        self.assertEqual(status, 400)
        status, unknown = self.request("POST", "/api/agents/nope/reports", {
            "schema": 1, "kind": "note", "summary": "x",
        })
        self.assertEqual(status, 404)
        status, listing = self.request("GET", "/api/reports?agent=demo-agent")
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["reports"]), 1)
        status, detail = self.request("GET", f"/api/reports/{rid}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["metrics"]["accuracy"], 0.42)
        status, agents = self.request("GET", "/api/agents")
        self.assertEqual(status, 200)
        agent = agents["agents"][0]
        self.assertEqual(agent["report_count"], 1)
        self.assertEqual(agent["status"], "reporting")
        self.assertEqual(agent["last_report"]["id"], rid)

    def test_reload_agents_keeps_previous_registry_on_error(self):
        write_agent(self.root, "second-agent")
        status, body = self.request("POST", "/api/agents/reload", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["agents"], 2)
        bad = self.root / "agents" / "broken"
        bad.mkdir()
        (bad / "agent.json").write_text("{not json")
        status, body = self.request("POST", "/api/agents/reload", {})
        self.assertEqual(status, 400)
        status, listing = self.request("GET", "/api/agents")
        self.assertEqual(len(listing["agents"]), 2)

    def test_case_to_briefing_flow_over_http(self):
        status, health = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["agents"], 1)
        self.assertEqual(health["reports"], 0)
        status, case = self.request("POST", "/api/cases", {
            "title": "North paddock", "grower": "Sam", "site": "Block 2", "crop": "tomato",
        })
        self.assertEqual(status, 200, case)
        cid = case["id"]
        status, item = self.request("POST", f"/api/cases/{cid}/items", {
            "kind": "leaf_photo", "label": "Lower leaf", "data": {"crop": "tomato"},
            "files": [{"name": "leaf.png", "content_b64": base64.b64encode(PNG).decode()}],
        })
        self.assertEqual(status, 200, item)
        self.assertTrue(item["id"].startswith("item-"))
        status, view = self.request("GET", f"/api/cases/{cid}")
        self.assertEqual(status, 200)
        self.assertEqual(len(view["items"]), 1)
        self.assertEqual(view["status"], "needs_run")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", f"/api/cases/{cid}/items/{item['id']}/files/0")
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.read(), PNG)
        conn.close()
        status, _missing = self.request("GET", f"/api/cases/{cid}/items/{item['id']}/files/9")
        self.assertEqual(status, 404)
        status, _negative = self.request("GET", f"/api/cases/{cid}/items/{item['id']}/files/-1")
        self.assertEqual(status, 404)
        status, run = self.request("POST", f"/api/cases/{cid}/run", {})
        self.assertEqual(status, 200, run)
        job = self.wait_job(run["job_id"])
        self.assertEqual(job["state"], "succeeded", job.get("error"))
        status, view = self.request("GET", f"/api/cases/{cid}")
        self.assertEqual(view["status"], "needs_attention")  # no curator model in this fixture
        self.assertEqual(view["latest_report_data"]["synthesis"]["status"], "facts-only")
        self.assertEqual(len(view["runs"]), 0)
        # A report submitted directly and a briefing with no curator.
        status, _ = self.request("POST", "/api/agents/demo-agent/reports", {
            "schema": 1, "kind": "eval", "summary": "eval done", "outcome": "ok",
            "metrics": {"accuracy": 0.4},
        })
        self.assertEqual(status, 201)
        status, job_resp = self.request("POST", "/api/briefings", {"agents": ["demo-agent"]})
        self.assertEqual(status, 200, job_resp)
        job = self.wait_job(job_resp["job_id"])
        self.assertEqual(job["state"], "succeeded", job.get("error"))
        status, briefings = self.request("GET", "/api/briefings")
        self.assertEqual(len(briefings["briefings"]), 1)
        summary = briefings["briefings"][0]
        self.assertEqual(summary["status"], "facts-only")
        status, briefing = self.request("GET", f"/api/briefings/{summary['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(briefing["facts"]["agents"]["demo-agent"]["reports"], 1)
        self.assertEqual(briefing["feedback"], [])
        status, scheduler = self.request("GET", "/api/scheduler")
        self.assertEqual(status, 200)
        self.assertFalse(scheduler["busy"])
        status, models = self.request("GET", "/api/models")
        self.assertEqual(models["models"], [])
        status, harness = self.request("GET", "/api/harness")
        self.assertFalse(harness["configured"])
        # bad run and bad briefing input
        status, _ = self.request("POST", "/api/cases/nope/run", {})
        self.assertEqual(status, 404)
        status, _ = self.request("POST", "/api/briefings", {"agents": ["nope"]})
        self.assertEqual(status, 400)
        status, _ = self.request("POST", "/api/briefings", {"since": "2026-02-01T00:00:00Z", "until": "2026-01-01T00:00:00Z"})
        self.assertEqual(status, 400)


    def test_uploaded_html_is_served_only_as_an_attachment(self):
        status, case = self.request("POST", "/api/cases", {"title": "Upload case"})
        self.assertEqual(status, 200)
        html = b"<html><body><script>alert(1)</script></body></html>"
        status, item = self.request("POST", f"/api/cases/{case['id']}/items", {
            "kind": "soil_test", "data": {"ph": 6.1},
            "files": [{"name": "lab-report.html", "content_b64": base64.b64encode(html).decode()}],
        })
        self.assertEqual(status, 200, item)
        status, headers, body = self.raw_get(
            f"/api/cases/{case['id']}/items/{item['id']}/files/0")
        self.assertEqual(status, 200)
        self.assertEqual(body, html)
        self.assertEqual(headers.get("content-type"), "application/octet-stream")
        self.assertIn("attachment", headers.get("content-disposition", ""))
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")

    def test_cancel_case_does_not_cancel_another_kind_of_job(self):
        status, case = self.request("POST", "/api/cases", {"title": "Scoped cancel"})
        self.assertEqual(status, 200)
        foreign = self.app.jobs.create("briefings", "briefing")
        with self.assertRaises(Exception) as ctx:
            self.app.cancel_case(case["id"], {"job_id": foreign.id})
        self.assertEqual(getattr(ctx.exception, "status", None), 400)
        self.assertNotIn("cancel_requested", foreign.__dict__)

if __name__ == "__main__":
    unittest.main()
