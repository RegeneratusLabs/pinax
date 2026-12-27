import json
import os
import tempfile
import unittest
from pathlib import Path

from pinax.packs import PackError, load_packs, resolve_pack, validate_pack


def manifest(**overrides):
    pack = {
        "schema": 1,
        "id": "demo",
        "name": "Demo",
        "tagline": "A test pack.",
        "summary": "A capability used by the tests.",
        "kind": "vision",
        "engine": {
            "python": "venv/bin/python",
            "default_dir": "demo",
            "require": ["venv/bin/python", "bin/server*"],
        },
        "acquisition": "download",
        "artifacts": [
            {"id": "model", "label": "Model", "kind": "model", "path": "models/m.bin",
             "bytes": 4, "sha256": "0" * 64, "url": "https://example.com/m.bin"},
        ],
        "launch": {
            "processes": [{
                "name": "web", "argv": ["{python}", "serve.py"],
                "health": "http://127.0.0.1:1/health",
                "verify": [{"url": "http://127.0.0.1:1/v1/models", "contains": "demo"}],
            }],
            "ui": "http://127.0.0.1:1/",
        },
    }
    pack.update(overrides)
    return pack


class PackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.pack_dir = self.root / "packs/demo"
        self.pack_dir.mkdir(parents=True)
        self.engine = self.root / "demo"
        (self.engine / "venv/bin").mkdir(parents=True)
        (self.engine / "venv/bin/python").write_text("")
        (self.engine / "bin").mkdir()
        (self.engine / "bin/server-1").write_text("")

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("PINAX_TEST_DIR", None)
        os.environ.pop("PINAX_DEMO_UI_URL", None)

    def test_load_and_validate(self):
        pack = manifest()
        validate_pack(pack)
        (self.pack_dir / "pack.json").write_text(json.dumps(pack))
        loaded = load_packs(self.root / "packs")
        self.assertEqual([p["id"] for p in loaded], ["demo"])

    def test_resolved_artifacts_expose_the_declared_sha256(self):
        (self.pack_dir / "pack.json").write_text(json.dumps(manifest()))
        pack = load_packs(self.root / "packs")[0]
        artifact = resolve_pack(pack, self.root)["artifacts"][0]
        self.assertEqual(artifact["id"], "model")
        self.assertEqual(artifact["sha256"], "0" * 64)

    def test_ready_tracks_artifacts_and_require_globs(self):
        (self.pack_dir / "pack.json").write_text(json.dumps(manifest()))
        pack = load_packs(self.root / "packs")[0]
        resolved = resolve_pack(pack, self.root)
        self.assertTrue(resolved["engine_present"])
        self.assertFalse(resolved["ready"])
        self.assertEqual(resolved["artifacts"][0]["state"], "missing")
        self.assertEqual(resolved["download_bytes"], 4)

        (self.engine / "models").mkdir()
        (self.engine / "models/m.bin").write_bytes(b"data")
        resolved = resolve_pack(pack, self.root)
        self.assertTrue(resolved["ready"])
        self.assertEqual(resolved["download_bytes"], 0)

        (self.engine / "bin/server-1").unlink()
        resolved = resolve_pack(pack, self.root)
        self.assertFalse(resolved["engine_present"])
        self.assertIn("bin/server*", resolved["missing_requires"])

    def test_env_override_selects_the_engine_dir(self):
        (self.pack_dir / "pack.json").write_text(json.dumps(manifest()))
        pack = load_packs(self.root / "packs")[0]
        alt = self.root / "elsewhere"
        (alt / "venv/bin").mkdir(parents=True)
        (alt / "venv/bin/python").write_text("")
        (alt / "bin").mkdir()
        (alt / "bin/server-9").write_text("")
        os.environ["PINAX_TEST_DIR"] = str(alt)
        pack["engine"]["dir_env"] = "PINAX_TEST_DIR"
        resolved = resolve_pack(pack, self.root)
        self.assertEqual(resolved["engine"], alt.resolve())
        self.assertTrue(resolved["engine_present"])

    def test_env_override_selects_the_reader_ui_url(self):
        (self.pack_dir / "pack.json").write_text(json.dumps(manifest()))
        pack = load_packs(self.root / "packs")[0]
        self.assertEqual(resolve_pack(pack, self.root)["ui_url"], "http://127.0.0.1:1/")
        os.environ["PINAX_DEMO_UI_URL"] = "https://field.example/demo/"
        self.assertEqual(resolve_pack(pack, self.root)["ui_url"], "https://field.example/demo/")

    def test_engine_fallback_dir_is_used_when_the_default_is_absent(self):
        pack = manifest(engine={
            "python": "venv/bin/python", "default_dir": "missing-engine",
            "fallback_dir": str(self.engine), "require": ["venv/bin/python"],
        })
        validate_pack(pack)
        (self.pack_dir / "pack.json").write_text(json.dumps(pack))
        loaded = load_packs(self.root / "packs")[0]
        resolved = resolve_pack(loaded, self.root)
        self.assertEqual(resolved["engine"], self.engine.resolve())
        self.assertTrue(resolved["engine_present"])
        bad = manifest(engine={"python": "venv/bin/python", "default_dir": "demo",
                               "fallback_dir": 5})
        with self.assertRaises(PackError):
            validate_pack(bad)

    def test_launch_placeholders_expand(self):
        (self.pack_dir / "pack.json").write_text(json.dumps(manifest()))
        pack = load_packs(self.root / "packs")[0]
        resolved = resolve_pack(pack, self.root)
        web = resolved["processes"][0]
        self.assertEqual(web["argv"][0], str(self.engine.resolve() / "venv/bin/python"))
        self.assertEqual(web["argv"][1], "serve.py")
        self.assertEqual(web["verify"], [{"url": "http://127.0.0.1:1/v1/models", "contains": "demo"}])

    def test_a_static_pack_needs_no_engine_and_is_ready_when_its_ui_exists(self):
        pack = {
            "schema": 1, "id": "atlas", "name": "Atlas", "tagline": "A static field atlas.",
            "summary": "No model, one HTML page.", "kind": "atlas",
            "artifacts": [], "ui": "/packs/atlas/atlas.html",
        }
        validate_pack(pack)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "packs/atlas").mkdir(parents=True)
            resolved = resolve_pack(pack, root)
            self.assertTrue(resolved["engine_present"])
            self.assertFalse(resolved["ready"])  # the UI file is not there yet
            (root / "packs/atlas/atlas.html").write_text("<h1>atlas</h1>")
            resolved = resolve_pack(pack, root)
            self.assertTrue(resolved["ready"])
            self.assertEqual(resolved["processes"], [])
            self.assertEqual(resolved["ui_url"], "/packs/atlas/atlas.html")

    def test_a_pack_without_an_engine_cannot_launch_or_install(self):
        with self.assertRaises(PackError):
            validate_pack(manifest(engine=None))
        with self.assertRaises(PackError):
            validate_pack({"schema": 1, "id": "atlas", "name": "Atlas", "tagline": "t",
                           "summary": "s", "kind": "atlas", "artifacts": [],
                           "ui": "/packs/atlas/a.html", "acquisition": "installer",
                           "install": {"commands": [{"argv": ["python3", "-V"]}]}})

    def test_malformed_packs_are_rejected(self):
        with self.assertRaises(PackError):
            validate_pack(manifest(id="Not Valid"))
        with self.assertRaises(PackError):
            validate_pack(manifest(artifacts=[{"id": "model", "label": "Model", "kind": "model"}]))
        with self.assertRaises(PackError):
            validate_pack(manifest(acquisition="download", artifacts=[
                {"id": "model", "label": "Model", "kind": "model", "path": "models/m.bin"},
            ]))
        with self.assertRaises(PackError):
            validate_pack(manifest(acquisition="installer"))
        with self.assertRaises(PackError):
            validate_pack(manifest(artifacts=[
                {"id": "model", "label": "Model", "kind": "model", "glob": "models/*.bin",
                 "sha256": "0" * 64, "url": "https://example.com/m.bin"},
            ]))
        bad = manifest()
        bad["launch"]["processes"][0]["health"] = 123
        with self.assertRaises(PackError):
            validate_pack(bad)
        bad = manifest()
        bad["launch"]["processes"][0]["startup_timeout_s"] = "ten"
        with self.assertRaises(PackError):
            validate_pack(bad)
        bad = manifest()
        bad["launch"]["processes"][0]["verify"] = [{"url": 1, "contains": "x"}]
        with self.assertRaises(PackError):
            validate_pack(bad)


if __name__ == "__main__":
    unittest.main()
