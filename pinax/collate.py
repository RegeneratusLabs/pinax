"""Deterministic collation of agent reports into facts and an evidence packet.

Everything numeric here is computed in Python. The curator model may only
describe these facts, citing their evidence ids.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from .util import collect_numbers, finite_number, now_iso, parse_time, text_numbers

MAX_EVIDENCE_REPORTS = 80


def _summary_values(text: str) -> list[float]:
    return [number for number, _pct, _tok, _d in text_numbers(text)]


def _fmt(value) -> str:
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def build_facts(reports: list[dict], agents: dict[str, dict], since: datetime, until: datetime,
                *, stale_hours: float | None = None, now: datetime | None = None) -> tuple[dict, dict]:
    if stale_hours is None:
        import os
        try:
            stale_hours = float(os.environ.get("PINAX_STALE_HOURS", "72"))
        except ValueError:
            stale_hours = 72.0
    now = now or datetime.now(timezone.utc)

    in_period = []
    for report in reports:
        received = parse_time(report.get("received_at"))
        if since <= received <= until:
            in_period.append(report)
    in_period.sort(key=lambda r: (r["received_at"], r["id"]))

    by_agent: dict[str, list[dict]] = defaultdict(list)
    for report in in_period:
        if report.get("agent") in agents:
            by_agent[report["agent"]].append(report)

    facts_agents: dict[str, dict] = {}
    evidence: dict[str, dict] = {}

    # Each raw report is evidence. Include only the newest slice if huge.
    report_evidence = in_period[-MAX_EVIDENCE_REPORTS:]
    for report in report_evidence:
        eid = f"R:{report['id']}"
        values = []
        values.extend(float(v) for v in (report.get("metrics") or {}).values() if finite_number(v))
        values.extend(float(e.get("count", 1)) for e in report.get("errors") or [])
        values.extend(_summary_values(report.get("summary", "")))
        evidence[eid] = {
            "id": eid,
            "type": "report",
            "agent": report["agent"],
            "label": f"Report {report['id']}",
            "text": f"{report['kind']} report from {report['agent']}"
                    + (f" ({report.get('outcome')})" if report.get("outcome") else "")
                    + f": {report.get('summary', '')}",
            "summary": report.get("summary", ""),
            "metrics": report.get("metrics") or {},
            "errors": report.get("errors") or [],
            "received_at": report.get("received_at"),
            "values": values,
        }

    for agent_id in sorted(agents):
        agent = agents[agent_id]
        reports_for_agent = by_agent.get(agent_id, [])
        kinds = Counter(r["kind"] for r in reports_for_agent)
        outcomes = Counter(r.get("outcome", "unspecified") for r in reports_for_agent)
        last_report_at = reports_for_agent[-1]["received_at"] if reports_for_agent else None
        last_dt = parse_time(last_report_at) if last_report_at else None
        stale = last_dt is None or (now - last_dt) > timedelta(hours=stale_hours)

        metrics_out: dict[str, dict] = {}
        metric_names = set()
        for report in reports_for_agent:
            metric_names.update((report.get("metrics") or {}).keys())
        for name in sorted(metric_names):
            values: list[float] = []
            for report in reports_for_agent:
                value = (report.get("metrics") or {}).get(name)
                if finite_number(value):
                    values.append(float(value))
            if not values:
                continue
            declared = (agent.get("metrics") or {}).get(name) or {}
            direction = declared.get("direction")
            latest = values[-1]
            previous = values[-2] if len(values) >= 2 else None
            change = (latest - previous) if previous is not None else None
            trend = None
            assessment = None
            if change is not None:
                trend = "up" if change > 0 else ("down" if change < 0 else "flat")
                if direction == "up":
                    assessment = {"up": "improved", "down": "worse", "flat": "flat"}[trend]
                elif direction == "down":
                    assessment = {"up": "worse", "down": "improved", "flat": "flat"}[trend]
            metrics_out[name] = {
                "latest": latest,
                "previous": previous,
                "change": change,
                "trend": trend,
                "assessment": assessment,
                "mean": sum(values) / len(values),
                "min": min(values),
                "max": max(values),
                "n": len(values),
                "unit": declared.get("unit"),
                "direction": direction,
            }

        error_counts: dict[str, int] = defaultdict(int)
        latest_error_message: dict[str, str] = {}
        for report in reports_for_agent:
            for error in report.get("errors") or []:
                code = error.get("code", "unknown")
                error_counts[code] += int(error.get("count", 1))
                if error.get("message"):
                    latest_error_message[code] = error["message"]
        errors_out = [
            {"code": code, "count": count, "last_message": latest_error_message.get(code, "")}
            for code, count in sorted(error_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

        feedback_out: dict[str, int] = defaultdict(int)
        for report in reports_for_agent:
            for fb_id in report.get("feedback_on") or []:
                feedback_out[fb_id] += 1

        facts_agents[agent_id] = {
            "name": agent.get("name"),
            "model": agent.get("model"),
            "reports": len(reports_for_agent),
            "by_kind": dict(kinds),
            "by_outcome": dict(outcomes),
            "last_report_at": last_report_at,
            "stale": stale,
            "metrics": metrics_out,
            "errors": errors_out,
            "feedback_followups": dict(feedback_out),
        }

        # Evidence records for the computed facts, written as sentences the
        # curator can quote alongside the numbers they contain.
        values: list[float] = [float(len(reports_for_agent))]
        kinds_text = ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) or "none"
        summary_text = (
            f"{agent_id}: {len(reports_for_agent)} report(s) in the period ({kinds_text}); "
            f"{'stale' if stale else 'fresh'}"
            + (f"; last report {last_report_at}" if last_report_at else "; never reported")
        )
        values.extend(float(v) for v in kinds.values())
        values.extend(_summary_values(summary_text))
        evidence[f"F:{agent_id}:summary"] = {
            "id": f"F:{agent_id}:summary", "type": "fact", "agent": agent_id,
            "label": f"{agent_id} report summary", "text": summary_text, "values": values,
        }

        for name, m in metrics_out.items():
            unit = f" {m['unit']}" if m.get("unit") else ""
            parts = [
                f"{agent_id} metric {name}{unit}: latest {_fmt(m['latest'])}",
                f"mean {_fmt(round(m['mean'], 6))}",
                f"min {_fmt(m['min'])}",
                f"max {_fmt(m['max'])}",
                f"over {m['n']} value(s)",
            ]
            if m["previous"] is not None:
                parts.append(f"previous {_fmt(m['previous'])}")
                parts.append(f"change {_fmt(round(m['change'], 6))} ({m['trend']})")
                if m["assessment"]:
                    parts.append(f"direction declared {m['direction']}, so this is {m['assessment']}")
            ev_values = [m["latest"], m["mean"], m["min"], m["max"], float(m["n"])]
            if m["previous"] is not None:
                ev_values.extend([m["previous"], m["change"]])
            text = "; ".join(parts)
            # Values quoted in prose may be rounded; expose rounded numbers too.
            ev_values.extend(_summary_values(text))
            evidence[f"F:{agent_id}:metric:{name}"] = {
                "id": f"F:{agent_id}:metric:{name}", "type": "fact", "agent": agent_id,
                "label": f"{agent_id} metric {name}", "text": text, "values": ev_values,
            }

        if errors_out:
            text = f"{agent_id} errors: " + "; ".join(f"{e['code']} x{e['count']}" for e in errors_out[:8])
            ev_values = [float(e["count"]) for e in errors_out]
            evidence[f"F:{agent_id}:errors"] = {
                "id": f"F:{agent_id}:errors", "type": "fact", "agent": agent_id,
                "label": f"{agent_id} errors", "text": text, "values": ev_values,
            }

        if feedback_out:
            text = f"{agent_id} referenced earlier feedback in {sum(feedback_out.values())} report(s): " + \
                   ", ".join(f"{k} x{v}" for k, v in feedback_out.items())
            evidence[f"F:{agent_id}:feedback"] = {
                "id": f"F:{agent_id}:feedback", "type": "fact", "agent": agent_id,
                "label": f"{agent_id} feedback follow-up", "text": text,
                "values": [float(sum(feedback_out.values()))] + [float(v) for v in feedback_out.values()],
            }

    # Cross-agent facts.
    shared: dict[str, dict[str, int]] = defaultdict(dict)
    for agent_id, info in facts_agents.items():
        for error in info["errors"]:
            shared[error["code"]][agent_id] = error["count"]
    shared_errors = {code: agents_map for code, agents_map in shared.items() if len(agents_map) > 1}
    stale_agents = [agent_id for agent_id, info in facts_agents.items() if info["stale"]]
    total_reports = sum(info["reports"] for info in facts_agents.values())
    total_feedback = sum(sum(info["feedback_followups"].values()) for info in facts_agents.values())
    cross_text = (
        f"Across {len(agents)} registered agent(s): {total_reports} report(s) in the period; "
        f"{len(stale_agents)} stale agent(s)"
        + (f" ({', '.join(stale_agents)})" if stale_agents else "")
        + (f"; shared error codes: {', '.join(sorted(shared_errors))}" if shared_errors else "; no shared error codes")
        + f"; {total_feedback} report(s) referenced earlier feedback"
    )
    evidence["F:cross_agent"] = {
        "id": "F:cross_agent", "type": "fact", "agent": None, "label": "Cross-agent summary",
        "text": cross_text,
        "values": [float(total_reports), float(len(stale_agents)), float(total_feedback)],
    }
    facts = {
        "period": {"since": since.isoformat().replace("+00:00", "Z"),
                   "until": until.isoformat().replace("+00:00", "Z")},
        "agents": facts_agents,
        "cross_agent": {
            "total_reports": total_reports,
            "stale_agents": stale_agents,
            "shared_errors": shared_errors,
            "total_feedback_followups": total_feedback,
        },
    }
    return facts, evidence
