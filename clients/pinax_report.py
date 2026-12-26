#!/usr/bin/env python3
"""Tiny stdlib client for Pinax agent reports.

Copy this file into any checkout that runs a small model; it has no
dependencies beyond Python 3.10+. Reports are JSON; the agent must already
have an ``agents/<id>/agent.json`` manifest in Pinax.

    python3 pinax_report.py --url http://127.0.0.1:8100 --agent augury-narrator \
        --kind eval --summary "eval200: 42% top-1" \
        --metric accuracy=0.42 --metric n=200 --outcome ok
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def submit(base_url: str, agent: str, *, kind: str, summary: str, schema: int = 1,
           report_id: str | None = None, outcome: str | None = None, run: str | None = None,
           metrics: dict | None = None, errors: list | None = None,
           feedback_on: list | None = None, details: dict | None = None,
           model: dict | None = None, timeout: float = 10.0) -> dict:
    payload = {"schema": schema, "kind": kind, "summary": summary}
    if report_id:
        payload["id"] = report_id
    if outcome:
        payload["outcome"] = outcome
    if run:
        payload["run"] = run
    if metrics:
        payload["metrics"] = metrics
    if errors:
        payload["errors"] = errors
    if feedback_on:
        payload["feedback_on"] = feedback_on
    if details:
        payload["details"] = details
    if model:
        payload["model"] = model
    url = base_url.rstrip("/") + "/api/agents/" + agent + "/reports"
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    last_error = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt == 0:
                time.sleep(0.5)
    raise RuntimeError(f"could not reach Pinax at {url}: {last_error}")


def _metric(value: str) -> tuple[str, float]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("metrics use name=value")
    name, raw = value.split("=", 1)
    try:
        return name, float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("metric values must be numbers") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Submit a structured report to Pinax")
    parser.add_argument("--url", default="http://127.0.0.1:8100", help="Pinax base URL")
    parser.add_argument("--agent", required=True)
    parser.add_argument("--kind", required=True, choices=["run", "eval", "error", "note"])
    parser.add_argument("--summary", required=True)
    parser.add_argument("--id")
    parser.add_argument("--outcome", choices=["ok", "partial", "failed", "refused"])
    parser.add_argument("--run")
    parser.add_argument("--metric", action="append", type=_metric, default=[])
    parser.add_argument("--metric-json", help="metrics as a JSON object")
    parser.add_argument("--details", help="details as a JSON object")
    parser.add_argument("--errors", help="errors as a JSON list")
    parser.add_argument("--feedback-on", action="append", default=[])
    args = parser.parse_args(argv)
    metrics = dict(args.metric)
    if args.metric_json:
        metrics.update(json.loads(args.metric_json))
    details = json.loads(args.details) if args.details else None
    errors = json.loads(args.errors) if args.errors else None
    try:
        result = submit(
            args.url, args.agent, kind=args.kind, summary=args.summary, report_id=args.id,
            outcome=args.outcome, run=args.run, metrics=metrics, errors=errors,
            feedback_on=args.feedback_on, details=details,
        )
    except urllib.error.HTTPError as exc:
        print(f"Pinax rejected the report ({exc.code}): {exc.read().decode('utf-8', 'replace')}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
