import hashlib
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pinax.server import App, Handler, Server


class SmallHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            data = b'{"status":"ok"}'
        elif self.path == "/v1/models":
            data = b'{"data":[{"id":"/models/foreign.gguf"}]}'
        else:
            data = self.server.payload  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def write_pack(root: Path, with_processes: bool = False) -> None:
    pack = {
        "schema": 1,
        "id": "demo",
        "name": "Demo",
        "tagline": "A test pack.",
        "summary": "A capability used by the tests.",
        "kind": "static",
        "engine": {"python": "venv/bin/python", "default_dir": "demo", "require": ["venv/bin/python"]},
        "acquisition": "download",
        "artifacts": [
            {"id": "data", "label": "Data", "kind": "data", "path": "data.bin",
             "bytes": 4, "sha256": hashlib.sha256(b"data").hexdigest(), "url": "https://example.com/data.bin"},
        ],
        "launch": {"processes": [], "ui": "http://127.0.0.1:1/"},
    }
    if with_processes:
        pack["launch"]["processes"] = [
            {"name": "web", "argv": ["{python}", "-c", "pass"],
             "health": "http://127.0.0.1:65534/health", "startup_timeout_s": 2}
        ]
    pack_dir = root / "packs/demo"
    pack_dir.mkdir(parents=True)
    (pack_dir / "pack.json").write_text(json.dumps(pack))
    engine = root / "demo"
    (engine / "venv/bin").mkdir(parents=True)
    (engine / "venv/bin/python").write_text("")


def write_static_pack(root: Path) -> None:
    pack = {
        "schema": 1,
        "id": "atlas",
        "name": "Atlas",
        "tagline": "A static field atlas.",
        "summary": "No model, one HTML page.",
        "kind": "atlas",
        "artifacts": [],
        "ui": "/packs/atlas/atlas.html",
    }
    pack_dir = root / "packs/atlas"
    pack_dir.mkdir(parents=True)
    (pack_dir / "pack.json").write_text(json.dumps(pack))
    (pack_dir / "atlas.html").write_text("<h1>atlas</h1>")


class StaticPackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_static_pack(self.root)
        self.app = App(self.root)
        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.httpd.app = self.app
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.app.supervisor.shutdown()
        self.tmp.cleanup()

    def request(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path)
        response = conn.getresponse()
        payload = response.read()
        conn.close()
        return response.status, payload

    def test_a_static_capability_is_actionable_without_downloads_or_processes(self):
        view = self.app.capabilities()[0]
        self.assertTrue(view["ready"])
        self.assertTrue(view["active"])
        self.assertEqual(view["processes"], [])
        self.assertEqual(view["ui_url"], "/packs/atlas/atlas.html")

    def test_install_fails_visibly_when_a_static_ui_file_is_missing(self):
        (self.root / "packs/atlas/atlas.html").unlink()
        self.assertFalse(self.app.capabilities()[0]["ready"])
        job_id = self.app.install("atlas")["job_id"]
        self.assertIsNotNone(job_id)
        job = self.app.job(job_id)
        deadline = time.time() + 5
        while job["state"] == "running" and time.time() < deadline:
            time.sleep(0.02)
            job = self.app.job(job_id)
        self.assertEqual(job["state"], "failed")
        self.assertIn("UI file missing", job["error"])
        self.assertFalse(self.app.capabilities()[0]["ready"])

    def test_the_hub_serves_a_static_capability_ui(self):
        status, payload = self.request("/packs/atlas/atlas.html")
        self.assertEqual(status, 200)
        self.assertEqual(payload, b"<h1>atlas</h1>")

    def test_pack_files_cannot_escape_the_packs_directory(self):
        status, _payload = self.request("/packs/../pinax/server.py")
        self.assertEqual(status, 404)


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_pack(self.root)
        self.app = App(self.root)

    def tearDown(self):
        self.app.supervisor.shutdown()
        self.tmp.cleanup()

    def test_not_ready_until_the_artifact_is_on_disk(self):
        view = self.app.capabilities()[0]
        self.assertFalse(view["ready"])
        self.assertFalse(view["active"])
        self.assertEqual(view["artifacts"][0]["state"], "missing")
        self.assertEqual(view["download_bytes"], 4)

    def test_ready_pack_activates_without_processes(self):
        (self.root / "demo/data.bin").write_bytes(b"data")
        view = self.app.capabilities()[0]
        self.assertTrue(view["ready"])
        activated = self.app.activate("demo")
        self.assertTrue(activated["active"])

    def test_a_same_size_but_corrupt_file_is_refused_at_activation(self):
        (self.root / "demo/data.bin").write_bytes(b"XXXX")
        view = self.app.capabilities()[0]
        self.assertTrue(view["ready"])  # presence/size only for the poll
        with self.assertRaises(Exception) as ctx:
            self.app.activate("demo")
        self.assertEqual(getattr(ctx.exception, "status", None), 409)
        self.assertIn("verification", getattr(ctx.exception, "message", ""))
        self.assertFalse(self.app.capabilities()[0]["active"])

    def test_install_is_a_no_op_when_already_ready(self):
        (self.root / "demo/data.bin").write_bytes(b"data")
        result = self.app.install("demo")
        self.assertIsNone(result["job_id"])
        self.assertEqual(result["message"], "already installed")

    def test_unknown_capability_is_a_404(self):
        with self.assertRaises(Exception) as ctx:
            self.app.view(self.app.pack("nope"))
        self.assertEqual(getattr(ctx.exception, "status", None), 404)

    def test_activate_refuses_an_incomplete_pack(self):
        with self.assertRaises(Exception) as ctx:
            self.app.activate("demo")
        self.assertEqual(getattr(ctx.exception, "status", None), 409)


class InstallFlowTests(unittest.TestCase):
    def test_install_downloads_verifies_and_becomes_ready(self):
        payload = b"data"
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), SmallHandler)
        httpd.payload = payload
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                write_pack(root)
                manifest_path = root / "packs/demo/pack.json"
                pack = json.loads(manifest_path.read_text())
                pack["artifacts"][0]["url"] = f"http://127.0.0.1:{httpd.server_address[1]}/data.bin"
                pack["artifacts"][0]["sha256"] = hashlib.sha256(payload).hexdigest()
                manifest_path.write_text(json.dumps(pack))

                app = App(root)
                self.assertFalse(app.capabilities()[0]["ready"])
                job_id = app.install("demo")["job_id"]
                self.assertTrue(job_id)
                job = app.job(job_id)
                deadline = time.time() + 10
                while job["state"] == "running" and time.time() < deadline:
                    time.sleep(0.02)
                    job = app.job(job_id)
                self.assertEqual(job["state"], "succeeded", job.get("error"))
                view = app.capabilities()[0]
                self.assertTrue(view["ready"])
                self.assertEqual(view["artifacts"][0]["state"], "present")
                self.assertEqual(view["install"]["state"], "succeeded")
                self.assertTrue(app.activate("demo")["active"])

                # A same-size corrupted file must be noticed and replaced.
                (root / "demo/data.bin").write_bytes(b"XXXX")
                repair_id = app.install("demo")["job_id"]
                self.assertIsNotNone(repair_id)
                repair = app.job(repair_id)
                deadline = time.time() + 10
                while repair["state"] == "running" and time.time() < deadline:
                    time.sleep(0.02)
                    repair = app.job(repair_id)
                self.assertEqual(repair["state"], "succeeded", repair.get("error"))
                self.assertEqual((root / "demo/data.bin").read_bytes(), payload)
                app.supervisor.shutdown()
        finally:
            httpd.shutdown()
            httpd.server_close()


class InstallerFlowTests(unittest.TestCase):
    def test_installer_command_runs_and_is_verified(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pack = {
                "schema": 1,
                "id": "demo",
                "name": "Demo",
                "tagline": "A test pack.",
                "summary": "A capability used by the tests.",
                "kind": "static",
                "engine": {"python": "venv/bin/python", "default_dir": "demo",
                           "require": ["venv/bin/python"]},
                "acquisition": "installer",
                "install": {"commands": [{
                    "label": "make the artifact",
                    "argv": [sys.executable, "-c",
                             "import pathlib; pathlib.Path('data.bin').write_bytes(b'data')"],
                    "timeout_s": 30,
                }]},
                "artifacts": [{"id": "data", "label": "Data", "kind": "data",
                               "path": "data.bin", "bytes": 4}],
                "launch": {"processes": [], "ui": "http://127.0.0.1:1/"},
            }
            pack_dir = root / "packs/demo"
            pack_dir.mkdir(parents=True)
            (pack_dir / "pack.json").write_text(json.dumps(pack))
            engine = root / "demo"
            (engine / "venv/bin").mkdir(parents=True)
            (engine / "venv/bin/python").write_text("")

            app = App(root)
            self.assertFalse(app.capabilities()[0]["ready"])
            job_id = app.install("demo")["job_id"]
            job = app.job(job_id)
            deadline = time.time() + 10
            while job["state"] == "running" and time.time() < deadline:
                time.sleep(0.02)
                job = app.job(job_id)
            self.assertEqual(job["state"], "succeeded", job.get("error"))
            self.assertTrue((engine / "data.bin").is_file())
            self.assertTrue(app.capabilities()[0]["ready"])
            self.assertTrue(any("make the artifact" in line for line in job["log"]))
            app.supervisor.shutdown()


class RealManifestTests(unittest.TestCase):
    def test_shipped_packs_are_valid(self):
        from pinax.packs import load_packs, resolve_pack

        root = Path(__file__).resolve().parent.parent
        packs = load_packs(root / "packs")
        self.assertEqual([p["id"] for p in packs],
                         ["augury", "orgstandardsbot", "phyllomancy", "soil"])
        for pack in packs:
            if pack["id"] == "soil":
                self.assertEqual(pack["artifacts"], [])
                self.assertEqual(pack["engine"]["dir_env"], "PINAX_SOIL_DIR")
                self.assertEqual(pack["engine"]["default_dir"], "../soilengine")
                self.assertEqual(pack["engine"]["repo"],
                                 "https://github.com/RegeneratusLabs/soilengine")
                self.assertNotIn("fallback_dir", pack["engine"])
                self.assertNotIn("launch", pack)
                self.assertTrue(pack["ui"])
                resolved = resolve_pack(pack, root)
                self.assertEqual(resolved["processes"], [])
                # CI has no engine checkout; a clone of the public engine beside
                # this repository makes the pack ready.
                if (root.parent / "soilengine").is_dir():
                    self.assertTrue(resolved["engine_present"])
                    self.assertTrue(resolved["ready"])
                continue
            self.assertTrue(pack["artifacts"])
            for art in pack["artifacts"]:
                if art.get("sha256"):
                    self.assertEqual(len(art["sha256"]), 64)

    def test_app_boots_with_shipped_agents_from_the_vendored_skills_tree(self):
        root = Path(__file__).resolve().parent.parent
        old = os.environ.pop("PINAX_SKILLS_DIR", None)
        try:
            app = App(root)
            try:
                self.assertIn("soil-reader", app.agents)
                self.assertEqual(app.agents["soil-reader"]["stage"]["handler"], "soil.read")
            finally:
                app.shutdown()
        finally:
            if old is not None:
                os.environ["PINAX_SKILLS_DIR"] = old

    def test_shipped_soil_agent_manifest_is_valid(self):
        import os
        import tempfile
        from pinax.agents import load_agents

        root = Path(__file__).resolve().parent.parent
        old = os.environ.get("PINAX_SKILLS_DIR")
        with tempfile.TemporaryDirectory() as td:
            skill = Path(td) / "soil" / "soil-amendment-engine" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("# Soil amendment engine\n")
            os.environ["PINAX_SKILLS_DIR"] = td
            try:
                agents = {a["id"]: a for a in load_agents(root / "agents",
                                                          {"augury", "orgstandardsbot",
                                                           "phyllomancy", "soil"})}
            finally:
                if old is None:
                    os.environ.pop("PINAX_SKILLS_DIR", None)
                else:
                    os.environ["PINAX_SKILLS_DIR"] = old
        soil = agents["soil-reader"]
        self.assertEqual(soil["pack"], "soil")
        self.assertEqual(soil["skill"], "soil/soil-amendment-engine")
        self.assertEqual(soil["model"]["family"], "none")
        self.assertEqual(soil["stage"]["handler"], "soil.read")
        self.assertEqual(soil["stage"]["accepts"], ["soil_test"])
        self.assertEqual(soil["stage"]["options"],
                         {"system": "regenerative", "profile": "default"})
        self.assertNotIn("bundle", soil["stage"])


class VerifyFlowTests(unittest.TestCase):
    def test_a_resolved_verify_check_prevents_adopting_a_foreign_server(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), SmallHandler)
        httpd.payload = b"data"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                write_pack(root)
                manifest_path = root / "packs/demo/pack.json"
                pack = json.loads(manifest_path.read_text())
                base = f"http://127.0.0.1:{httpd.server_address[1]}"
                pack["launch"]["processes"] = [{
                    "name": "web",
                    "argv": [sys.executable, "-c", "pass"],
                    "health": base + "/health",
                    "verify": [{"url": base + "/v1/models", "contains": "augury-3-vl"}],
                    "startup_timeout_s": 2,
                }]
                manifest_path.write_text(json.dumps(pack))
                (root / "demo/data.bin").write_bytes(b"data")
                app = App(root)
                with self.assertRaises(Exception) as ctx:
                    app.activate("demo")
                self.assertEqual(getattr(ctx.exception, "status", None), 502)
                self.assertIn("exited", getattr(ctx.exception, "message", ""))
                self.assertFalse(app.capabilities()[0]["active"])
                app.supervisor.shutdown()
        finally:
            httpd.shutdown()
            httpd.server_close()


class HttpSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_pack(self.root)
        self.app = App(self.root)
        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.httpd.app = self.app
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.app.supervisor.shutdown()
        self.tmp.cleanup()

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        payload = response.read()
        conn.close()
        return response.status, payload

    def test_cross_origin_post_is_refused(self):
        status, payload = self.request(
            "POST", "/api/capabilities/demo/deactivate",
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
            body="{}",
        )
        self.assertEqual(status, 403)
        self.assertIn(b"cross-origin", payload)

    def test_same_origin_post_is_allowed(self):
        status, _ = self.request(
            "POST", "/api/capabilities/demo/deactivate",
            headers={"Content-Type": "application/json",
                     "Origin": f"http://127.0.0.1:{self.port}"},
            body="{}",
        )
        self.assertEqual(status, 200)

    def test_a_foreign_host_header_is_refused(self):
        status, _ = self.request(
            "POST", "/api/capabilities/demo/deactivate",
            headers={"Content-Type": "application/json", "Host": "evil.example"},
            body="{}",
        )
        self.assertEqual(status, 403)

    def test_trusted_proxy_host_is_allowed_with_matching_origin_only(self):
        old = os.environ.get("PINAX_TRUSTED_HOSTS")
        os.environ["PINAX_TRUSTED_HOSTS"] = "pinax.example.ts.net:8443, proxy.example:9443"
        try:
            status, _ = self.request(
                "POST", "/api/capabilities/demo/deactivate",
                headers={"Content-Type": "application/json",
                         "Host": "pinax.example.ts.net:8443",
                         "Origin": "https://pinax.example.ts.net:8443"},
                body="{}",
            )
            self.assertEqual(status, 200)
            status, _ = self.request(
                "POST", "/api/capabilities/demo/deactivate",
                headers={"Content-Type": "application/json",
                         "Host": "pinax.example.ts.net:8443",
                         "Origin": "https://evil.example"},
                body="{}",
            )
            self.assertEqual(status, 403)
            status, _ = self.request(
                "POST", "/api/capabilities/demo/deactivate",
                headers={"Content-Type": "application/json",
                         "Host": "other.example.ts.net:8443"},
                body="{}",
            )
            self.assertEqual(status, 403)
        finally:
            if old is None:
                os.environ.pop("PINAX_TRUSTED_HOSTS", None)
            else:
                os.environ["PINAX_TRUSTED_HOSTS"] = old

    def test_trusted_hosts_parser_ignores_malformed_entries(self):
        from pinax.server import parse_trusted_hosts
        self.assertEqual(
            parse_trusted_hosts({"PINAX_TRUSTED_HOSTS": "A.example:8443, https://b.example, c.example/path, , d.example:443"}),
            {"a.example:8443", "d.example:443"},
        )

    def test_health_and_capabilities_are_read_only(self):
        status, payload = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["packs"], 1)


class ReclaimOrderTests(unittest.TestCase):
    """A no-process pack must not reclaim a running reader's model slot."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._write_reader()
        self._write_no_process_pack()
        self.app = App(self.root)

    def tearDown(self):
        self.app.shutdown()
        self.tmp.cleanup()

    def _write_reader(self):
        engine = self.root / "reader-engine"
        engine.mkdir()
        (engine / "keep.py").write_text("")
        pack_dir = self.root / "packs/reader"
        pack_dir.mkdir(parents=True)
        (pack_dir / "pack.json").write_text(json.dumps({
            "schema": 1, "id": "reader", "name": "Reader", "tagline": "Test.",
            "summary": "A running reader for the reclaim test.", "kind": "test",
            "engine": {"python": sys.executable, "default_dir": "reader-engine",
                       "require": ["keep.py"]},
            "acquisition": "download", "artifacts": [],
            "launch": {
                "processes": [{
                    "name": "web",
                    "argv": [sys.executable, "-c", "import time; time.sleep(60)"],
                    "startup_timeout_s": 5,
                }],
                "ui": "http://127.0.0.1:1/",
            },
        }))

    def _write_no_process_pack(self):
        engine = self.root / "soil-engine"
        engine.mkdir()
        (engine / "soilengine").mkdir()
        (engine / "soilengine/cli.py").write_text("")
        (engine / "profiles").mkdir()
        (engine / "profiles/default.json").write_text("{}")
        pack_dir = self.root / "packs/soil"
        pack_dir.mkdir(parents=True)
        (pack_dir / "pack.json").write_text(json.dumps({
            "schema": 1, "id": "soil", "name": "Soil", "tagline": "Test.",
            "summary": "A deterministic pack with no processes.", "kind": "analysis",
            "engine": {"python": "python3", "default_dir": "soil-engine",
                       "require": ["soilengine/cli.py", "profiles/default.json"]},
            "acquisition": "download", "artifacts": [], "ui": "/packs/soil/ui.html",
        }))
        (pack_dir / "ui.html").write_text("<h1>soil</h1>")

    def test_a_no_process_pack_does_not_stop_a_running_reader(self):
        self.app.start_bundle({"pack": "reader"})
        reader = resolve_pack_for(self.app, "reader")
        self.assertTrue(self.app.supervisor.status(
            "reader", reader["processes"])[0]["running"])

        self.assertEqual(self.app.start_bundle({"pack": "soil"}), {"pack": "soil"})

        self.assertTrue(self.app.supervisor.status(
            "reader", reader["processes"])[0]["running"])


def resolve_pack_for(app, pack_id):
    from pinax.packs import resolve_pack
    return resolve_pack(app.packs[pack_id], app.root)


if __name__ == "__main__":
    unittest.main()
