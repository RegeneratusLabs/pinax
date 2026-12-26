"""Evaluate a briefing or field report: deterministic metrics + optional model review."""
from __future__ import annotations

import os
import time

from .evaluations import (
    EvaluationError, build_review_messages, validate_model_review,
)
from .harness import chat_completion, extract_json
from .util import collect_numbers, finite_number, now_iso, text_numbers


class EvaluationCancelled(RuntimeError):
    """The user cancelled the evaluation job."""


def _check_cancel(job) -> None:
    if getattr(job, "cancel_requested", False):
        raise EvaluationCancelled("cancelled by user")


def target_blocks(kind: str, artifact: dict) -> dict:
    """The target's validated generated blocks, in the evaluator's view."""
    syn = artifact.get("synthesis") or {}
    if kind == "briefing":
        return {
            "summary": syn.get("summary"),
            "observations": syn.get("observations") or [],
            "feedback": artifact.get("feedback") or syn.get("feedback") or [],
        }
    return {
        "summary": syn.get("summary"),
        "findings": syn.get("findings") or [],
        "actions": syn.get("actions") or [],
        "open_questions": syn.get("open_questions") or [],
    }


def has_kept_blocks(kind: str, blocks: dict) -> bool:
    if blocks.get("summary"):
        return True
    keys = ("observations", "feedback") if kind == "briefing" else ("findings", "actions", "open_questions")
    return any(blocks.get(key) for key in keys)


def kept_counts(kind: str, blocks: dict) -> dict:
    counts = {"summary": 0, "observations": 0, "feedback": 0,
              "findings": 0, "actions": 0, "open_questions": 0}
    if blocks.get("summary"):
        counts["summary"] = 1
    for key in ("observations", "feedback", "findings", "actions", "open_questions"):
        counts[key] = len(blocks.get(key) or [])
    return counts


def deterministic_block(kind: str, blocks: dict, synthesis: dict) -> dict:
    validation = synthesis.get("validation") or {}
    dropped_raw = validation.get("dropped_by_code") or {}
    dropped = {}
    if isinstance(dropped_raw, dict):
        for code, count in dropped_raw.items():
            if isinstance(code, str) and isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                dropped[code] = count
    usage_raw = synthesis.get("usage") or {}
    usage = {
        "prompt_tokens": int(usage_raw.get("prompt_tokens") or 0)
        if finite_number(usage_raw.get("prompt_tokens")) else 0,
        "completion_tokens": int(usage_raw.get("completion_tokens") or 0)
        if finite_number(usage_raw.get("completion_tokens")) else 0,
    }
    latency = synthesis.get("latency_s")
    raw_status = synthesis.get("status")
    artifact_status = raw_status if raw_status in ("synthesised", "partial") else "facts-only"
    return {
        "artifact_status": artifact_status,
        "attempts": int(synthesis.get("attempts") or 0),
        "kept_blocks": kept_counts(kind, blocks),
        "dropped_by_code": dropped,
        "latency_s": round(float(latency), 3) if finite_number(latency) else 0.0,
        "usage": usage,
    }


def extra_values_for(blocks: dict, deterministic: dict) -> list[float]:
    """Numbers the evaluator may quote because the target itself produced them."""
    extra: list[float] = []

    def walk_text(value) -> None:
        if isinstance(value, str):
            extra.extend(number for number, _pct, _tok, _dec in text_numbers(value))
        elif isinstance(value, dict):
            for key, item in value.items():
                if key == "evidence":
                    continue
                walk_text(item)
        elif isinstance(value, list):
            for item in value:
                walk_text(item)

    walk_text(blocks)
    extra.extend(float(v) for v in collect_numbers(deterministic) if finite_number(v))
    return extra


def _resolve_target(app, target: dict) -> tuple[str, dict, dict]:
    if target["type"] == "briefing":
        artifact = app.briefings.get(target["id"])
        if artifact is None:
            raise EvaluationError(f"no briefing called {target['id']!r}")
        return "briefing", artifact, target
    artifact = app.cases.get_report(target["case_id"], target["report_id"])
    if artifact is None:
        raise EvaluationError(f"report {target['report_id']!r} is not stored for case {target['case_id']!r}")
    return "field", artifact, target


def _save(evaluation: dict, app) -> None:
    app.evaluations.save(evaluation)


def _build_evaluation(app, target: dict, *, status: str, deterministic: dict, evaluator: dict | None,
                      review: dict | None, reason: str | None) -> dict:
    return {
        "schema": 1,
        "id": app.evaluations.new_id(),
        "target": target,
        "status": status,
        "created_at": now_iso(),
        "deterministic": deterministic,
        "evaluator": evaluator,
        "model_review": review,
        "reason": reason,
    }


def run_evaluation(app, job, target: dict) -> None:
    """Run one evaluation job. The caller has already validated the target."""
    kind = None
    artifact = None
    blocks = {}
    deterministic = {}
    evaluator = None
    selected = None
    selected_model_id = None
    try:
        kind, artifact, target = _resolve_target(app, target)
        blocks = target_blocks(kind, artifact)
        synthesis = artifact.get("synthesis") or {}
        deterministic = deterministic_block(kind, blocks, synthesis)
        selected = app.selection_for_role("evaluator")
        selected_model_id = selected.get("model_id")
        model = app.models.get(selected_model_id) if selected_model_id else None
        if model is not None:
            evaluator = {
                "model_id": selected_model_id,
                "name": model.get("name") or selected_model_id,
                "provider": "openai-compatible" if model.get("provider") is not None else "managed",
                "same_as_target_model": selected_model_id == synthesis.get("model_id"),
            }
        selected_reason = selected.get("selection") or "no evaluator model selected"
        job.update(phase="evaluating", message="Evaluating target")

        if synthesis.get("status") == "empty":
            reason = "briefing has no reports in the period; deterministic-only"
            evaluation = _build_evaluation(app, target, status="deterministic-only",
                                           deterministic=deterministic, evaluator=evaluator,
                                           review=None, reason=reason)
            _save(evaluation, app)
            job.finish("succeeded", phase="done", message="Evaluation complete (deterministic-only)")
            return
        if synthesis.get("status") == "facts-only" or not has_kept_blocks(kind, blocks):
            reason = "target artifact is facts-only; no model review"
            evaluation = _build_evaluation(app, target, status="deterministic-only",
                                           deterministic=deterministic, evaluator=evaluator,
                                           review=None, reason=reason)
            _save(evaluation, app)
            job.finish("succeeded", phase="done", message="Evaluation complete (deterministic-only)")
            return
        if model is None or not selected_model_id:
            reason = f"no evaluator model available: {selected_reason}"
            evaluation = _build_evaluation(app, target, status="deterministic-only",
                                           deterministic=deterministic, evaluator=None,
                                           review=None, reason=reason[:500])
            _save(evaluation, app)
            job.finish("succeeded", phase="done", message="Evaluation complete (deterministic-only)")
            return

        _check_cancel(job)
        extra = extra_values_for(blocks, deterministic)
        messages = build_review_messages(kind, artifact.get("evidence") or {}, blocks,
                                         deterministic, facts=artifact.get("facts"))
        reason = None
        review = None
        status = "deterministic-only"
        failure = None
        started = time.monotonic()
        try:
            spec = app.start_bundle({"model": selected_model_id, "role": "evaluator"})
            try:
                _check_cancel(job)
                api = spec["api"]
                served = spec.get("served_as") or spec["name"]
                api_key_env = spec.get("api_key_env") or "PINAX_HARNESS_API_KEY"

                def call(msgs):
                    meta: dict = {}
                    text = chat_completion(api, served, msgs, spec.get("sampling"),
                                           api_key=os.environ.get(api_key_env), metadata=meta)
                    return text

                _check_cancel(job)
                raw = call(messages)
                _check_cancel(job)
            finally:
                app.stop_bundle({"model": selected_model_id})
        except EvaluationCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - runtime model errors are honest deterministic-only
            failure = f"evaluator unavailable: {str(exc)[:400]}"
        if failure is None:
            try:
                parsed = extract_json(raw)
                outcome = validate_model_review(parsed, artifact.get("evidence") or {}, extra_values=extra)
            except Exception as exc:  # noqa: BLE001 - malformed output is a validation failure
                outcome = {"review": None, "valid": False,
                           "errors": [f"output was not valid JSON: {exc}"], "dropped": {"total": 1}}
            if outcome.get("valid") and outcome.get("review") is not None:
                review = outcome["review"]
                dropped = outcome.get("dropped") or {}
                drop_total = sum(v for k, v in dropped.items()
                                 if k in ("safety", "issues", "strengths") and isinstance(v, int))
                errors = outcome.get("errors") or []
                if drop_total or errors:
                    status = "partial"
                    reason = "dropped invalid evaluator block(s): " + "; ".join(
                        str(e) for e in errors[:4])[:400]
                else:
                    status = "complete"
            else:
                errors = outcome.get("errors") or []
                msg = "; ".join(str(e) for e in errors[:4]) or "evaluator returned no valid review"
                status = "deterministic-only"
                review = None
                reason = ("evaluator review rejected: " + msg)[:500]
        if failure is not None and status == "deterministic-only":
            reason = failure
        evaluation = _build_evaluation(app, target, status=status, deterministic=deterministic,
                                       evaluator=evaluator, review=review,
                                       reason=(reason[:500] if reason else None))
        _save(evaluation, app)
        elapsed = round(time.monotonic() - started, 3)
        job.log_line(f"Evaluation {evaluation['id']}: {status} in {elapsed}s")
        job.finish("succeeded", phase="done", message=f"Evaluation complete ({status})")
    except EvaluationCancelled:
        if kind is not None and artifact is not None:
            try:
                evaluation = _build_evaluation(
                    app, target, status="deterministic-only", deterministic=deterministic,
                    evaluator=evaluator, review=None, reason="cancelled by user")
                _save(evaluation, app)
            except Exception:  # noqa: BLE001 - a cancellation must still finish the job
                pass
        job.finish("failed", phase="cancelled", error="cancelled by user")
    except EvaluationError as exc:
        job.finish("failed", phase="error", error=str(exc)[:500] or "evaluation target not available")
    except Exception as exc:  # noqa: BLE001 - unexpected failure is reported, never a fake review
        job.finish("failed", phase="error", error=str(exc)[:500] or type(exc).__name__)
