"""Build a fleet briefing: deterministic facts, then optional curator synthesis."""
from __future__ import annotations

import os
import time
from datetime import timedelta

from .briefings import assign_feedback_ids, new_briefing
from .collate import build_facts
from .harness import (
    BRIEFING_PROMPT, ModelCallError, briefing_synthesis, chat_completion, synthesise, trim_evidence,
)
from .util import now_iso, parse_time


class BriefingCancelled(RuntimeError):
    """The user cancelled the queued/running briefing job."""


def _check_cancel(job) -> None:
    if getattr(job, "cancel_requested", False):
        raise BriefingCancelled("cancelled by user")


def run_briefing(app, job, *, agent_ids: list[str] | None = None,
                 since: str | None = None, until: str | None = None) -> None:
    try:
        _run_briefing(app, job, agent_ids=agent_ids, since=since, until=until)
    except BriefingCancelled:
        job.finish("failed", phase="cancelled", error="cancelled by user")


def _run_briefing(app, job, *, agent_ids: list[str] | None = None,
                  since: str | None = None, until: str | None = None) -> None:
    _check_cancel(job)
    agent_ids = sorted(set(agent_ids)) if agent_ids else sorted(app.agents)
    agents = {aid: app.agents[aid] for aid in agent_ids if aid in app.agents}
    until_dt = parse_time(until) if until else parse_time(now_iso())
    since_dt = parse_time(since) if since else until_dt - timedelta(days=7)
    job.update(phase="collecting", message="Collating reports")
    app.stop_all_readers()
    _check_cancel(job)
    reports = app.reports.all()
    facts, evidence = build_facts(reports, agents, since_dt, until_dt)
    evidence = trim_evidence(evidence, priority=("F:",))
    briefing_id = app.briefings.new_id()
    in_period = sum(info["reports"] for info in facts["agents"].values())
    model_id = app.curator_model_id
    model = app.models.get(model_id)
    model_name = model.get("name") if model else None
    blocks: dict = {}
    validation = None
    usage_out = None
    latency_s = None
    status = "empty"
    reason = None
    attempts = 0

    if in_period == 0:
        reason = "no reports in this period"
        job.log_line("No reports in period — nothing to synthesise")
    else:
        _check_cancel(job)
        job.update(phase="synthesising", message="Writing the briefing")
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

                _check_cancel(job)
                started = time.monotonic()
                result = synthesise(call, "briefing", evidence, facts, set(agent_ids), on_log=job.log_line)
                latency_s = round(time.monotonic() - started, 3)
                _check_cancel(job)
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
        except BriefingCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - facts-only is a valid briefing
            status = "facts-only"
            reason = str(exc)[:500]
            job.log_line(f"Curator unavailable: {reason}")

    _check_cancel(job)
    feedback = assign_feedback_ids(briefing_id, blocks.get("feedback") or []) if blocks else []
    synthesis = briefing_synthesis(blocks, model_name=model_name, model_id=model_id,
                                   status=status, reason=reason, attempts=attempts,
                                   validation=validation, usage=usage_out, latency_s=latency_s)
    briefing = new_briefing(
        briefing_id=briefing_id,
        period={"since": facts["period"]["since"], "until": facts["period"]["until"]},
        agent_ids=agent_ids,
        facts=facts,
        evidence=evidence,
        synthesis=synthesis,
        feedback=feedback,
    )
    app.briefings.save(briefing)
    job.log_line(f"Briefing {briefing_id}: {status}")
    job.finish("succeeded", phase="done", message=f"Briefing ready ({status})")
