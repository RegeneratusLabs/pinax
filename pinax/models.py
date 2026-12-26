"""Managed local model runtimes and opt-in remote model providers.

A model manifest describes one model Pinax can use:

* a **managed** model (``launch`` + ``artifacts``) that Pinax starts for a
  stage and stops afterwards, so a constrained device never loads two; or
* a **remote** model (``provider.type = "openai-compatible"``) reached through
  an API, explicitly configured by the operator.

Models carry ``roles`` and a ``priority``. The harness picks the highest
priority available model for a role (the first pick); local manifests remain
the fallback on constrained hardware.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from .artifacts import artifact_state, safe_join
from .util import check_json_limits, finite_number

MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
ROLE_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
SCHEMA = 1
REMOTE_ROLES_ENV = "PINAX_REMOTE_ROLES"
ALLOWED = {
    "schema", "id", "name", "family", "served_as", "version", "quantization",
    "license", "memory_mb", "artifacts", "launch", "provider", "roles", "priority",
    "prestaged",
}
PROVIDER_ALLOWED = {"type", "base_url", "served_as", "api_key_env", "sampling"}


class ModelError(ValueError):
    """A model manifest is malformed or a model cannot be resolved."""


def _need(condition: bool, where: str, message: str) -> None:
    if not condition:
        raise ModelError(f"{where}: {message}")


def _validate_artifacts(artifacts, where: str, *, prestaged: bool = False) -> None:
    _need(isinstance(artifacts, list), where, "artifacts must be a list")
    if prestaged:
        _need(bool(artifacts), where, "prestaged models need a non-empty artifacts list")
    seen: set[str] = set()
    for i, art in enumerate(artifacts):
        w = f"{where}: artifacts[{i}]"
        _need(isinstance(art, dict), w, "must be an object")
        for key in ("id", "label", "kind", "path"):
            _need(isinstance(art.get(key), str) and bool(art[key]), w, f"missing {key}")
        _need(art["id"] not in seen, w, f"duplicate id {art['id']!r}")
        _need(not Path(art["path"]).is_absolute() and ".." not in Path(art["path"]).parts,
              w, "path must stay inside the model directory")
        seen.add(art["id"])
        if art.get("bytes") is not None:
            _need(isinstance(art["bytes"], int) and not isinstance(art["bytes"], bool) and art["bytes"] > 0,
                  w, "bytes must be a positive integer")
        if art.get("sha256") is not None:
            _need(re.fullmatch(r"[0-9a-f]{64}", str(art["sha256"])) is not None,
                  w, "sha256 must be 64 lower-case hex characters")
        if prestaged:
            _need(isinstance(art.get("bytes"), int) and not isinstance(art["bytes"], bool)
                  and art["bytes"] > 0, w, "prestaged artifacts need a positive integer bytes")
            _need(re.fullmatch(r"[0-9a-f]{64}", str(art.get("sha256") or "")) is not None,
                  w, "prestaged artifacts need a 64-character lower-case sha256")
            # ``url`` is optional and ignored for prestaged artifacts; Pinax
            # never uses it to download weights.
        else:
            _need(bool(art.get("url")), w, "managed-model artifacts need a url")


def _validate_launch(launch, where: str) -> None:
    _need(isinstance(launch, dict), where, "launch is required for a managed model")
    api = launch.get("api")
    _need(isinstance(api, str) and api.startswith(("http://", "https://")), where, "launch.api must be an http(s) URL")
    processes = launch.get("processes")
    _need(isinstance(processes, list) and bool(processes), where, "launch.processes must be a non-empty list")
    for spec in processes:
        _need(isinstance(spec, dict) and isinstance(spec.get("name"), str) and bool(spec["name"])
              and isinstance(spec.get("argv"), list) and bool(spec["argv"])
              and all(isinstance(a, str) and a for a in spec["argv"]),
              where, "launch.processes entries need a name and an argv list of strings")
        if spec.get("health") is not None:
            _need(isinstance(spec["health"], str) and bool(spec["health"]),
                  where, "process.health must be a non-empty string")
        if spec.get("startup_timeout_s") is not None:
            _need(isinstance(spec["startup_timeout_s"], (int, float))
                  and not isinstance(spec["startup_timeout_s"], bool)
                  and spec["startup_timeout_s"] > 0,
                  where, "process.startup_timeout_s must be a positive number")
        if spec.get("env") is not None:
            _need(isinstance(spec["env"], dict)
                  and all(isinstance(k, str) and isinstance(v, str) for k, v in spec["env"].items()),
                  where, "process.env must map strings to strings")
        for check in spec.get("verify") or []:
            _need(isinstance(check, dict) and isinstance(check.get("url"), str) and bool(check["url"])
                  and isinstance(check.get("contains"), str) and bool(check["contains"]),
                  where, "process.verify entries need a url and a contains string")


def _validate_provider(provider, where: str) -> None:
    _need(isinstance(provider, dict), where, "provider must be an object")
    extra = set(provider) - PROVIDER_ALLOWED
    _need(not extra, where, "provider has unknown field(s): " + ", ".join(sorted(extra)))
    _need(provider.get("type") == "openai-compatible", where, "provider.type must be 'openai-compatible'")
    base_url = provider.get("base_url")
    _need(isinstance(base_url, str) and base_url.startswith(("http://", "https://"))
          and bool(urlparse(base_url).netloc),
          where, "provider.base_url must be an http(s) URL")
    parsed = urlparse(base_url)
    _need(parsed.username is None and parsed.password is None, where,
          "provider.base_url must not embed credentials; use api_key_env")
    _need(not parsed.query and not parsed.fragment, where,
          "provider.base_url must not have a query or fragment")
    _need(parsed.scheme == "https" or parsed.hostname in ("127.0.0.1", "localhost", "::1"),
          where, "provider.base_url must use https unless it is loopback")
    for key in ("served_as", "api_key_env"):
        if provider.get(key) is not None:
            _need(isinstance(provider[key], str) and bool(provider[key]),
                  where, f"provider.{key} must be a non-empty string")
    if provider.get("api_key_env") is not None:
        _need(bool(ENV_RE.match(provider["api_key_env"])), where,
              "provider.api_key_env must be an upper-case environment variable name")
    sampling = provider.get("sampling")
    if sampling is not None:
        _need(isinstance(sampling, dict), where, "provider.sampling must be an object")
        try:
            check_json_limits(sampling, 4096, 5, "provider.sampling")
        except ValueError as exc:
            raise ModelError(f"{where}: {exc}") from exc


def validate_model(model: dict, where: str = "model") -> None:
    _need(isinstance(model, dict), where, "must be a JSON object")
    extra = set(model) - ALLOWED
    _need(not extra, where, "unknown field(s): " + ", ".join(sorted(extra)))
    _need(model.get("schema") == SCHEMA, where, f"schema must be {SCHEMA}")
    for key in ("id", "name", "family"):
        _need(isinstance(model.get(key), str) and bool(model[key]), where, f"missing {key}")
    _need(bool(MODEL_ID_RE.match(model["id"])), where, "id must be lower-case letters, digits and hyphens")

    roles = model.get("roles")
    if roles is not None:
        _need(isinstance(roles, list) and bool(roles) and len(roles) <= 8
              and all(isinstance(r, str) and ROLE_RE.match(r) for r in roles)
              and len(set(roles)) == len(roles),
              where, "roles must be a non-empty list of unique role names")
    if model.get("priority") is not None:
        _need(finite_number(model["priority"]), where, "priority must be a finite number")
    memory = model.get("memory_mb")
    if memory is not None:
        _need(isinstance(memory, (int, float)) and not isinstance(memory, bool)
              and finite_number(memory) and memory > 0,
              where, "memory_mb must be a positive number")

    prestaged = model.get("prestaged", False)
    _need(isinstance(prestaged, bool), where, "prestaged must be true or false")
    provider = model.get("provider")
    if provider is not None:
        _need("launch" not in model, where, "a provider model cannot also declare launch")
        _need(not model.get("artifacts"), where, "a provider model cannot declare local artifacts")
        _need("prestaged" not in model, where, "provider manifests cannot declare prestaged")
        _validate_provider(provider, where)
        return

    _need(isinstance(model.get("artifacts"), list), where, "artifacts must be a list for a managed model")
    _validate_artifacts(model["artifacts"], where, prestaged=prestaged)
    _validate_launch(model.get("launch"), where)


def load_models(models_dir: Path) -> list[dict]:
    models: list[dict] = []
    seen: set[str] = set()
    for path in sorted(Path(models_dir).glob("*/model.json")):
        try:
            model = json.loads(path.read_text())
        except Exception as exc:  # noqa: BLE001 - report the file, not a stack trace
            raise ModelError(f"{path}: {exc}") from exc
        validate_model(model, str(path))
        if model["id"] in seen:
            raise ModelError(f"{path}: duplicate model id {model['id']!r}")
        seen.add(model["id"])
        models.append(model)
    return models


def model_dir(root: Path, model: dict) -> Path:
    return (Path(root) / "data" / "models" / model["id"]).resolve()


def _llama_server() -> str:
    return os.environ.get("PINAX_LLAMA_SERVER") or "llama-server"


def _vllm() -> str:
    return os.environ.get("PINAX_VLLM") or "vllm"


def _expand(value: str, directory: Path) -> str:
    return (value.replace("{model_dir}", str(directory))
            .replace("{llama_server}", _llama_server())
            .replace("{vllm}", _vllm()))


def expand_model_argv(argv: list[str], directory: Path) -> list[str]:
    return [_expand(a, directory) for a in argv]


def expand_model_env(env: dict | None, directory: Path) -> dict[str, str]:
    return {key: _expand(value, directory) for key, value in (env or {}).items()}


def model_roles(model: dict) -> list[str]:
    return list(model.get("roles") or ["curator"])


def model_priority(model: dict) -> float:
    return float(model.get("priority", 0))


def resolve_model(model: dict, root: Path) -> dict:
    directory = model_dir(root, model)
    provider = model.get("provider")
    base = {
        "id": model["id"],
        "name": model["name"],
        "family": model["family"],
        "dir": directory,
        "memory_mb": model.get("memory_mb"),
        "license": model.get("license"),
        "quantization": model.get("quantization"),
        "version": model.get("version"),
        "roles": model_roles(model),
        "priority": model_priority(model),
        "served_as": model.get("served_as") or model["name"],
        "prestaged": bool(model.get("prestaged")),
    }
    if provider is not None:
        return {
            **base,
            "installed": True,
            "artifacts": [],
            "missing": [],
            "processes": [],
            "api": provider["base_url"],
            "sampling": provider.get("sampling") or {},
            "provider": "openai-compatible",
            "api_key_env": provider.get("api_key_env"),
            "served_as": provider.get("served_as") or model.get("served_as") or model["name"],
        }

    artifacts = []
    for spec in model["artifacts"]:
        artifacts.append({
            "id": spec["id"],
            "label": spec["label"],
            "kind": spec["kind"],
            "required": spec.get("required", True),
            "sha256": spec.get("sha256"),
            **artifact_state(spec, directory),
        })
    required = [a for a in artifacts if a["required"]]
    missing = [a for a in required if a["state"] != "present"]
    processes = []
    for spec in model["launch"]["processes"]:
        processes.append({
            "name": spec["name"],
            "argv": expand_model_argv(spec["argv"], directory),
            "env": expand_model_env(spec.get("env"), directory),
            "health": spec.get("health"),
            "verify": spec.get("verify") or [],
            "timeout_s": float(spec.get("startup_timeout_s") or 120),
        })
    return {
        **base,
        "installed": not missing,
        "artifacts": artifacts,
        "missing": [a["label"] for a in missing],
        "processes": processes,
        "api": model["launch"]["api"],
        "sampling": model["launch"].get("sampling") or {},
        "provider": "managed",
        "api_key_env": None,
    }


def parse_remote_roles(env: dict | None = None) -> list[str]:
    """Roles allowed to use remote providers, from PINAX_REMOTE_ROLES.

    Comma-separated role names; empty/unknown tokens are ignored. The default
    is empty, so no remote role is eligible.
    """
    environment = os.environ if env is None else env
    raw = environment.get(REMOTE_ROLES_ENV) or ""
    if not isinstance(raw, str):
        return []
    roles = {part.strip().lower() for part in raw.split(",") if part.strip()}
    return sorted(role for role in roles if ROLE_RE.match(role))


def remote_role_allowed(role: str | None, env: dict | None = None) -> bool:
    return isinstance(role, str) and bool(role) and role in parse_remote_roles(env)


def model_availability(model: dict, root: Path, role: str | None = None,
                       env: dict | None = None) -> dict:
    """Structured selection eligibility for one model and role.

    Remote providers are eligible only when the role is allowed by
    PINAX_REMOTE_ROLES *and* the provider's declared API-key variable is set.
    A direct start without a role never makes a provider eligible.
    """
    environment = os.environ if env is None else env
    provider = model.get("provider")
    if provider is not None:
        if role is not None and role not in model_roles(model):
            return {"available": False, "reason": "role", "role": role,
                    "detail": f"model does not declare role {role!r}"}
        if not isinstance(role, str) or not role:
            return {"available": False, "reason": "policy", "role": role,
                    "detail": "a remote provider requires a role allowed by " + REMOTE_ROLES_ENV
                              + " (no role supplied)"}
        if not remote_role_allowed(role, environment):
            return {"available": False, "reason": "policy", "role": role,
                    "detail": f"remote role {role!r} is not allowed by {REMOTE_ROLES_ENV}"}
        key_env = provider.get("api_key_env")
        if key_env and not environment.get(key_env):
            return {"available": False, "reason": "missing_key", "role": role,
                    "detail": f"API key environment variable {key_env} is not set"}
        return {"available": True, "reason": "ok", "role": role,
                "detail": "remote provider configured"}
    if role is not None and role not in model_roles(model):
        return {"available": False, "reason": "role", "role": role,
                "detail": f"model does not declare role {role!r}"}
    resolved = resolve_model(model, root)
    if not resolved["installed"]:
        missing = list(resolved["missing"])
        shown = ", ".join(missing[:3])
        if len(missing) > 3:
            shown += f" (+{len(missing) - 3} more)"
        return {"available": False, "reason": "not_installed", "role": role,
                "detail": "not installed: " + shown}
    return {"available": True, "reason": "ok", "role": role, "detail": "installed"}


def model_available(model: dict, root: Path, role: str | None = None,
                    env: dict | None = None) -> tuple[bool, str]:
    """Whether a model can be selected for ``role`` without a network probe."""
    result = model_availability(model, root, role, env)
    return result["available"], result["detail"]


def model_candidates(models: dict[str, dict], role: str = "curator") -> list[dict]:
    """Models declaring ``role``, highest priority first."""
    candidates = [m for m in models.values() if role in model_roles(m)]
    candidates.sort(key=lambda m: (-model_priority(m), m["id"]))
    return candidates


def _override_env_name(role: str) -> str:
    if role == "curator":
        return "PINAX_CURATOR_MODEL"
    if role == "evaluator":
        return "PINAX_EVALUATOR_MODEL"
    return "PINAX_" + re.sub(r"[^A-Za-z0-9]+", "_", role).upper() + "_MODEL"


def select_model_detail(models: dict[str, dict], root: Path, role: str = "curator",
                       override: str | None = None, env: dict | None = None) -> dict:
    """Select a model for ``role`` with structured skip/override diagnostics.

    An explicit override must name an existing model that declares the role and
    is currently eligible (including the remote-role gate and API key). A
    rejected override returns no model: it never falls through to normal
    selection and never bypasses the egress policy.
    """
    environment = os.environ if env is None else env
    skipped: list[dict] = []
    override_info = None
    if override:
        model = models.get(override)
        if model is None:
            message = f"override {override!r} rejected for role {role}: no model with that id"
            override_info = {"requested": override, "applied": False, "rejected": True,
                             "reason": message, "reason_kind": "not_found"}
            return {"model_id": None, "selection": message, "role": role,
                    "override": override_info, "skipped": skipped}
        eligible = model_availability(model, root, role=role, env=environment)
        if not eligible["available"]:
            message = (f"override {override!r} rejected for role {role}: "
                       f"{eligible['detail']}")
            override_info = {"requested": override, "applied": False, "rejected": True,
                             "reason": message, "reason_kind": eligible["reason"]}
            return {"model_id": None, "selection": message, "role": role,
                    "override": override_info, "skipped": skipped}
        override_name = _override_env_name(role)
        message = f"selected by {override_name}: role {role}, priority {model_priority(model):g}"
        override_info = {"requested": override, "applied": True, "rejected": False,
                         "reason": message, "reason_kind": "ok"}
        return {"model_id": override, "selection": message, "role": role,
                "override": override_info, "skipped": skipped}

    candidates = model_candidates(models, role)
    for model in candidates:
        eligible = model_availability(model, root, role=role, env=environment)
        if eligible["available"]:
            reason = f"role {role}, priority {model_priority(model):g}: {eligible['detail']}"
            if skipped:
                reason += "; skipped " + "; ".join(
                    f"{s['model_id']} ({s['detail']})" for s in skipped)
            return {"model_id": model["id"], "selection": reason, "role": role,
                    "override": None, "skipped": skipped}
        skipped.append({"model_id": model["id"], "reason": eligible["reason"],
                        "detail": eligible["detail"]})
    reason = f"no available model declares role {role}"
    if skipped:
        reason += "; skipped " + "; ".join(
            f"{s['model_id']} ({s['detail']})" for s in skipped)
    return {"model_id": None, "selection": reason, "role": role,
            "override": None, "skipped": skipped}


def select_model(models: dict[str, dict], root: Path, role: str = "curator",
                 override: str | None = None, env: dict | None = None) -> tuple[str | None, str]:
    """Pick the highest-priority available model for a role (2-tuple wrapper)."""
    detail = select_model_detail(models, root, role=role, override=override, env=env)
    return detail["model_id"], detail["selection"]


def resolve_model_artifact_path(model: dict, root: Path, spec: dict) -> Path:
    return safe_join(model_dir(root, model), spec["path"])
