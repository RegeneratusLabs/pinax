"""Benchmark corpus runner: synthetic scenarios through the real synthesis path.

Usage::

    python3 -m pinax.benchmark [--root PATH] [--scenarios DIR] [--out DIR]
                               [--model ID] [--judge ID] [--tag NAME]

The runner never touches the production stores: it resolves models from the
root's manifests, starts/stops managed models with a temporary Supervisor log
directory, and runs scenarios through the same synthesis validators. Scenario
results go to ``eval/results`` (gitignored); both JSON and markdown carry the
self-review caveat when the judge is the candidate model.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from .artifacts import verify_artifact
from .evaluation_job import deterministic_block, extra_values_for, has_kept_blocks, kept_counts
from .evaluations import build_review_messages, validate_model_review
from .harness import chat_completion, extract_json, synthesise, trim_evidence
from .models import (
    load_models, model_availability, select_model_detail, resolve_model,
)
from .supervisor import Supervisor
from .util import evidence_values_support, finite_number, now_iso, text_numbers

SCENARIO_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SCENARIO_FIELDS = {"schema", "id", "kind", "title", "agent_ids", "evidence"}
EVIDENCE_TYPES = {"fact", "report", "item", "stage", "derived"}
MAX_SCENARIO_BYTES = 512 * 1024


class BenchmarkError(RuntimeError):
    """Benchmark configuration, scenario or model-start failure."""


def validate_scenario(scenario, where: str = "scenario") -> dict:
    if not isinstance(scenario, dict):
        raise BenchmarkError(f"{where}: must be a JSON object")
    extra = set(scenario) - SCENARIO_FIELDS
    if extra:
        raise BenchmarkError(f"{where}: unknown field(s): " + ", ".join(sorted(extra)))
    if scenario.get("schema") != 1:
        raise BenchmarkError(f"{where}: schema must be 1")
    ident = scenario.get("id")
    if not isinstance(ident, str) or not SCENARIO_ID_RE.match(ident):
        raise BenchmarkError(f"{where}: id must be lower-case letters, digits and hyphens")
    kind = scenario.get("kind")
    if kind not in ("briefing", "field"):
        raise BenchmarkError(f"{where}: kind must be 'briefing' or 'field'")
    title = scenario.get("title")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200:
        raise BenchmarkError(f"{where}: title must be 1-200 characters")
    agent_ids = scenario.get("agent_ids", [])
    if not isinstance(agent_ids, list) or len(agent_ids) > 32 \
            or not all(isinstance(a, str) and a and len(a) <= 80 for a in agent_ids) \
            or len(set(agent_ids)) != len(agent_ids):
        raise BenchmarkError(f"{where}: agent_ids must be a list of unique agent ids")
    if kind == "briefing" and not agent_ids:
        raise BenchmarkError(f"{where}: a briefing scenario needs agent_ids")
    evidence = scenario.get("evidence")
    if not isinstance(evidence, dict) or not evidence:
        raise BenchmarkError(f"{where}: evidence must be a non-empty object")
    clean_evidence = {}
    for eid, record in evidence.items():
        w = f"{where}: evidence[{eid!r}]"
        if not isinstance(eid, str) or not eid or len(eid) > 120:
            raise BenchmarkError(f"{w}: evidence ids must be short strings")
        if not isinstance(record, dict):
            raise BenchmarkError(f"{w}: must be an object")
        if record.get("id", eid) != eid:
            raise BenchmarkError(f"{w}: id must match its key")
        if record.get("type") not in EVIDENCE_TYPES:
            raise BenchmarkError(f"{w}: type must be one of " + ", ".join(sorted(EVIDENCE_TYPES)))
        agent = record.get("agent")
        if agent is not None and not isinstance(agent, str):
            raise BenchmarkError(f"{w}: agent must be a string or null")
        text = record.get("text")
        if not isinstance(text, str) or len(text) > 4000:
            raise BenchmarkError(f"{w}: text must be a string of at most 4000 characters")
        values = record.get("values", [])
        if not isinstance(values, list) or len(values) > 200 \
                or not all(finite_number(v) and not isinstance(v, bool) for v in values):
            raise BenchmarkError(f"{w}: values must be a list of finite numbers")
        clean = dict(record)
        clean.setdefault("id", eid)
        clean["values"] = [float(v) for v in values]
        for number, is_pct, token, decimals in text_numbers(text):
            if not evidence_values_support(number, is_pct, decimals, clean["values"]):
                raise BenchmarkError(
                    f"{w}: text number {token!r} is not supported by values; "
                    "scenario evidence must be internally consistent"
                )
        clean_evidence[eid] = clean
    out = {"schema": 1, "id": ident, "kind": kind, "title": title.strip(),
           "evidence": clean_evidence}
    if agent_ids or kind == "briefing":
        out["agent_ids"] = list(agent_ids)
    return out


def load_scenarios(scenarios_dir: Path) -> list[dict]:
    scenarios_dir = Path(scenarios_dir)
    if not scenarios_dir.is_dir():
        raise BenchmarkError(f"scenario directory not found: {scenarios_dir}")
    paths = sorted(scenarios_dir.glob("*.json"))
    if not paths:
        raise BenchmarkError(f"no scenario JSON files in {scenarios_dir}")
    scenarios = []
    seen = set()
    for path in paths:
        try:
            raw = path.read_bytes()
            if len(raw) > MAX_SCENARIO_BYTES:
                raise BenchmarkError(f"{path}: scenario file is too large")
            scenario = validate_scenario(json.loads(raw.decode("utf-8")), str(path))
        except BenchmarkError as exc:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BenchmarkError(f"{path}: {exc}") from exc
        if scenario["id"] in seen:
            raise BenchmarkError(f"{path}: duplicate scenario id {scenario['id']!r}")
        seen.add(scenario["id"])
        scenarios.append(scenario)
    return scenarios


def _check_cancel_placeholder() -> None:  # pragma: no cover - reserved for a future CLI signal
    return None


class _Runtime:
    """Start/verify managed bundles in a temporary Supervisor; remote needs no process."""

    def __init__(self, root: Path, models: dict, env: dict, supervisor: Supervisor):
        self.root = root
        self.models = models
        self.env = env
        self.supervisor = supervisor
        self._verified: dict[str, tuple[int, int, str]] = {}
        self.started: set[str] = set()

    def resolve(self, model_id: str, role: str) -> dict:
        model = self.models.get(model_id)
        if model is None:
            raise BenchmarkError(f"model {model_id!r} is not declared")
        eligibility = model_availability(model, self.root, role=role, env=self.env)
        if not eligibility["available"]:
            raise BenchmarkError(f"model {model_id} is not eligible for role {role}: {eligibility['detail']}")
        return resolve_model(model, self.root)

    def start(self, model_id: str, role: str) -> dict:
        resolved = self.resolve(model_id, role)
        if resolved.get("provider") == "openai-compatible":
            return resolved
        if not resolved["installed"]:
            raise BenchmarkError(f"model {model_id} is not installed: " + ", ".join(resolved["missing"][:4]))
        model = self.models[model_id]
        for spec in model.get("artifacts") or []:
            if not spec.get("sha256"):
                continue
            from .artifacts import safe_join
            path = safe_join(resolved["dir"], spec["path"])
            if path.is_file():
                stat = path.stat()
                cached = self._verified.get(str(path))
                if cached == (stat.st_mtime_ns, stat.st_size, spec["sha256"]):
                    continue
            ok, detail = verify_artifact(spec, resolved["dir"])
            if not ok:
                raise BenchmarkError(f"model {model_id} failed verification: {detail}")
            if path.is_file():
                stat = path.stat()
                self._verified[str(path)] = (stat.st_mtime_ns, stat.st_size, spec["sha256"])
        owner = "benchmark:" + model_id
        try:
            result = self.supervisor.start(owner, resolved["processes"], resolved["dir"])
        except Exception as exc:  # noqa: BLE001
            raise BenchmarkError(f"could not start model {model_id}: {exc}") from exc
        if not result.get("ok"):
            raise BenchmarkError(f"could not start model {model_id}: {result.get('error') or 'start failed'}")
        states = self.supervisor.status(owner, resolved["processes"])
        if any(p.get("running") and not p.get("owned") for p in states):
            self.supervisor.stop(owner)
            raise BenchmarkError(f"model {model_id} adopted a server Pinax did not start")
        self.started.add(model_id)
        return resolved

    def stop(self, model_id: str) -> None:
        if model_id in self.started:
            self.supervisor.stop("benchmark:" + model_id)
            self.started.discard(model_id)

    def call(self, spec: dict, messages: list[dict]) -> tuple[str, dict]:
        api = spec["api"]
        served = spec.get("served_as") or spec["name"]
        api_key_env = spec.get("api_key_env") or "PINAX_HARNESS_API_KEY"
        api_key = self.env.get(api_key_env)
        meta: dict = {}
        text = chat_completion(api, served, messages, spec.get("sampling"), api_key=api_key,
                               metadata=meta, timeout=float(self.env.get("PINAX_BENCHMARK_TIMEOUT_S", "300")))
        return text, meta


def _zero_usage() -> dict:
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def _add_usage(total: dict, meta: dict) -> None:
    reported = meta.get("usage") or {}
    for key in total:
        total[key] += int(reported.get(key, 0) or 0)


def _short_error(exc: Exception) -> str:
    return " ".join(str(exc).split())[:400]


def _run_candidate_phase(runtime: _Runtime, model_id: str | None, selection: dict,
                         scenarios: list[dict], candidate: dict | None) -> list[dict]:
    results = []
    if model_id is None:
        reason = f"no candidate model available: {selection.get('selection') or 'none selected'}"
        for scenario in scenarios:
            results.append({
                "id": scenario["id"], "kind": scenario["kind"], "title": scenario["title"],
                "status": "unavailable", "candidate_model_id": None,
                "attempts": 0, "kept_blocks": kept_counts(scenario["kind"], {}),
                "dropped_by_code": {}, "latency_s": 0.0, "usage": _zero_usage(),
                "error": reason, "_blocks": None, "_evidence": None,
                "_deterministic": None, "_judge_pending": False,
            })
        return results
    start_error = None
    spec = None
    try:
        model = runtime.models.get(model_id)
        if model is not None:
            spec = runtime.start(model_id, "curator")
    except Exception as exc:  # noqa: BLE001
        start_error = _short_error(exc)
    try:
        for scenario in scenarios:
            kind = scenario["kind"]
            evidence = trim_evidence(scenario["evidence"], priority=("S:", "D:"))
            if start_error is not None:
                results.append({
                    "id": scenario["id"], "kind": kind, "title": scenario["title"],
                    "status": "error", "candidate_model_id": model_id,
                    "attempts": 0, "kept_blocks": kept_counts(kind, {}),
                    "dropped_by_code": {}, "latency_s": 0.0, "usage": _zero_usage(),
                    "error": "candidate model failed to start: " + start_error,
                    "_blocks": None, "_evidence": None, "_deterministic": None,
                    "_judge_pending": False,
                })
                continue
            started = time.monotonic()
            usage = _zero_usage()
            try:
                def call(messages, _usage=usage, _spec=spec):
                    text, meta = runtime.call(_spec, messages)
                    _add_usage(_usage, meta)
                    return text

                result = synthesise(call, kind, evidence, {}, set(scenario.get("agent_ids") or []))
                latency = round(time.monotonic() - started, 3)
                blocks = result["blocks"]
                validation = result.get("validation") or {}
                synth_like = {
                    "status": result["status"], "attempts": result["attempts"],
                    "validation": validation,
                    "usage": usage if any(usage.values()) else None,
                    "latency_s": latency,
                }
                deterministic = deterministic_block(kind, blocks, synth_like)
                errors = [str(e) for e in (result.get("errors") or [])][:6]
                record = {
                    "id": scenario["id"], "kind": kind, "title": scenario["title"],
                    "status": result["status"], "candidate_model_id": model_id,
                    "attempts": result["attempts"],
                    "kept_blocks": deterministic["kept_blocks"],
                    "dropped_by_code": deterministic["dropped_by_code"],
                    "latency_s": latency, "usage": usage,
                    "error": ("; ".join(errors)[:500] if errors else None),
                    "_blocks": blocks, "_evidence": evidence, "_deterministic": deterministic,
                    "_judge_pending": bool(has_kept_blocks(kind, blocks)),
                }
            except Exception as exc:  # noqa: BLE001 - one failed scenario is data, not a crash
                results.append({
                    "id": scenario["id"], "kind": kind, "title": scenario["title"],
                    "status": "error", "candidate_model_id": model_id,
                    "attempts": 0, "kept_blocks": kept_counts(kind, {}),
                    "dropped_by_code": {}, "latency_s": round(time.monotonic() - started, 3),
                    "usage": usage, "error": _short_error(exc),
                    "_blocks": None, "_evidence": None, "_deterministic": None,
                    "_judge_pending": False,
                })
                continue
            results.append(record)
    finally:
        runtime.stop(model_id)
    return results


def _judge_record(judge_id: str, model: dict | None, self_review: bool, status: str,
                  review: dict | None, reason: str | None, validation: dict | None,
                  latency: float, usage: dict) -> dict:
    return {
        "model_id": judge_id,
        "name": (model or {}).get("name") or judge_id,
        "provider": "openai-compatible" if (model or {}).get("provider") is not None else "managed",
        "same_as_target_model": bool(self_review),
        "self_review_caveat": bool(self_review),
        "status": status,
        "scores": (review or {}).get("scores"),
        "safety": (review or {}).get("safety"),
        "summary": (review or {}).get("summary"),
        "issues": (review or {}).get("issues") or [],
        "strengths": (review or {}).get("strengths") or [],
        "reason": reason,
        "dropped": (validation or {}).get("dropped") if validation else None,
        "latency_s": latency,
        "usage": usage,
    }


def _run_judge_phase(runtime: _Runtime, candidate_id: str | None, judge_id: str | None,
                     judge_detail: dict, results: list[dict]) -> None:
    start_error = None
    spec = None
    judge_model = runtime.models.get(judge_id) if judge_id else None
    if judge_id is None:
        reason = f"judge unavailable: {judge_detail.get('selection') or 'no evaluator model selected'}"
        for record in results:
            record["judge"] = None
            record["judge_reason"] = reason
        return
    try:
        spec = runtime.start(judge_id, "evaluator")
    except Exception as exc:  # noqa: BLE001
        start_error = _short_error(exc)
    try:
        for record in results:
            if start_error is not None:
                record["judge"] = None
                record["judge_reason"] = "judge model failed to start: " + start_error
                continue
            if not record.get("_judge_pending") or record.get("_blocks") is None:
                record["judge"] = None
                if record.get("status") in ("unavailable",):
                    record["judge_reason"] = "judge skipped: no candidate synthesis"
                elif record.get("status") == "error":
                    record["judge_reason"] = "judge skipped: candidate failed"
                else:
                    record["judge_reason"] = "judge skipped: target is facts-only"
                continue
            kind = record["kind"]
            evidence = record["_evidence"]
            blocks = record["_blocks"]
            deterministic = record["_deterministic"]
            messages = build_review_messages(kind, evidence, blocks, deterministic)
            started = time.monotonic()
            usage = _zero_usage()
            validation = None
            review = None
            status = "deterministic-only"
            reason = None
            try:
                text, meta = runtime.call(spec, messages)
                _add_usage(usage, meta)
                latency = round(time.monotonic() - started, 3)
                try:
                    outcome = validate_model_review(
                        extract_json(text), evidence,
                        extra_values=extra_values_for(blocks, deterministic))
                except Exception as exc:  # noqa: BLE001
                    outcome = {"review": None, "valid": False,
                               "errors": [f"output was not valid JSON: {exc}"],
                               "dropped": {"total": 1}}
                validation = outcome
                errors = outcome.get("errors") or []
                if outcome.get("valid") and outcome.get("review") is not None:
                    review = outcome["review"]
                    dropped = outcome.get("dropped") or {}
                    drop_total = sum(v for k, v in dropped.items()
                                     if k in ("safety", "issues", "strengths") and isinstance(v, int))
                    if drop_total or errors:
                        status = "partial"
                        reason = "dropped invalid evaluator block(s): " + "; ".join(
                            str(e) for e in errors[:4])[:400]
                    else:
                        status = "complete"
                else:
                    reason = ("evaluator review rejected: "
                              + ("; ".join(str(e) for e in errors[:4]) or "no valid review"))[:500]
            except Exception as exc:  # noqa: BLE001
                latency = round(time.monotonic() - started, 3)
                reason = "evaluator unavailable: " + _short_error(exc)
            self_review = judge_id == candidate_id
            record["judge"] = _judge_record(judge_id, judge_model, self_review, status, review,
                                            reason, validation, latency, usage)
            record["judge_reason"] = reason
    finally:
        runtime.stop(judge_id)


def _markdown(result: dict) -> str:
    lines = []
    tag = result.get("tag")
    lines.append("# Pinax benchmark" + (f" — {tag}" if tag else ""))
    lines.append("")
    lines.append(f"Generated: {result['generated_at']}  ")
    env = result.get("environment") or {}
    lines.append(f"Environment: Python {env.get('python')}, {env.get('system')} {env.get('machine')}, "
                 f"{env.get('cpu_count')} CPU(s)")
    candidate = result.get("candidate") or {}
    lines.append(f"Candidate (curator): {candidate.get('model_id') or 'none'} — `{candidate.get('selection') or ''}`")
    judge = result.get("judge") or {}
    lines.append(f"Judge (evaluator): {judge.get('model_id') or 'none'} — `{judge.get('selection') or ''}`")
    remote_roles = result.get("remote_roles") or []
    lines.append(f"Remote roles allowed: {', '.join(remote_roles) if remote_roles else 'none (local-only)'}")
    lines.append("")
    if result.get("self_review_count"):
        lines.append("> **Self-review caveat:** the judge and candidate are the same model in "
                     f"{result['self_review_count']} scenario(s). Those scores are a self-check, "
                     "not an independent judge, and must not be read as independent evaluation.")
        lines.append("")
    summary = result.get("summary") or {}
    lines.append("## Summary")
    lines.append("")
    lines.append("| Scenarios | synthesised | partial | facts-only | error | unavailable | judged | self-review |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    lines.append(f"| {summary.get('scenarios', 0)} | {summary.get('synthesised', 0)} | {summary.get('partial', 0)} | "
                 f"{summary.get('facts-only', 0)} | {summary.get('error', 0)} | {summary.get('unavailable', 0)} | "
                 f"{summary.get('judged', 0)} | {summary.get('self_review', 0)} |")
    lines.append("")
    lines.append("## Scenarios")
    lines.append("")
    lines.append("| Scenario | Kind | Status | Attempts | Kept | Dropped | Judge | Scores g/e/c/u | Self-review |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for record in result["scenarios"]:
        kept = sum((record.get("kept_blocks") or {}).values())
        dropped = sum((record.get("dropped_by_code") or {}).values())
        judge_block = record.get("judge")
        if judge_block:
            scores = judge_block.get("scores") or {}
            score_text = "/".join(str(scores.get(k, "—")) for k in
                                  ("groundedness", "evidence_coverage", "calibration", "usefulness"))
            judge_text = judge_block.get("status") or ""
            self_text = "yes" if judge_block.get("same_as_target_model") else "no"
        else:
            score_text = "—"
            judge_text = record.get("judge_reason") or "—"
            self_text = "—"
        lines.append(f"| `{record['id']}` | {record['kind']} | {record['status']} | {record.get('attempts', 0)} | "
                     f"{kept} | {dropped} | {judge_text} | {score_text} | {self_text} |")
    lines.append("")
    lines.append("## Notes")
    lines.append("")
    lines.append("- Results are synthetic scenario runs; no production briefing, case or evaluation store is written.")
    lines.append("- Kept/dropped counts come from the same grounding validators used for production synthesis.")
    lines.append("- Facts-only or errored targets receive no model review.")
    lines.append("- Judge scores are only present when an evaluator model was eligible and returned grounded blocks.")
    lines.append("")
    return "\n".join(lines)


def run_benchmark(root: Path, *, scenarios_dir: Path | None = None, out_dir: Path | None = None,
                  model_override: str | None = None, judge_override: str | None = None,
                  tag: str | None = None, env: dict | None = None, write: bool = True) -> dict:
    root = Path(root).resolve()
    environment = dict(os.environ if env is None else env)
    scenarios_dir = Path(scenarios_dir) if scenarios_dir else root / "eval" / "scenarios"
    out_dir = Path(out_dir) if out_dir else root / "eval" / "results"
    scenarios = load_scenarios(scenarios_dir)
    models_dir = root / "models"
    models = {m["id"]: m for m in load_models(models_dir)} if models_dir.is_dir() else {}
    candidate_detail = select_model_detail(models, root, "curator", override=model_override, env=environment)
    if model_override and (candidate_detail.get("override") or {}).get("rejected"):
        raise BenchmarkError(candidate_detail["selection"])
    judge_detail = select_model_detail(models, root, "evaluator", override=judge_override, env=environment)
    if judge_override and (judge_detail.get("override") or {}).get("rejected"):
        raise BenchmarkError(judge_detail["selection"])
    candidate_id = candidate_detail.get("model_id")
    judge_id = judge_detail.get("model_id")
    tag = (re.sub(r"[^A-Za-z0-9._-]+", "-", tag).strip("-")[:40] if tag else None) or None

    with tempfile.TemporaryDirectory(prefix="pinax-benchmark-") as tmp:
        supervisor = Supervisor(Path(tmp) / "logs")
        runtime = _Runtime(root, models, environment, supervisor)
        try:
            results = _run_candidate_phase(runtime, candidate_id, candidate_detail, scenarios, models)
            _run_judge_phase(runtime, candidate_id, judge_id, judge_detail, results)
        finally:
            for model_id in list(runtime.started):
                runtime.stop(model_id)
            supervisor.shutdown()

    for record in results:
        for key in ("_blocks", "_evidence", "_deterministic", "_judge_pending"):
            record.pop(key, None)
    summary = {
        "scenarios": len(results),
        "synthesised": sum(1 for r in results if r["status"] == "synthesised"),
        "partial": sum(1 for r in results if r["status"] == "partial"),
        "facts-only": sum(1 for r in results if r["status"] == "facts-only"),
        "error": sum(1 for r in results if r["status"] == "error"),
        "unavailable": sum(1 for r in results if r["status"] == "unavailable"),
        "judged": sum(1 for r in results if r.get("judge") is not None
                      and (r["judge"] or {}).get("scores") is not None),
        "deterministic_only_judge": sum(1 for r in results if r.get("judge") is not None
                                        and (r["judge"] or {}).get("status") == "deterministic-only"),
        "self_review": sum(1 for r in results if r.get("judge") is not None
                           and (r["judge"] or {}).get("same_as_target_model")),
        "dropped_total": sum(sum((r.get("dropped_by_code") or {}).values()) for r in results),
    }
    generated_at = now_iso()
    result = {
        "schema": 1,
        "kind": "pinax-benchmark",
        "tag": tag,
        "generated_at": generated_at,
        "environment": {
            "python": platform.python_version(),
            "system": platform.system(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "root": str(root),
        },
        "remote_roles": sorted(role for role in (environment.get("PINAX_REMOTE_ROLES") or "").split(",")
                               if role.strip()),
        "candidate": {"model_id": candidate_id,
                      "selection": candidate_detail.get("selection"),
                      "skipped": candidate_detail.get("skipped") or [],
                      "override": candidate_detail.get("override")},
        "judge": {"model_id": judge_id,
                  "selection": judge_detail.get("selection"),
                  "skipped": judge_detail.get("skipped") or [],
                  "override": judge_detail.get("override")},
        "self_review_count": summary["self_review"],
        "summary": summary,
        "scenarios": results,
    }
    if write:
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        base = f"benchmark-{stamp}" + (f"-{tag}" if tag else "")
        json_path = out_dir / (base + ".json")
        md_path = out_dir / (base + ".md")
        json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        md_path.write_text(_markdown(result), encoding="utf-8")
        result["outputs"] = {"json": str(json_path), "markdown": str(md_path)}
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m pinax.benchmark",
        description="Run the Pinax synthetic benchmark corpus (writes eval/results; never production stores).",
    )
    parser.add_argument("--root", default=None,
                        help="Pinax root (default: PINAX_HOME or the checkout containing this package)")
    parser.add_argument("--scenarios", default=None, help="scenario directory (default: <root>/eval/scenarios)")
    parser.add_argument("--out", default=None, help="output directory (default: <root>/eval/results)")
    parser.add_argument("--model", default=None, help="candidate model id (still subject to role/egress gates)")
    parser.add_argument("--judge", default=None, help="judge model id (evaluator role; same gates apply)")
    parser.add_argument("--tag", default=None, help="short label included in output file names")
    args = parser.parse_args(argv)
    root_value = args.root or os.environ.get("PINAX_HOME") or Path(__file__).resolve().parent.parent
    root = Path(root_value).expanduser().resolve()
    try:
        result = run_benchmark(
            root,
            scenarios_dir=Path(args.scenarios) if args.scenarios else None,
            out_dir=Path(args.out) if args.out else None,
            model_override=args.model, judge_override=args.judge, tag=args.tag,
        )
    except BenchmarkError as exc:
        print(f"benchmark: {exc}", file=sys.stderr)
        return 2
    summary = result["summary"]
    print(f"benchmark: {summary['scenarios']} scenario(s): "
          f"{summary['synthesised']} synthesised, {summary['partial']} partial, "
          f"{summary['facts-only']} facts-only, {summary['error']} error, "
          f"{summary['unavailable']} unavailable; {summary['judged']} judged, "
          f"{summary['self_review']} self-review")
    for label in ("json", "markdown"):
        path = (result.get("outputs") or {}).get(label)
        if path:
            print(f"{label}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
