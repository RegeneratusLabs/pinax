import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pinax.supervisor import Supervisor


class OkHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            body = b'{"status":"ok"}'
        elif self.path == "/v1/models":
            model_id = getattr(self.server, "model_id", "/models/MiniCPM-V-4_7-1B-Q4_K_M.gguf")
            body = json.dumps({"data": [{"id": model_id}]}).encode()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sup = Supervisor(Path(self.tmp.name) / "logs")

    def tearDown(self):
        self.sup.shutdown()
        self.tmp.cleanup()

    def test_starts_and_stops_an_owned_process(self):
        spec = {
            "name": "sleeper",
            "argv": [sys.executable, "-c", "import time; time.sleep(60)"],
            "env": {},
            "health": None,
            "timeout_s": 5,
        }
        result = self.sup.start("demo", [spec], Path(self.tmp.name))
        self.assertTrue(result["ok"], result.get("error"))
        state = self.sup.status("demo", [spec])[0]
        self.assertTrue(state["running"])
        self.assertTrue(state["owned"])
        self.assertIsInstance(state["pid"], int)

        stopped = self.sup.stop("demo")
        self.assertEqual(stopped["stopped"], ["sleeper"])
        self.assertFalse(self.sup.status("demo", [spec])[0]["running"])

    def test_a_second_start_does_not_restart_a_running_process(self):
        spec = {
            "name": "sleeper",
            "argv": [sys.executable, "-c", "import time; time.sleep(60)"],
            "env": {},
            "health": None,
            "timeout_s": 5,
        }
        self.assertTrue(self.sup.start("demo", [spec], Path(self.tmp.name))["ok"])
        pid = self.sup.status("demo", [spec])[0]["pid"]
        self.assertTrue(self.sup.start("demo", [spec], Path(self.tmp.name))["ok"])
        self.assertEqual(self.sup.status("demo", [spec])[0]["pid"], pid)

    def test_verify_rejects_a_server_with_the_wrong_model(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), OkHandler)
        httpd.model_id = "/models/foreign.gguf"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        spec = {
            "name": "narrator",
            "argv": [sys.executable, "-c", "pass"],
            "env": {},
            "health": base + "/health",
            "verify": [{"url": base + "/v1/models", "contains": "augury-3-vl"}],
            "timeout_s": 2,
        }
        try:
            state = self.sup.status("demo", [spec])[0]
            self.assertFalse(state["healthy"])
            self.assertFalse(state["running"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_a_failed_start_reports_the_log_tail(self):
        spec = {
            "name": "broken",
            "argv": [sys.executable, "-c", "import sys; print('no engine here'); sys.exit(3)"],
            "env": {},
            "health": "http://127.0.0.1:65534/health",
            "timeout_s": 5,
        }
        result = self.sup.start("demo", [spec], Path(self.tmp.name))
        self.assertFalse(result["ok"])
        self.assertIn("exited with code 3", result["error"])
        self.assertIn("no engine here", result["error"])

    def test_an_already_running_server_is_adopted_not_restarted(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), OkHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{httpd.server_address[1]}/health"
        spec = {
            "name": "web",
            "argv": [sys.executable, "-c", "raise SystemExit('the hub should not spawn this')"],
            "env": {},
            "health": url,
            "timeout_s": 2,
        }
        try:
            result = self.sup.start("demo", [spec], Path(self.tmp.name))
            self.assertTrue(result["ok"], result.get("error"))
            state = self.sup.status("demo", [spec])[0]
            self.assertTrue(state["running"])
            self.assertTrue(state["external"])
            self.assertFalse(state["owned"])

            stopped = self.sup.stop("demo")
            self.assertEqual(stopped["stopped"], [])
            self.assertTrue(stopped["external_left_running"])
            with urllib.request.urlopen(url, timeout=2) as response:
                self.assertEqual(response.status, 200)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
