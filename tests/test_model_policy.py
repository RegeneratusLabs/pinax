import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from pinax.models import (
    ModelError, expand_model_argv, load_models, model_availability, model_available,
    parse_remote_roles, resolve_model, select_model, select_model_detail, validate_model,
)
from pinax.server import App
from pinax.pipeline import BundleError


def provider(mid="remote-api", priority=300, roles=None, key_env="TEST_REMOTE_KEY"):
    return {
        "schema": 1, "id": mid, "name": "API Model", "family": "minicpm5",
        "roles": roles or ["curator", "evaluator"], "priority": priority,
        "provider": {
            "type": "openai-compatible", "base_url": "https://api.example.com/v1",
            "served_as": "RemoteModel", "api_key_env": key_env,
            "sampling": {"temperature": 0.2, "chat_template_kwargs": {"enable_thinking": False}},
        },
    }


def managed(mid="local-high", priority=200, roles=None, installed=True, artifacts=None):
    model = {
        "schema": 1, "id": mid, "name": "Local Model", "family": "minicpm5",
        "roles": roles or ["curator", "evaluator"], "priority": priority,
        "artifacts": artifacts if artifacts is not None else [],
        "launch": {
            "api": "http://127.0.0.1:9999/v1",
            "processes": [{"name": "server", "argv": [sys.executable, "-c", "import time; time.sleep(30)"]}],
        },
    }
    return model


def uninstalled(mid="local-missing", priority=150, roles=None):
    model = managed(mid=mid, priority=priority, roles=roles)
    model["artifacts"] = [{
        "id": "w", "label": "Weights", "kind": "model", "path": "w.gguf",
        "bytes": 4, "sha256": hashlib.sha256(b"data").hexdigest(),
        "url": "https://example.com/w.gguf",
    }]
    return model


def write_models(root: Path, models: list[dict]) -> None:
    for model in models:
        d = root / "models" / model["id"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "model.json").write_text(json.dumps(model))


class PolicyParsingTests(unittest.TestCase):
    def test_remote_roles_parser_is_strict_about_names_and_defaults_empty(self):
        self.assertEqual(parse_remote_roles({}), [])
        self.assertEqual(parse_remote_roles({"PINAX_REMOTE_ROLES": " curator, evaluator ,curator"}),
                         ["curator", "evaluator"])
        self.assertEqual(parse_remote_roles({"PINAX_REMOTE_ROLES": "curator,bad role!,9bad,ok-role"}),
                         ["curator", "ok-role"])
        self.assertEqual(parse_remote_roles({"PINAX_REMOTE_ROLES": 3}), [])

    def test_shipped_manifests_and_priorities(self):
        models = {m["id"]: m for m in load_models(Path(__file__).resolve().parent.parent / "models")}
        for mid in ("minicpm-v-4-7-35b-a3b", "minicpm-v-4-7-1b", "minicpm5-15b-a2-5b", "minicpm5-2b"):
            self.assertIn(mid, models)
        self.assertEqual(models["minicpm5-15b-a2-5b"]["priority"], 300)
        self.assertEqual(models["minicpm-v-4-7-35b-a3b"]["priority"], 200)
        self.assertEqual(models["minicpm-v-4-7-1b"]["priority"], 50)
        self.assertEqual(models["minicpm5-2b"]["priority"], 10)
        high = models["minicpm-v-4-7-35b-a3b"]
        self.assertEqual(high["roles"], ["curator", "evaluator"])
        self.assertTrue(high["prestaged"])
        self.assertEqual(len(high["artifacts"]), 24)
        self.assertEqual(sum(a["bytes"] for a in high["artifacts"]), 70446032576)
        self.assertTrue(high["artifacts"][0]["sha256"].__len__() == 64)
        for artifact in high["artifacts"] + models["minicpm-v-4-7-1b"]["artifacts"]:
            self.assertNotIn("url", artifact)
            self.assertRegex(artifact["sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(artifact["bytes"], 0)
        self.assertEqual(models["minicpm-v-4-7-1b"]["roles"], ["curator", "evaluator"])
        self.assertTrue(models["minicpm-v-4-7-1b"]["prestaged"])
        self.assertEqual(sum(a["bytes"] for a in models["minicpm-v-4-7-1b"]["artifacts"]), 3129058503)
        # local 2B declares only the curator role and keeps its priority
        self.assertEqual(models["minicpm5-2b"]["roles"], ["curator"])

    def test_vllm_argv_expansion_uses_env_or_default(self):
        root = Path(__file__).resolve().parent.parent
        models = {m["id"]: m for m in load_models(root / "models")}
        argv = models["minicpm-v-4-7-35b-a3b"]["launch"]["processes"][0]["argv"]
        saved = os.environ.get("PINAX_VLLM")
        try:
            os.environ["PINAX_VLLM"] = "/opt/pinax/.venv/bin/vllm"
            expanded = expand_model_argv(argv, Path("/srv/models/high"))
            self.assertEqual(expanded[0], "/opt/pinax/.venv/bin/vllm")
            self.assertIn("serve", expanded)
            self.assertIn("/srv/models/high", expanded)
            self.assertIn("--trust-remote-code", expanded)
            os.environ.pop("PINAX_VLLM", None)
            self.assertEqual(expand_model_argv(argv, Path("/m"))[0], "vllm")
            self.assertEqual(expand_model_argv(["{llama_server}", "{model_dir}"], Path("/m")),
                             ["llama-server", "/m"])
        finally:
            if saved is None:
                os.environ.pop("PINAX_VLLM", None)
            else:
                os.environ["PINAX_VLLM"] = saved

    def test_prestaged_validation_rules(self):
        base = managed()
        artifacts = [{
            "id": "w", "label": "Weights", "kind": "model", "path": "w.bin",
            "bytes": 4, "sha256": hashlib.sha256(b"data").hexdigest(),
        }]
        model = dict(base, prestaged=True, artifacts=artifacts)
        validate_model(model)
        # a prestaged artifact may still carry a url; it is optional and never downloaded
        with_url = json.loads(json.dumps(model))
        with_url["artifacts"][0]["url"] = "https://example.com/w.bin"
        validate_model(with_url)
        provider_model = provider()
        for mutate in (
            lambda m: m.update(prestaged=True),
            lambda m: m.update(prestaged=False),
        ):
            bad = json.loads(json.dumps(provider_model))
            mutate(bad)
            with self.assertRaises(ModelError):
                validate_model(bad)
        for mutate in (
            lambda m: m.update(artifacts=[]),
            lambda m: m["artifacts"][0].pop("bytes"),
            lambda m: m["artifacts"][0].pop("sha256"),
            lambda m: m["artifacts"][0].pop("path"),
            lambda m: m.update(prestaged="yes"),
        ):
            bad = json.loads(json.dumps(model))
            mutate(bad)
            with self.assertRaises(ModelError):
                validate_model(bad)


class AvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_models(self.root, [
            managed("local-high", 200),
            managed("local-curator-only", 10, ["curator"]),
            uninstalled("local-missing", 150),
            provider("remote-api", 300),
        ])
        self.models = {m["id"]: m for m in load_models(self.root / "models")}

    def tearDown(self):
        self.tmp.cleanup()

    def test_availability_reason_kinds(self):
        remote = self.models["remote-api"]
        local = self.models["local-high"]
        self.assertEqual(model_availability(remote, self.root, None, {})["reason"], "policy")
        self.assertEqual(model_availability(remote, self.root, "curator", {})["reason"], "policy")
        key_only = {"TEST_REMOTE_KEY": "x"}
        self.assertEqual(model_availability(remote, self.root, "curator", key_only)["reason"], "policy")
        allowed = {"PINAX_REMOTE_ROLES": "curator"}
        self.assertEqual(model_availability(remote, self.root, "evaluator", allowed)["reason"], "policy")
        self.assertEqual(model_availability(remote, self.root, "curator", allowed)["reason"], "missing_key")
        both = {"PINAX_REMOTE_ROLES": "curator,evaluator", "TEST_REMOTE_KEY": "x"}
        self.assertTrue(model_availability(remote, self.root, "evaluator", both)["available"])
        # a provider model that does not declare the role is rejected even when the role is allowed
        remote_eval_only = provider("remote-eval-only", roles=["evaluator"])
        self.assertEqual(model_availability(remote_eval_only, self.root, "curator", both)["reason"], "role")
        # managed: role declaration and install state
        self.assertEqual(model_availability(local, self.root, "curator", {})["reason"], "ok")
        self.assertEqual(model_availability(local, self.root, "evaluator", {})["reason"], "ok")
        self.assertEqual(model_availability(self.models["local-curator-only"], self.root, "evaluator", {})["reason"], "role")
        self.assertEqual(model_availability(self.models["local-missing"], self.root, "curator", {})["reason"],
                         "not_installed")
        # legacy two-argument call: managed is installed; remote without role is blocked
        self.assertTrue(model_available(local, self.root)[0])
        self.assertFalse(model_available(remote, self.root)[0])

    def test_profile_matrix(self):
        models = self.models
        key = {"TEST_REMOTE_KEY": "x"}
        allowed_curator = {"TEST_REMOTE_KEY": "x", "PINAX_REMOTE_ROLES": "curator"}
        allowed_both = {"TEST_REMOTE_KEY": "x", "PINAX_REMOTE_ROLES": "curator,evaluator"}
        # Local default: a key alone changes nothing.
        detail = select_model_detail(models, self.root, "curator", env=key)
        self.assertEqual(detail["model_id"], "local-high")
        self.assertEqual(detail["override"], None)
        self.assertEqual([s["reason"] for s in detail["skipped"]], ["policy"])
        detail = select_model_detail(models, self.root, "evaluator", env=key)
        self.assertEqual(detail["model_id"], "local-high")
        # API testing profile: remote curator + evaluator first pick.
        self.assertEqual(select_model_detail(models, self.root, "curator", env=allowed_both)["model_id"], "remote-api")
        self.assertEqual(select_model_detail(models, self.root, "evaluator", env=allowed_both)["model_id"], "remote-api")
        # Allowed role + missing key: local fallback, never remote.
        detail = select_model_detail(models, self.root, "curator", env={"PINAX_REMOTE_ROLES": "curator"})
        self.assertEqual(detail["model_id"], "local-high")
        self.assertEqual(detail["skipped"][0]["model_id"], "remote-api")
        self.assertEqual(detail["skipped"][0]["reason"], "missing_key")
        # Evaluator-only API profile: local curator, remote evaluator.
        evaluator_only = {"PINAX_REMOTE_ROLES": "evaluator", "TEST_REMOTE_KEY": "x"}
        self.assertEqual(select_model_detail(models, self.root, "curator", env=evaluator_only)["model_id"], "local-high")
        self.assertEqual(select_model_detail(models, self.root, "evaluator", env=evaluator_only)["model_id"], "remote-api")
        # If the local high model is absent, curator falls to the local 5-2B; evaluator has no local option.
        models_no_high = {k: v for k, v in models.items() if k != "local-high"}
        self.assertEqual(select_model_detail(models_no_high, self.root, "curator", env=key)["model_id"],
                         "local-curator-only")
        self.assertIsNone(select_model_detail(models_no_high, self.root, "evaluator", env=key)["model_id"])
        self.assertEqual(select_model_detail(models_no_high, self.root, "curator",
                                             env={"PINAX_REMOTE_ROLES": "curator"})["model_id"],
                         "local-curator-only")

    def test_overrides_fail_closed_without_fallback(self):
        models = self.models
        key = {"TEST_REMOTE_KEY": "x"}
        allowed = {"TEST_REMOTE_KEY": "x", "PINAX_REMOTE_ROLES": "curator,evaluator"}
        # valid forced local
        detail = select_model_detail(models, self.root, "curator", override="local-curator-only", env=allowed)
        self.assertEqual(detail["model_id"], "local-curator-only")
        self.assertTrue(detail["override"]["applied"])
        # forced local that does not declare the role: no model, no fallback
        detail = select_model_detail(models, self.root, "evaluator", override="local-curator-only", env=allowed)
        self.assertIsNone(detail["model_id"])
        self.assertEqual(detail["override"]["reason_kind"], "role")
        self.assertTrue(detail["override"]["rejected"])
        # forced local not installed: no model, no fallback
        detail = select_model_detail(models, self.root, "curator", override="local-missing", env=allowed)
        self.assertIsNone(detail["model_id"])
        self.assertEqual(detail["override"]["reason_kind"], "not_installed")
        # forced remote without policy permission: rejected even when key is set
        detail = select_model_detail(models, self.root, "curator", override="remote-api", env=key)
        self.assertIsNone(detail["model_id"])
        self.assertEqual(detail["override"]["reason_kind"], "policy")
        self.assertIn("PINAX_REMOTE_ROLES", detail["selection"])
        # forced remote without key: rejected
        detail = select_model_detail(models, self.root, "evaluator", override="remote-api",
                                     env={"PINAX_REMOTE_ROLES": "curator,evaluator"})
        self.assertIsNone(detail["model_id"])
        self.assertEqual(detail["override"]["reason_kind"], "missing_key")
        # forced remote with permission + key: selected
        detail = select_model_detail(models, self.root, "evaluator", override="remote-api", env=allowed)
        self.assertEqual(detail["model_id"], "remote-api")
        self.assertTrue(detail["override"]["applied"])
        # unknown override: no model
        detail = select_model_detail(models, self.root, "curator", override="nope", env=allowed)
        self.assertIsNone(detail["model_id"])
        self.assertEqual(detail["override"]["reason_kind"], "not_found")
        # legacy wrapper returns the same outcome
        chosen, reason = select_model(models, self.root, "evaluator", override="local-curator-only", env=allowed)
        self.assertIsNone(chosen)
        self.assertIn("rejected", reason)


class ServerGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.payload = b"data"
        sha = hashlib.sha256(self.payload).hexdigest()
        model = managed("prestaged-local", 200, ["curator", "evaluator"],
                        artifacts=[{"id": "w", "label": "Weights", "kind": "model", "path": "w.bin",
                                    "bytes": len(self.payload), "sha256": sha}])
        model["prestaged"] = True
        remote = provider("remote-api", 300)
        write_models(self.root, [model, remote])
        self.saved = {k: os.environ.get(k) for k in
                      ("PINAX_REMOTE_ROLES", "TEST_REMOTE_KEY", "PINAX_CURATOR_MODEL", "PINAX_EVALUATOR_MODEL")}
        for key in self.saved:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_prestaged_install_returns_instructions_and_start_verifies_hash(self):
        app = App(self.root)
        try:
            result = app.install_model("prestaged-local")
            self.assertIsNone(result["job_id"])
            self.assertTrue(result["prestaged"])
            self.assertIn("prestaged", result["message"].lower())
            self.assertIsNone(app.jobs.latest_for("model:prestaged-local"))
            self.assertFalse((self.root / "data" / "models" / "prestaged-local" / "w.bin").exists())
            model_dir = self.root / "data" / "models" / "prestaged-local"
            model_dir.mkdir(parents=True, exist_ok=True)
            (model_dir / "w.bin").write_bytes(self.payload)
            self.assertTrue(resolve_model(app.models["prestaged-local"], self.root)["installed"])
            # role gate for managed start: a role the model does not declare is refused
            with self.assertRaises(BundleError):
                app.start_bundle({"model": "prestaged-local", "role": "nobody"})
            # Corrupt same-size file must be refused before starting any process.
            (model_dir / "w.bin").write_bytes(b"bad!")
            with self.assertRaises(BundleError) as ctx:
                app.start_bundle({"model": "prestaged-local", "role": "curator"})
            self.assertIn("failed verification", str(ctx.exception))
            self.assertFalse(app.slot.snapshot()["busy"])
        finally:
            app.shutdown()

    def test_direct_start_cannot_start_remote_provider_without_role_or_permission(self):
        app = App(self.root)
        try:
            self.assertIsNone(app.curator_model_id)
            with self.assertRaises(BundleError) as ctx:
                app.start_bundle({"model": "remote-api"})
            self.assertIn("not available", str(ctx.exception))
            os.environ["TEST_REMOTE_KEY"] = "test-key"
            # key present but role not allowed -> still refused
            with self.assertRaises(BundleError):
                app.start_bundle({"model": "remote-api", "role": "curator"})
            os.environ["PINAX_REMOTE_ROLES"] = "curator"
            spec = app.start_bundle({"model": "remote-api", "role": "curator"})
            self.assertEqual(spec["provider"], "openai-compatible")
            self.assertEqual(spec["processes"], [])
            with self.assertRaises(BundleError):
                app.start_bundle({"model": "remote-api", "role": "evaluator"})
        finally:
            app.shutdown()

    def test_harness_view_reports_both_roles_policy_and_rejected_override(self):
        os.environ["PINAX_CURATOR_MODEL"] = "remote-api"
        os.environ["TEST_REMOTE_KEY"] = "test-key"
        app = App(self.root)
        try:
            harness = app.harness_view()
            self.assertIsNone(harness["model_id"])
            self.assertIsNone(harness["curator"]["model_id"])
            self.assertEqual(harness["curator"]["override"]["reason_kind"], "policy")
            self.assertTrue(harness["curator"]["override"]["rejected"])
            self.assertEqual(harness["remote_roles"], [])
            self.assertIn("curator", harness)
            self.assertIn("evaluator", harness)
            self.assertIn("selection", harness["evaluator"])
            self.assertIn("skipped", harness["evaluator"])
            # model views expose role-specific eligibility instead of one flag
            views = {v["id"]: v for v in app.model_views()}
            self.assertEqual(views["remote-api"]["available_by_role"]["curator"]["reason"], "policy")
            self.assertFalse(views["remote-api"]["available"])
            self.assertTrue(views["prestaged-local"]["available_by_role"]["evaluator"]["available"] is False)
            self.assertNotIn("test-key", json.dumps(harness))
        finally:
            app.shutdown()


if __name__ == "__main__":
    unittest.main()
