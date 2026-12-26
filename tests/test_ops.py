import ast
import json
import os
import re
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # Python 3.10 CI runner
    tomllib = None

REPO = Path(__file__).resolve().parent.parent


def load_toml(text):
    """Read the small pyproject.toml without needing tomllib on Python 3.10."""
    if tomllib is not None:
        return tomllib.loads(text)
    out = {}
    current = out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = out
            for part in line[1:-1].strip().split("."):
                current = current.setdefault(part, {})
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if value.startswith(("[", "{")):
            # TOML inline tables use bare keys (e.g. { file = "LICENSE" });
            # ast.literal_eval needs them quoted. Only keys immediately after
            # { or , are converted so string values are untouched.
            value = re.sub(r'(?<=[{,])\s*([A-Za-z_][A-Za-z0-9_-]*)\s*=', r' "\1":', value)
            parsed = ast.literal_eval(value)
        elif value.startswith('"'):
            parsed = value.strip('"')
        elif value in ("true", "false"):
            parsed = value == "true"
        else:
            try:
                parsed = int(value)
            except ValueError:
                parsed = value
        current[key] = parsed
    return out


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ScaffoldTests(unittest.TestCase):
    def test_pyproject_metadata_without_tomllib(self):
        from unittest import mock
        with mock.patch("tests.test_ops.tomllib", None):
            data = load_toml((REPO / "pyproject.toml").read_text())
        self.assertEqual(data["project"]["license"], {"file": "LICENSE"})
        self.assertEqual(data["project"]["authors"], [{"name": "Regeneratus Labs"}])
        self.assertIn("License :: OSI Approved :: Apache Software License", data["project"]["classifiers"])
        self.assertEqual(data["project"]["scripts"], {"pinax": "pinax.server:main"})
        self.assertEqual(data["project"]["urls"]["Repository"], "https://github.com/RegeneratusLabs/pinax")
        self.assertEqual(data["build-system"]["build-backend"], "setuptools.build_meta")

    def test_pyproject_metadata(self):
        data = load_toml((REPO / "pyproject.toml").read_text())
        project = data["project"]
        self.assertEqual(project["name"], "pinax")
        self.assertEqual(project["requires-python"], ">=3.10")
        self.assertEqual(project.get("dependencies", []), [])
        self.assertEqual(project["scripts"], {"pinax": "pinax.server:main"})
        import pinax
        self.assertEqual(project["version"], pinax.__version__)
        self.assertEqual(data["build-system"]["build-backend"], "setuptools.build_meta")

    def test_ignore_rules_keep_private_state_out(self):
        try:
            subprocess.run(["git", "-C", str(REPO), "rev-parse", "--git-dir"],
                           check=True, capture_output=True)
        except Exception:
            self.skipTest("not a git checkout")
        ignored = ["eval/results/benchmark.json", "eval/private/farm-case.json",
                   "deploy/real.env", "node_modules/pkg/index.js", "pinax-data-x.tar.gz",
                   "data/cases/case-1/case.json"]
        kept = ["eval/baselines/smoke.json", "deploy/pinax.env.local.example",
                "deploy/pinax.env.testing-api.example", "docs/testing.md"]
        for path in ignored:
            with self.subTest(ignored=path):
                result = subprocess.run(["git", "-C", str(REPO), "check-ignore", "-q", "--no-index", path])
                self.assertEqual(result.returncode, 0, f"{path} should be ignored")
        for path in kept:
            with self.subTest(kept=path):
                result = subprocess.run(["git", "-C", str(REPO), "check-ignore", "-q", "--no-index", path])
                self.assertEqual(result.returncode, 1, f"{path} must stay trackable")

    def test_ci_runs_check_on_python_310_and_312_without_secrets(self):
        text = (REPO / ".github" / "workflows" / "ci.yml").read_text()
        self.assertIn("3.10", text)
        self.assertIn("3.12", text)
        self.assertIn("scripts/check", text)
        self.assertIn("setup-node", text)
        self.assertNotIn("secrets.", text)
        self.assertNotIn("PINAX_MODELBEST_API_KEY=", text)
        self.assertNotIn("vllm", text.lower())

    def test_check_script_has_all_gates(self):
        check = REPO / "scripts" / "check"
        self.assertTrue(os.access(check, os.X_OK))
        text = check.read_text()
        for needle in ("unittest discover", "compileall", "node --check web/app.js", "git diff --check"):
            self.assertIn(needle, text)
        subprocess.run(["bash", "-n", str(check)], check=True)

    def test_deploy_examples_are_placeholders_and_service_is_loopback(self):
        local = (REPO / "deploy" / "pinax.env.local.example").read_text()
        testing = (REPO / "deploy" / "pinax.env.testing-api.example").read_text()
        self.assertIn("PINAX_VLLM=", local)
        self.assertNotIn("PINAX_REMOTE_ROLES=", local)
        self.assertNotIn("PINAX_MODELBEST_API_KEY=", local)
        self.assertIn("PINAX_REMOTE_ROLES=curator,evaluator", testing)
        self.assertIn("PINAX_MODELBEST_API_KEY=replace-with-your-modelbest-api-key", testing)
        for text in (local, testing):
            self.assertNotIn("sk-", text)
            self.assertRegex(text, r"PINAX_HOME=/opt/pinax")
        service = (REPO / "deploy" / "pinax.service").read_text()
        self.assertIn("EnvironmentFile=/etc/pinax/pinax.env", service)
        self.assertIn("WorkingDirectory=/opt/pinax", service)
        self.assertIn("--root /opt/pinax", service)
        self.assertIn("--host 127.0.0.1", service)
        self.assertIn("User=pinax", service)
        self.assertIn("ReadWritePaths=/opt/pinax/data", service)
        self.assertNotIn("0.0.0.0", service)

    def test_backup_round_trip_excludes_models_by_default(self):
        script = REPO / "scripts" / "backup-data.sh"
        self.assertTrue(os.access(script, os.X_OK))
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            home = tmp / "pinax"
            (home / "data" / "cases" / "case-a").mkdir(parents=True)
            (home / "data" / "cases" / "case-a" / "case.json").write_text('{"id": "case-a"}\n')
            (home / "data" / "reports" / "agent").mkdir(parents=True)
            (home / "data" / "reports" / "agent" / "r-1.json").write_text('{"id": "r-1"}\n')
            (home / "data" / "evaluations").mkdir(parents=True)
            (home / "data" / "evaluations" / "eval-1.json").write_text('{"id": "eval-1"}\n')
            (home / "data" / "models" / "big").mkdir(parents=True)
            (home / "data" / "models" / "big" / "weights.bin").write_bytes(b"x" * 1024)
            env = dict(os.environ, PINAX_HOME=str(home))
            archive = tmp / "backup.tar.gz"
            result = subprocess.run([str(script), "-o", str(archive)], env=env,
                                    capture_output=True, text=True, check=True)
            self.assertIn("model weights excluded", result.stdout)
            names = tarfile.open(archive).getnames()
            self.assertTrue(any(n.endswith("data/cases/case-a/case.json") for n in names))
            self.assertTrue(any(n.endswith("data/evaluations/eval-1.json") for n in names))
            self.assertFalse(any("data/models" in n for n in names))
            restore = tmp / "restore"
            restore.mkdir()
            tarfile.open(archive).extractall(restore)
            self.assertTrue((restore / "data" / "cases" / "case-a" / "case.json").is_file())
            # --with-models includes model weights when explicitly asked
            archive2 = tmp / "backup-models.tar.gz"
            subprocess.run([str(script), "-o", str(archive2), "--with-models"], env=env,
                           capture_output=True, text=True, check=True)
            self.assertTrue(any("data/models/big/weights.bin" in n for n in tarfile.open(archive2).getnames()))
            # refuse to write the archive inside data/
            bad = subprocess.run([str(script), "-o", str(home / "data" / "oops.tar.gz")], env=env,
                                 capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("refusing", bad.stderr)

    def test_docs_and_browser_scaffold_exist(self):
        testing = (REPO / "docs" / "testing.md").read_text()
        for needle in ("scripts/check", "benchmark", "fake", "Playwright", "not run"):
            self.assertIn(needle.lower(), testing.lower())
        deployment = (REPO / "docs" / "deployment.md").read_text()
        for needle in ("PINAX_REMOTE_ROLES", "PINAX_MODELBEST_API_KEY", "98e79ba972b586ac6146d3505771ce1467e199ba",
                       "Apache-2.0", "Tailscale", "backup-data.sh", "systemctl", "/api/health"):
            self.assertIn(needle, deployment)
        self.assertNotIn("replace-with-your-modelbest-api-key", deployment.replace(
            "replace-with-your-modelbest-api-key", "replace-with-your-modelbest-api-key"))
        # no actual-looking secret anywhere in docs/deploy/CI
        for path in [REPO / "docs" / "testing.md", REPO / "docs" / "deployment.md",
                     REPO / "deploy" / "pinax.env.local.example",
                     REPO / "deploy" / "pinax.env.testing-api.example",
                     REPO / ".github" / "workflows" / "ci.yml"]:
            self.assertNotRegex(path.read_text(), r"sk-[A-Za-z0-9]{16,}")


class CliTests(unittest.TestCase):
    def test_help_documents_root(self):
        result = subprocess.run([sys.executable, "-m", "pinax.server", "--help"],
                                cwd=REPO, capture_output=True, text=True, check=True)
        self.assertIn("--root", result.stdout)
        self.assertIn("PINAX_HOME", result.stdout)

    def test_root_serves_health_from_a_separate_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            port = free_port()
            proc = subprocess.Popen(
                [sys.executable, "-m", "pinax.server", "--root", str(root),
                 "--host", "127.0.0.1", "--port", str(port)],
                cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.time() + 8
                body = None
                while time.time() < deadline:
                    if proc.poll() is not None:
                        break
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.5) as r:
                            body = json.loads(r.read().decode())
                            break
                    except Exception:
                        time.sleep(0.05)
                self.assertIsNotNone(body, proc.communicate(timeout=2) if proc.poll() is not None else "no health")
                self.assertTrue(body["ok"])
                self.assertEqual(body["packs"], 0)
                self.assertEqual(body["evaluations"], 0)
                # the hub serves its static shell from the root's web/ directory
                self.assertFalse((root / "web").exists())
                self.assertFalse((root / "data" / "briefings").exists())
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
