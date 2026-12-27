"""Pack manifests: validation, resolution and the state of a capability.

A pack is a directory under ``packs/`` with a ``pack.json``. It names the
engine checkout that holds the code, the artifacts that make the engine usable,
how to get them, how to launch it and where its UI is. Everything the shell
needs to decide "can this part switch on?" comes from that one file.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .artifacts import ArtifactError, artifact_state, safe_join

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
SCHEMA = 1
ACQUISITIONS = {"download", "installer"}
STR_FIELDS = ("id", "name", "tagline", "summary", "kind")


class PackError(ValueError):
    """A pack manifest is malformed."""


def _need(condition: bool, where: str, message: str) -> None:
    if not condition:
        raise PackError(f"{where}: {message}")


def validate_pack(pack: dict, where: str = "pack") -> None:
    _need(isinstance(pack, dict), where, "must be a JSON object")
    _need(pack.get("schema") == SCHEMA, where, f"schema must be {SCHEMA}")
    for key in STR_FIELDS:
        _need(isinstance(pack.get(key), str) and bool(pack[key]), where, f"missing {key}")
    _need(bool(ID_RE.match(pack["id"])), where, "id must be lower-case letters, digits and hyphens")

    acquisition = pack.get("acquisition", "download")
    _need(acquisition in ACQUISITIONS, where, "acquisition must be 'download' or 'installer'")
    engine = pack.get("engine")
    if engine is not None:
        _need(isinstance(engine, dict), where, "engine must be an object")
        _need(isinstance(engine.get("python"), str) and bool(engine["python"]), where, "engine.python is required")
        for key in ("repo", "default_dir", "dir_env", "fallback_dir"):
            if engine.get(key) is not None:
                _need(isinstance(engine[key], str), where, f"engine.{key} must be a string")
        for req in engine.get("require") or []:
            _need(isinstance(req, str) and bool(req), where, "engine.require entries must be strings")
    else:
        # A static capability has no engine: no processes to run and nothing to
        # install. Its files live in its own pack directory.
        _need(acquisition != "installer", where, "an installer pack needs an engine")
        _need(not ((pack.get("launch") or {}).get("processes") or []), where,
              "a pack with launch processes needs an engine")

    artifacts = pack.get("artifacts")
    _need(isinstance(artifacts, list), where, "artifacts must be a list")
    seen: set[str] = set()
    for i, art in enumerate(artifacts):
        w = f"{where}: artifacts[{i}]"
        _need(isinstance(art, dict), w, "must be an object")
        for key in ("id", "label", "kind"):
            _need(isinstance(art.get(key), str) and bool(art[key]), w, f"missing {key}")
        _need(art["id"] not in seen, w, f"duplicate id {art['id']!r}")
        seen.add(art["id"])
        for key in ("path", "glob"):
            if art.get(key) is not None:
                _need(isinstance(art[key], str) and bool(art[key]), w, f"{key} must be a string")
        _need(bool(art.get("path") or art.get("glob")), w, "needs path or glob")
        if art.get("bytes") is not None:
            _need(isinstance(art["bytes"], int) and not isinstance(art["bytes"], bool) and art["bytes"] > 0,
                  w, "bytes must be a positive integer")
        if art.get("sha256") is not None:
            _need(re.fullmatch(r"[0-9a-f]{64}", str(art["sha256"])) is not None,
                  w, "sha256 must be 64 lower-case hex characters")
        if art.get("bytes") is not None or art.get("sha256") is not None:
            _need(bool(art.get("path")), w, "bytes/sha256 require path (a glob cannot be verified)")
        if art.get("url") is not None:
            _need(isinstance(art["url"], str) and bool(art["url"]), w, "url must be a non-empty string")
        if acquisition == "download" and art.get("required", True) and not art.get("url"):
            _need(False, w, "a required downloaded artifact needs a url")

    if acquisition == "installer":
        commands = (pack.get("install") or {}).get("commands") or []
        _need(bool(commands), where, "installer packs need install.commands")
        for command in commands:
            _need(isinstance(command, dict) and isinstance(command.get("argv"), list) and command["argv"]
                  and all(isinstance(a, str) and a for a in command["argv"]),
                  where, "install.commands entries need a non-empty argv list of strings")
            if command.get("timeout_s") is not None:
                _need(isinstance(command["timeout_s"], (int, float))
                      and not isinstance(command["timeout_s"], bool) and command["timeout_s"] > 0,
                      where, "install.commands timeout_s must be a positive number")

    launch = pack.get("launch")
    if launch is not None:
        _need(isinstance(launch, dict), where, "launch must be an object")
        processes = launch.get("processes") or []
        _need(isinstance(processes, list), where, "launch.processes must be a list")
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
            if spec.get("verify") is not None:
                _need(isinstance(spec["verify"], list), where, "process.verify must be a list")
                for check in spec["verify"]:
                    _need(isinstance(check, dict) and isinstance(check.get("url"), str)
                          and bool(check["url"]) and isinstance(check.get("contains"), str)
                          and bool(check["contains"]),
                          where, "process.verify entries need a url and a contains string")
    ui = (launch or {}).get("ui") or pack.get("ui")
    _need(isinstance(ui, str) and bool(ui), where, "launch.ui is required")

def load_packs(packs_dir: Path) -> list[dict]:
    packs: list[dict] = []
    seen: set[str] = set()
    for path in sorted(Path(packs_dir).glob("*/pack.json")):
        try:
            pack = json.loads(path.read_text())
        except Exception as exc:  # noqa: BLE001 - report the file, not a stack trace
            raise PackError(f"{path}: {exc}") from exc
        validate_pack(pack, str(path))
        if pack["id"] in seen:
            raise PackError(f"{path}: duplicate pack id {pack['id']!r}")
        seen.add(pack["id"])
        packs.append(pack)
    return packs


def engine_dir(pack: dict, root: Path) -> Path:
    engine = pack["engine"]
    env_name = engine.get("dir_env")
    if env_name and os.environ.get(env_name):
        return Path(os.environ[env_name]).expanduser().resolve()
    default = engine.get("default_dir") or f"../{pack['id']}"
    candidate = (Path(root) / default).expanduser().resolve()
    fallback = engine.get("fallback_dir")
    if fallback and not candidate.exists():
        fallback_path = Path(fallback).expanduser().resolve()
        if fallback_path.is_dir():
            return fallback_path
    return candidate


def _expand(value, engine: Path, python: str) -> str:
    return str(value).replace("{engine}", str(engine)).replace("{python}", python)


def expand_argv(argv, engine: Path, python: str) -> list[str]:
    return [_expand(a, engine, python) for a in argv]


def expand_env(env, engine: Path, python: str) -> dict[str, str]:
    return {key: _expand(value, engine, python) for key, value in (env or {}).items()}


def _require_ok(engine: Path, pattern: str) -> bool:
    if any(ch in pattern for ch in "*?["):
        try:
            return any(p.exists() for p in engine.glob(pattern))
        except (ValueError, OSError):
            return False
    return (engine / pattern).exists()


def resolve_pack(pack: dict, root: Path) -> dict:
    """Resolve paths and live state for one pack."""
    engine_spec = pack.get("engine")
    if engine_spec:
        engine = engine_dir(pack, root)
        python = str(engine / engine_spec["python"])
        missing = [req for req in (engine_spec.get("require") or []) if not _require_ok(engine, req)]
    else:
        # Static pack: its own directory is the content root.
        engine = (Path(root) / "packs" / pack["id"]).resolve()
        python = "python3"
        missing = []

    artifacts = []
    for spec in pack["artifacts"]:
        state = artifact_state(spec, engine)
        artifacts.append({
            "id": spec["id"],
            "label": spec["label"],
            "kind": spec["kind"],
            "required": spec.get("required", True),
            "sha256": spec.get("sha256"),
            **state,
        })

    required = [a for a in artifacts if a["required"]]
    missing_artifacts = [a for a in required if a["state"] != "present"]
    acquisition = pack.get("acquisition", "download")

    launch = pack.get("launch") or {}
    ui_url = launch.get("ui") or pack.get("ui")
    # A reader can be exposed beyond loopback without editing its manifest:
    # PINAX_<ID>_UI_URL overrides the page the hub frames and opens.
    ui_env = f"PINAX_{pack['id'].upper().replace('-', '_')}_UI_URL"
    ui_url = os.environ.get(ui_env) or ui_url
    ui_ready = True
    if isinstance(ui_url, str) and ui_url.startswith("/packs/"):
        try:
            ui_ready = safe_join(Path(root) / "packs", ui_url[len("/packs/"):]).is_file()
        except ArtifactError:
            ui_ready = False
    ready = not missing and not missing_artifacts and ui_ready

    processes = []
    for spec in launch.get("processes") or []:
        processes.append({
            "name": spec["name"],
            "argv": expand_argv(spec["argv"], engine, python),
            "env": expand_env(spec.get("env"), engine, python),
            "health": spec.get("health"),
            "verify": spec.get("verify") or [],
            "timeout_s": float(spec.get("startup_timeout_s") or 120),
        })

    return {
        "engine": engine,
        "python": python,
        "engine_present": not missing,
        "missing_requires": missing,
        "artifacts": artifacts,
        "ready": ready,
        "ui_ready": ui_ready,
        "acquisition": acquisition,
        "processes": processes,
        "ui_url": ui_url,
        "download_bytes": sum(a["expected"] or 0 for a in missing_artifacts) if acquisition == "download" else 0,
        "size_bytes": sum(a["expected"] or 0 for a in required),
    }
