"""Structured reports from small models: validation, idempotent storage, queries."""
from __future__ import annotations

import re
import threading
import uuid
from pathlib import Path

from .util import (
    atomic_write_json, check_json_limits, finite_number, json_size, now_iso, parse_time, read_json,
)

REPORT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
METRIC_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
KINDS = ("run", "eval", "error", "note")
OUTCOMES = ("ok", "partial", "failed", "refused")
TOP_LEVEL = {
    "schema", "id", "kind", "summary", "at", "run", "outcome", "metrics",
    "errors", "feedback_on", "details", "model", "agent",
}
MAX_REPORT_BYTES = 64 * 1024


class ReportError(ValueError):
    """A report is malformed."""


class ReportConflict(ReportError):
    """The same report id was resubmitted with different content."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise ReportError(message)


def validate_report(agent: str, payload: dict) -> dict:
    _need(isinstance(payload, dict), "report must be a JSON object")
    unknown = set(payload) - TOP_LEVEL
    _need(not unknown, "unknown field(s): " + ", ".join(sorted(unknown)))
    _need(payload.get("schema") == 1, "schema must be 1")
    _need(payload.get("kind") in KINDS, "kind must be one of " + ", ".join(KINDS))
    summary = payload.get("summary")
    _need(isinstance(summary, str) and 1 <= len(summary.strip()) <= 500,
          "summary must be 1-500 characters")

    report_id = payload.get("id")
    if report_id is None:
        report_id = "r-" + uuid.uuid4().hex[:12]
    _need(isinstance(report_id, str) and bool(REPORT_ID_RE.match(report_id)),
          "id must be lower-case letters, digits and hyphens (max 64)")

    at = payload.get("at")
    if at is not None:
        try:
            parse_time(at)
        except (ValueError, TypeError):
            raise ReportError("at must be an ISO-8601 timestamp")

    run = payload.get("run")
    if run is not None:
        _need(isinstance(run, str) and 0 < len(run) <= 128, "run must be a string of 1-128 characters")

    outcome = payload.get("outcome")
    if outcome is not None:
        _need(outcome in OUTCOMES, "outcome must be one of " + ", ".join(OUTCOMES))

    metrics = payload.get("metrics", {})
    _need(isinstance(metrics, dict), "metrics must be an object")
    _need(len(metrics) <= 32, "metrics may contain at most 32 entries")
    clean_metrics = {}
    for key, value in metrics.items():
        _need(isinstance(key, str) and bool(METRIC_RE.match(key)),
              "metric names use lower-case letters, digits, underscore or hyphen")
        _need(finite_number(value), f"metric {key!r} must be a finite number")
        clean_metrics[key] = value

    errors = payload.get("errors", [])
    _need(isinstance(errors, list) and len(errors) <= 20, "errors must be a list of at most 20 entries")
    clean_errors = []
    for i, error in enumerate(errors):
        w = f"errors[{i}]"
        _need(isinstance(error, dict), f"{w} must be an object")
        _need(set(error) <= {"code", "message", "count"}, f"{w} has unknown fields")
        code = error.get("code")
        _need(isinstance(code, str) and 1 <= len(code) <= 80, f"{w}.code is required (max 80 chars)")
        message = error.get("message", "")
        _need(isinstance(message, str) and len(message) <= 500, f"{w}.message must be a string (max 500)")
        count = error.get("count", 1)
        _need(isinstance(count, int) and not isinstance(count, bool) and count > 0,
              f"{w}.count must be a positive integer")
        clean_errors.append({"code": code, "message": message, "count": count})

    feedback_on = payload.get("feedback_on", [])
    _need(isinstance(feedback_on, list) and len(feedback_on) <= 32
          and all(isinstance(x, str) and 0 < len(x) <= 128 for x in feedback_on),
          "feedback_on must be a list of at most 32 feedback ids")

    details = payload.get("details", {})
    _need(isinstance(details, dict), "details must be an object")
    try:
        check_json_limits(details, 16 * 1024, 8, "details")
    except ValueError as exc:
        raise ReportError(str(exc)) from exc

    model = payload.get("model")
    if model is not None:
        _need(isinstance(model, dict), "model must be an object")
        for key in ("version", "quantization", "runtime"):
            if model.get(key) is not None:
                _need(isinstance(model[key], str) and len(model[key]) <= 120,
                      f"model.{key} must be a string (max 120)")

    clean = {
        "schema": 1,
        "id": report_id,
        "agent": agent,
        "kind": payload["kind"],
        "summary": summary.strip(),
    }
    if at is not None:
        clean["at"] = at
    if run is not None:
        clean["run"] = run
    if outcome is not None:
        clean["outcome"] = outcome
    if clean_metrics:
        clean["metrics"] = clean_metrics
    if clean_errors:
        clean["errors"] = clean_errors
    if feedback_on:
        clean["feedback_on"] = feedback_on
    if details:
        clean["details"] = details
    if model:
        clean["model"] = {k: v for k, v in model.items() if isinstance(v, str)}
    if json_size(clean) > MAX_REPORT_BYTES:
        raise ReportError(f"report is larger than {MAX_REPORT_BYTES // 1024} KiB")
    return clean


def _canonical(report: dict) -> dict:
    return {k: v for k, v in report.items() if k != "received_at"}


class ReportStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.dir = self.root / "data" / "reports"
        self._lock = threading.RLock()
        self._reports: dict[str, dict] = {}
        self.warnings: list[str] = []
        self._load()

    def _load(self) -> None:
        if not self.dir.is_dir():
            return
        for path in sorted(self.dir.glob("*/*.json")):
            try:
                report = read_json(path)
                _need(isinstance(report, dict), "not an object")
                _need(isinstance(report.get("agent"), str), "missing agent")
                _need(isinstance(report.get("received_at"), str), "missing received_at")
                parse_time(report["received_at"])
                payload = {k: v for k, v in report.items() if k not in ("received_at", "agent")}
                validated = validate_report(report["agent"], payload)
                validated["received_at"] = report["received_at"]
                self._reports[validated["id"]] = validated
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the hub
                self.warnings.append(f"{path}: {exc}")

    def add(self, agent: str, payload: dict) -> tuple[dict, bool]:
        report = validate_report(agent, payload)
        with self._lock:
            existing = self._reports.get(report["id"])
            if existing is not None:
                if _canonical(existing) == _canonical(report):
                    return dict(existing), True
                raise ReportConflict(f"report id {report['id']!r} already exists with different content")
            report["received_at"] = now_iso()
            path = self.dir / agent / f"{report['id']}.json"
            atomic_write_json(path, report)
            self._reports[report["id"]] = report
            return dict(report), False

    def get(self, report_id: str) -> dict | None:
        with self._lock:
            report = self._reports.get(report_id)
            return dict(report) if report else None

    def list(self, agent: str | None = None, kind: str | None = None,
             since: str | None = None, until: str | None = None, limit: int = 100) -> list[dict]:
        since_dt = parse_time(since) if since else None
        until_dt = parse_time(until) if until else None
        with self._lock:
            reports = [dict(r) for r in self._reports.values() if r["agent"] == agent or agent is None]
        out = []
        for report in reports:
            if kind and report["kind"] != kind:
                continue
            received = parse_time(report["received_at"])
            if since_dt and received < since_dt:
                continue
            if until_dt and received > until_dt:
                continue
            out.append(report)
        out.sort(key=lambda r: (r["received_at"], r["id"]), reverse=True)
        return out[:limit]

    def all(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._reports.values()]

    def count(self) -> int:
        with self._lock:
            return len(self._reports)
