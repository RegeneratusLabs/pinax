"""Agent manifests: the small models that report to Pinax.

One directory per agent under ``agents/<id>/agent.json``.  The manifest names
the model, optional declared metrics, and optionally the pipeline stage the
agent can run for a fieldbook case.  Adding a reporting model is adding a
manifest, not changing the harness.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .skills import SkillError, resolve_skill
from .util import finite_number

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
METRIC_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
SCHEMA = 1
ITEM_KINDS = ("weed_photo", "leaf_photo", "soil_test", "weather", "satellite", "note", "question")


class AgentError(ValueError):
    """An agent manifest is malformed."""


def _need(condition: bool, where: str, message: str) -> None:
    if not condition:
        raise AgentError(f"{where}: {message}")


def validate_agent(agent: dict, where: str = "agent", pack_ids: set[str] | None = None,
                   root: Path | None = None) -> None:
    _need(isinstance(agent, dict), where, "must be a JSON object")
    _need(agent.get("schema") == SCHEMA, where, f"schema must be {SCHEMA}")
    for key in ("id", "name"):
        _need(isinstance(agent.get(key), str) and bool(agent[key]), where, f"missing {key}")
    _need(bool(ID_RE.match(agent["id"])), where, "id must be lower-case letters, digits and hyphens")
    known = {"schema", "id", "name", "description", "pack", "skill", "model", "metrics",
             "tags", "stage"}
    extra = set(agent) - known
    _need(not extra, where, "unknown field(s): " + ", ".join(sorted(extra)))

    skill = agent.get("skill")
    if skill is not None:
        _need(isinstance(skill, str) and bool(skill), where, "skill must be a non-empty string")
        base_root = Path(root).resolve() if root is not None else Path.cwd()
        try:
            resolve_skill(skill, base_root)
        except SkillError as exc:
            raise AgentError(f"{where}: {exc}") from exc

    model = agent.get("model")
    _need(isinstance(model, dict), where, "model must be an object")
    for key in ("family", "name"):
        _need(isinstance(model.get(key), str) and bool(model[key]), where, f"model.{key} is required")
    for key in ("version", "quantization", "runtime"):
        if model.get(key) is not None:
            _need(isinstance(model[key], str) and bool(model[key]), where, f"model.{key} must be a non-empty string")
    _need(isinstance(agent.get("description", ""), str), where, "description must be a string")

    pack = agent.get("pack")
    if pack is not None:
        _need(isinstance(pack, str) and bool(pack), where, "pack must be a non-empty string")
        if pack_ids is not None:
            _need(pack in pack_ids, where, f"pack {pack!r} is not a loaded capability pack")

    tags = agent.get("tags")
    if tags is not None:
        _need(isinstance(tags, list) and all(isinstance(t, str) and t for t in tags), where,
              "tags must be a list of strings")

    metrics = agent.get("metrics")
    if metrics is not None:
        _need(isinstance(metrics, dict), where, "metrics must be an object")
        for name, spec in metrics.items():
            w = f"{where}: metrics.{name}"
            _need(bool(METRIC_RE.match(name)), w, "metric names use lower-case letters, digits, underscore or hyphen")
            _need(isinstance(spec, dict), w, "must be an object")
            for key in ("unit", "description"):
                if spec.get(key) is not None:
                    _need(isinstance(spec[key], str), w, f"{key} must be a string")
            if spec.get("direction") is not None:
                _need(spec["direction"] in ("up", "down"), w, "direction must be 'up' or 'down'")

    stage = agent.get("stage")
    if stage is not None:
        _need(isinstance(stage, dict), where, "stage must be an object")
        for key in ("id", "name", "handler"):
            _need(isinstance(stage.get(key), str) and bool(stage[key]), where, f"stage.{key} is required")
        accepts = stage.get("accepts")
        _need(isinstance(accepts, list) and bool(accepts)
              and all(isinstance(k, str) and k in ITEM_KINDS for k in accepts),
              where, "stage.accepts must list data-point kinds (" + ", ".join(ITEM_KINDS) + ")")
        order = stage.get("order", 50)
        _need(finite_number(order) and 0 <= float(order) <= 1000, where, "stage.order must be between 0 and 1000")
        bundle = stage.get("bundle")
        if bundle is not None:
            _need(isinstance(bundle, dict), where, "stage.bundle must be an object")
            keys = set(bundle) & {"pack", "model"}
            _need(len(keys) == 1, where, "stage.bundle needs exactly one of pack or model")
            target = bundle.get("pack") or bundle.get("model")
            _need(isinstance(target, str) and bool(target), where, "stage.bundle.pack/model must be a string")
            if bundle.get("pack") and pack_ids is not None:
                _need(bundle["pack"] in pack_ids, where, f"stage.bundle.pack {bundle['pack']!r} is not a loaded pack")
            if bundle.get("memory_mb") is not None:
                _need(finite_number(bundle["memory_mb"]) and bundle["memory_mb"] > 0,
                      where, "stage.bundle.memory_mb must be a positive number")
        if stage.get("options") is not None:
            _need(isinstance(stage["options"], dict), where, "stage.options must be an object")


def load_agents(agents_dir: Path, pack_ids: set[str] | None = None,
                root: Path | None = None) -> list[dict]:
    agents: list[dict] = []
    seen: set[str] = set()
    stage_ids: set[str] = set()
    if root is None:
        root = Path(agents_dir).resolve().parent
    for path in sorted(Path(agents_dir).glob("*/agent.json")):
        try:
            agent = json.loads(path.read_text())
        except Exception as exc:  # noqa: BLE001 - report the file, not a stack trace
            raise AgentError(f"{path}: {exc}") from exc
        validate_agent(agent, str(path), pack_ids, root=root)
        if agent["id"] in seen:
            raise AgentError(f"{path}: duplicate agent id {agent['id']!r}")
        seen.add(agent["id"])
        stage = agent.get("stage")
        if stage:
            if stage["id"] in stage_ids:
                raise AgentError(f"{path}: duplicate stage id {stage['id']!r}")
            stage_ids.add(stage["id"])
        agents.append(agent)
    return agents


def stage_agents(agents: dict[str, dict]) -> list[dict]:
    """Agents that declare a runnable stage, in manifest order."""
    return [a for a in agents.values() if a.get("stage")]
