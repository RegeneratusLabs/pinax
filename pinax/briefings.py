"""Immutable briefings and per-agent feedback lookup."""
from __future__ import annotations

import threading
import uuid
from pathlib import Path

from .util import atomic_write_json, now_iso, read_json


class BriefingStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.dir = self.root / "data" / "briefings"
        self._lock = threading.RLock()
        self._briefings: dict[str, dict] = {}
        self.warnings: list[str] = []
        if self.dir.is_dir():
            for path in sorted(self.dir.glob("*.json")):
                try:
                    briefing = read_json(path)
                    if not isinstance(briefing, dict) or not isinstance(briefing.get("id"), str):
                        raise ValueError("not a briefing")
                    self._briefings[briefing["id"]] = briefing
                except Exception as exc:  # noqa: BLE001 - skip corrupt file, keep serving
                    self.warnings.append(f"{path}: {exc}")

    def new_id(self) -> str:
        return "brief-" + uuid.uuid4().hex[:12]

    def save(self, briefing: dict) -> None:
        with self._lock:
            atomic_write_json(self.dir / f"{briefing['id']}.json", briefing)
            self._briefings[briefing["id"]] = briefing

    def get(self, briefing_id: str) -> dict | None:
        with self._lock:
            value = self._briefings.get(briefing_id)
            return dict(value) if value else None

    def list(self, limit: int = 50) -> list[dict]:
        with self._lock:
            items = list(self._briefings.values())
        items.sort(key=lambda b: b.get("generated_at", ""), reverse=True)
        return [dict(b) for b in items[:limit]]

    def feedback_for(self, agent_id: str, limit: int = 50) -> list[dict]:
        out = []
        with self._lock:
            briefings = sorted(self._briefings.values(), key=lambda b: b.get("generated_at", ""), reverse=True)
        for briefing in briefings:
            for item in briefing.get("feedback") or []:
                if item.get("agent") == agent_id:
                    out.append({**item, "briefing_id": briefing["id"], "generated_at": briefing.get("generated_at")})
                    if len(out) >= limit:
                        return out
        return out


def assign_feedback_ids(briefing_id: str, feedback_blocks: list[dict]) -> list[dict]:
    short = briefing_id.replace("brief-", "")[:8]
    out = []
    for i, block in enumerate(feedback_blocks, start=1):
        out.append({
            "id": f"fb-{short}-{i:02d}",
            "agent": block["agent"],
            "text": block["text"],
            "evidence": block["evidence"],
            "confidence": block.get("confidence"),
        })
    return out


def new_briefing(*, briefing_id: str, period: dict, agent_ids: list[str], facts: dict, evidence: dict,
                 synthesis: dict, feedback: list[dict]) -> dict:
    return {
        "schema": 1,
        "id": briefing_id,
        "generated_at": now_iso(),
        "period": period,
        "agents": agent_ids,
        "facts": facts,
        "evidence": evidence,
        "synthesis": synthesis,
        "feedback": feedback,
    }


def feedback_only_synthesis(status: str, reason: str | None, *, model_name: str | None = None,
                            model_id: str | None = None, prompt: str = "curator-v1",
                            attempts: int = 0) -> dict:
    return {
        "status": status,
        "model": model_name,
        "model_id": model_id,
        "prompt": prompt,
        "reason": reason,
        "attempts": attempts,
        "summary": None,
        "observations": [],
    }
