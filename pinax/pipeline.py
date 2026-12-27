"""Stage planning and execution for a fieldbook case.

A case job runs on the model-slot worker: it plans stages from the agent
manifests, reuses unchanged stage runs by fingerprint, runs each stage with its
own bundle (stopping it after), then asks the curator for a grounded field
report. Every model stage leaves an agent report behind.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path

from .adapters import HANDLERS
from .harness import (
    FIELD_PROMPT, ModelCallError, chat_completion, field_synthesis, synthesise, trim_evidence,
)
from .skills import SkillError, read_skill, resolve_skill
from .util import collect_numbers, finite_number, now_iso, parse_time, text_numbers

REUSABLE_RUN_STATUSES = ("ok", "refused")


class PipelineCancelled(RuntimeError):
    pass


class BundleError(RuntimeError):
    pass


def _check_cancel(job) -> None:
    if getattr(job, "cancel_requested", False):
        raise PipelineCancelled("cancelled by user")


def plan_stages(case: dict, agents: dict[str, dict]) -> list[dict]:
    plan = []
    for agent_id, agent in sorted(agents.items()):
        stage = agent.get("stage")
        if not stage:
            continue
        matches = [item for item in case.get("items") or [] if item["kind"] in stage["accepts"]]
        if not matches:
            continue
        plan.append({
            "agent": agent_id,
            "stage": stage,
            "order": float(stage.get("order", 50)),
            "item_ids": [item["id"] for item in matches],
        })
    plan.sort(key=lambda p: (p["order"], p["agent"], p["stage"]["id"]))
    return plan


def _stage_key(app, case_id: str, agent: dict, stage: dict, items: list[dict]) -> str:
    payload = {
        "agent": agent["id"],
        "model": agent.get("model"),
        "stage": stage,
        "items": {item["id"]: app.cases.item_fingerprint(case_id, item) for item in items},
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _describe_item(item: dict) -> str:
    data = item.get("data") or {}
    parts = [f"{item.get('label')} ({item['kind']})"]
    if item.get("notes"):
        parts.append("notes: " + item["notes"])
    if data:
        parts.append("data: " + json.dumps(data, ensure_ascii=False)[:1800])
    if item.get("files"):
        parts.append("files: " + ", ".join(f"{f['name']} ({f['mime']}, {f['bytes']} bytes)"
                                           for f in item["files"]))
    return "; ".join(parts)


def _evidence_for_case(app, case: dict, runs: list[dict]) -> tuple[dict, dict]:
    evidence: dict[str, dict] = {}
    item_count = len(case.get("items") or [])
    kind_counts: dict[str, int] = {}
    for item in case.get("items") or []:
        kind_counts[item["kind"]] = kind_counts.get(item["kind"], 0) + 1
    stage_statuses = [f"{r['stage_name']}: {r['status']}" for r in runs]
    gaps = [r.get("error") or f"{r['stage_name']} failed" for r in runs if r["status"] == "failed"]
    intake_text = (
        f"Case {case['id']} ({case.get('title', '')}) contains {item_count} data point(s): "
        + ", ".join(f"{k} {v}" for k, v in sorted(kind_counts.items()))
        + ". Stage results: " + ("; ".join(stage_statuses) if stage_statuses else "none") + "."
        + (" Gaps: " + "; ".join(gaps) + "." if gaps else "")
    )
    intake_values = [float(item_count)] + [float(v) for v in kind_counts.values()]
    # Let the curator quote the case id or dates that appear in the intake prose.
    intake_values.extend(_numbers_in(intake_text))
    evidence["D:intake"] = {
        "id": "D:intake", "type": "derived", "agent": None, "label": "Case intake",
        "text": intake_text,
        "values": intake_values,
    }
    for item in case.get("items") or []:
        eid = f"I:{item['id']}"
        text = _describe_item(item)
        values = collect_numbers(item.get("data") or {})
        values.extend(_numbers_in(text))
        values.extend(float(f.get("bytes", 0)) for f in item.get("files") or [] if finite_number(f.get("bytes")))
        evidence[eid] = {
            "id": eid, "type": "item", "agent": None, "label": item.get("label") or item["kind"],
            "text": text, "kind": item["kind"], "values": values,
        }
    for run in runs:
        eid = f"S:{run['id']}"
        parts = []
        for finding in run.get("findings") or []:
            parts.append(f"{finding.get('title', '')}: {finding.get('text', '')}")
        if run.get("error"):
            parts.append("error: " + str(run["error"]))
        text = (f"{run['stage_name']} by {run['agent']} — {run['status']}. " + " | ".join(parts))[:5000]
        values = []
        for finding in run.get("findings") or []:
            values.extend(collect_numbers(finding.get("data") or {}))
            values.extend(_numbers_in(finding.get("text", "")))
        values.extend(_numbers_in(text))
        evidence[eid] = {
            "id": eid, "type": "stage", "agent": run["agent"], "label": run["stage_name"],
            "text": text, "status": run["status"], "run_id": run["id"], "values": values,
        }
    facts = {
        "case": {k: case.get(k) for k in ("id", "title", "grower", "site", "crop", "notes")},
        "item_count": item_count,
        "kind_counts": kind_counts,
        "stages": [{
            "stage": r["stage_name"], "agent": r["agent"], "status": r["status"], "run_id": r["id"],
        } for r in runs],
        "gaps": gaps,
    }
    return facts, evidence


def _numbers_in(text: str) -> list[float]:
    return [n for n, _pct, _tok, _d in text_numbers(str(text or ""))]


def _case_skills(app, plan: list[dict], job) -> list[str]:
    """Skill texts declared by the stage agents planned for this case.

    Deduplicated by resolved path in stage order. More than three distinct
    skills for one case are refused (with a log line) rather than crowding the
    field report's prompt.
    """
    ordered: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    for entry in plan:
        agent = (app.agents.get(entry["agent"]) if hasattr(app, "agents") else None) or {}
        ref = agent.get("skill")
        if not ref:
            continue
        try:
            path = resolve_skill(ref, getattr(app, "root", Path.cwd()))
        except SkillError as exc:
            job.log_line(f"skills: skipping {ref}: {exc}")
            continue
        if path in seen:
            continue
        seen.add(path)
        ordered.append((ref, path))
    if len(ordered) > 3:
        job.log_line(
            f"skills: refusing {len(ordered)} skills for this case "
            f"({', '.join(ref for ref, _path in ordered)}); the limit is 3"
        )
        return []
    texts: list[str] = []
    for ref, path in ordered:
        try:
            texts.append(read_skill(path))
        except OSError as exc:
            job.log_line(f"skills: skipping {ref}: {exc}")
    return texts


def _synthesis_key(app, case_id: str, items: list[dict], runs: list[dict], model_id: str,
                   skills: list[str] | None = None) -> str:
    payload = {
        "prompt": FIELD_PROMPT,
        "model": model_id,
        "skills": list(skills or []),
        "items": {item["id"]: app.cases.item_fingerprint(case_id, item) for item in items},
        "runs": [{"id": r["id"], "key": r.get("key"), "status": r["status"]} for r in runs],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _auto_report(app, agent_id: str, case_id: str, run: dict, job) -> str | None:
    outcome = {"ok": "ok", "refused": "refused", "partial": "partial", "failed": "failed"}.get(
        run["status"], "failed")
    metrics = {
        "latency_s": round(float(run.get("latency_s") or 0), 3),
        "findings": float(len(run.get("findings") or [])),
        "items": float(len(run.get("item_ids") or [])),
    }
    payload = {
        "schema": 1,
        "kind": "error" if run["status"] == "failed" else "run",
        "summary": (f"{run['stage_name']} on {case_id}: {run['status']} "
                    f"for {len(run.get('item_ids') or [])} item(s)")[:500],
        "run": case_id,
        "outcome": outcome,
        "metrics": metrics,
        "details": {"stage_id": run["stage_id"], "run_id": run["id"]},
    }
    if run["status"] == "failed":
        payload["errors"] = [{"code": "stage_failed", "message": (run.get("error") or "stage failed")[:500],
                              "count": 1}]
    try:
        report, _duplicate = app.reports.add(agent_id, payload)
        return report["id"]
    except Exception as exc:  # noqa: BLE001 - a reporting failure must not undo a stage result
        job.log_line(f"could not record report for {agent_id}: {exc}")
        return None


def run_case(app, job, case_id: str, force: bool = False) -> None:
    case = app.cases.get(case_id)
    items = list(case.get("items") or [])
    if not items:
        job.finish("failed", phase="error", error="this case has no data points yet")
        return
    case_revision = int(case.get("revision", 0))
    app.cases.set_status(case_id, "running")

    try:
        app.stop_all_readers()
        job.update(phase="collecting", message="Planning stages")
        plan = plan_stages(case, app.agents)
        skills = _case_skills(app, plan, job)
        previous = app.cases.runs(case_id)
        reusable = {}
        for run in previous:
            if run.get("status") in REUSABLE_RUN_STATUSES and run.get("key"):
                reusable[run["key"]] = run
        selected_runs: list[dict] = []
        stage_failed = False

        job.update(phase="stages", message=f"{len(plan)} stage(s) planned")
        for index, entry in enumerate(plan, start=1):
            _check_cancel(job)
            agent = app.agents[entry["agent"]]
            stage = entry["stage"]
            item_map = {item["id"]: item for item in items}
            stage_items = [item_map[i] for i in entry["item_ids"] if i in item_map]
            key = _stage_key(app, case_id, agent, stage, stage_items)
            if not force and key in reusable:
                run = reusable[key]
                selected_runs.append(run)
                job.log_line(f"Stage {index}/{len(plan)}: {stage['name']} unchanged — reused")
                continue

            job.update(message=f"Running {stage['name']}")
            job.log_line(f"Stage {index}/{len(plan)}: {stage['name']} ({agent['id']})")
            started_at = now_iso()
            t0 = time.time()
            handler = HANDLERS.get(stage["handler"])
            error = None
            result = {"status": "failed", "findings": [], "errors": []}
            try:
                if handler is None:
                    raise BundleError(f"unknown stage handler {stage['handler']!r}")
                _check_cancel(job)
                bundle = stage.get("bundle")
                if bundle:
                    app.start_bundle(bundle)
                try:
                    result = handler(app, agent, stage, case, stage_items)
                finally:
                    if bundle:
                        app.stop_bundle(bundle)
            except PipelineCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - a failed stage is recorded on the run
                error = str(exc) or type(exc).__name__
                job.log_line(f"  failed: {error}")
            latency = round(time.time() - t0, 3)
            status = result.get("status") if error is None else "failed"
            findings = result.get("findings") or []
            if error is None and result.get("errors"):
                run_errors = result["errors"]
                error_summary = "; ".join(f"{e.get('item_id', '?')}: {e.get('message', '')}" for e in run_errors)
                if status == "failed":
                    error = error_summary
            run = {
                "schema": 1,
                "id": "run-" + uuid.uuid4().hex[:12],
                "case_id": case_id,
                "stage_id": stage["id"],
                "stage_name": stage["name"],
                "agent": agent["id"],
                "handler": stage["handler"],
                "key": key,
                "item_ids": [item["id"] for item in stage_items],
                "status": status,
                "started_at": started_at,
                "finished_at": now_iso(),
                "latency_s": latency,
                "findings": findings,
                "errors": result.get("errors") or [],
                "error": error,
                "bundle": stage.get("bundle"),
                "model": agent.get("model"),
                "report_id": None,
            }
            run["report_id"] = _auto_report(app, agent["id"], case_id, run, job)
            app.cases.record_run(case_id, run)
            selected_runs.append(run)
            if status == "failed":
                stage_failed = True
            job.log_line(f"  {stage['name']}: {status} ({len(findings)} finding(s), {latency}s)")

        _check_cancel(job)
        # Re-read the case for synthesis after stage work.
        case = app.cases.get(case_id)
        items = list(case.get("items") or [])
        facts, evidence = _evidence_for_case(app, case, selected_runs)
        evidence = trim_evidence(evidence, priority=("S:", "D:"))
        model_id = app.curator_model_id
        model = app.models.get(model_id)
        synthesis_key = _synthesis_key(app, case_id, items, selected_runs, model_id,
                                        skills=skills)
        previous_report = app.cases.latest_report(case_id)
        if (not force and previous_report and previous_report.get("synthesis_key") == synthesis_key
                and (previous_report.get("synthesis") or {}).get("status") in ("synthesised", "partial")):
            job.log_line("Field report unchanged — reused")
            report = previous_report
            synthesis = previous_report.get("synthesis") or {}
        else:
            job.update(phase="synthesising", message="Writing the field report")
            job.log_line("Synthesis: field report")
            model_name = model.get("name") if model else None
            status = "facts-only"
            reason = None
            attempts = 0
            blocks = {}
            validation = None
            usage_out = None
            latency_s = None
            try:
                spec = app.start_bundle({"model": model_id, "role": "curator"})
                try:
                    api = spec["api"]
                    served = spec.get("served_as") or spec["name"]
                    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

                    def call(messages):
                        meta = {}
                        out = chat_completion(api, served, messages, spec.get("sampling"),
                                              api_key=os.environ.get(spec.get("api_key_env") or "PINAX_HARNESS_API_KEY"),
                                              metadata=meta)
                        reported = meta.get("usage") or {}
                        for token_key in total_usage:
                            total_usage[token_key] += int(reported.get(token_key, 0))
                        return out

                    started = time.monotonic()
                    result = synthesise(call, "field", evidence, facts, on_log=job.log_line,
                                        skills=skills)
                    latency_s = round(time.monotonic() - started, 3)
                    blocks = result["blocks"]
                    status = result["status"]
                    attempts = result["attempts"]
                    validation = result.get("validation")
                    if any(total_usage.values()):
                        usage_out = dict(total_usage)
                    if result["errors"]:
                        reason = "; ".join(str(e) for e in result["errors"][:3])[:500]
                finally:
                    app.stop_bundle({"model": model_id})
            except Exception as exc:  # noqa: BLE001 - missing/broken curator degrades honestly
                status = "facts-only"
                reason = str(exc)[:500]
                job.log_line(f"  curator unavailable: {reason}")
            synthesis = field_synthesis(blocks, model_name=model_name, model_id=model_id,
                                        status=status, reason=reason, attempts=attempts,
                                        validation=validation, usage=usage_out, latency_s=latency_s)
            report = {
                "schema": 1,
                "id": "report-" + uuid.uuid4().hex[:12],
                "case_id": case_id,
                "case_revision": case_revision,
                "generated_at": now_iso(),
                "synthesis_key": synthesis_key,
                "prompt": FIELD_PROMPT,
                "facts": facts,
                "evidence": evidence,
                "synthesis": synthesis,
            }
            app.cases.record_case_report(case_id, report)
            job.log_line(f"  field report: {status}")

        # The case may have gained a data point while this run was working.
        latest = app.cases.get(case_id)
        if int(latest.get("revision", 0)) != case_revision:
            app.cases.set_status(case_id, "needs_run")
            message = "Complete; new data was added during the run, so a rerun is needed"
        elif stage_failed or synthesis.get("status") == "facts-only":
            app.cases.set_status(case_id, "needs_attention")
            message = "Complete with gaps"
        else:
            app.cases.set_status(case_id, "complete")
            message = "Complete"
        job.finish("succeeded", phase="done", message=message)
    except PipelineCancelled:
        app.cases.set_status(case_id, "needs_run")
        job.finish("failed", phase="cancelled", error="cancelled by user")
    except Exception:
        current = app.cases.get(case_id)
        if current.get("status") == "running":
            app.cases.set_status(case_id, "needs_attention")
        raise
