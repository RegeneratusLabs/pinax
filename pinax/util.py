"""Small validation and storage helpers shared by reports, cases and briefings."""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(value) -> datetime:
    """Parse an ISO-8601 timestamp; naive values are treated as UTC."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp must be a non-empty string")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def finite_number(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def json_size(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def check_json_limits(obj, max_bytes: int, max_depth: int, where: str) -> None:
    if json_size(obj) > max_bytes:
        raise ValueError(f"{where} is too large (limit {max_bytes} bytes)")
    def walk(value, depth):
        if depth > max_depth:
            raise ValueError(f"{where} nests too deeply (limit {max_depth})")
        if isinstance(value, dict):
            if len(value) > 200:
                raise ValueError(f"{where} has too many keys")
            for key, item in value.items():
                if not isinstance(key, str) or len(key) > 80:
                    raise ValueError(f"{where} has an invalid key")
                walk(item, depth + 1)
        elif isinstance(value, list):
            if len(value) > 200:
                raise ValueError(f"{where} has too many entries")
            for item in value:
                walk(item, depth + 1)
        elif isinstance(value, str):
            if len(value) > 4000:
                raise ValueError(f"{where} has a string longer than 4000 characters")
        elif value is not None and not isinstance(value, (bool, int, float)):
            raise ValueError(f"{where} contains a non-JSON value")
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{where} contains a non-finite number")
    walk(obj, 1)


def atomic_write_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=False).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


SKIP_NUMBER_KEYS = {
    "id", "case_id", "run_id", "report_id", "agent", "received_at", "created_at",
    "updated_at", "captured_at", "added_at", "started_at", "finished_at", "at",
    "key", "sha256", "schema", "prompt", "version", "model", "report", "job_id",
}


def collect_numbers(obj, _key: str | None = None) -> list[float]:
    """Numeric values that generated prose may legitimately quote from evidence."""
    if _key in SKIP_NUMBER_KEYS:
        return []
    if isinstance(obj, bool):
        return []
    if isinstance(obj, (int, float)):
        return [float(obj)] if math.isfinite(float(obj)) else []
    if isinstance(obj, dict):
        out: list[float] = []
        for key, value in obj.items():
            out.extend(collect_numbers(value, key))
        return out
    if isinstance(obj, list):
        out = []
        for value in obj:
            out.extend(collect_numbers(value, _key))
        return out
    return []


_NUMBER_RE = re.compile(r"(?<![\w.])([+\-\u2212]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(\s?%)?")


def text_numbers(text: str, evidence_ids: list[str] | None = None) -> list[tuple[float, bool, str]]:
    """Numbers a generated prose block states, with whether they were a percent."""
    cleaned = str(text or "")
    for evidence_id in sorted(evidence_ids or [], key=len, reverse=True):
        cleaned = cleaned.replace(evidence_id, " ")
    out = []
    for match in _NUMBER_RE.finditer(cleaned):
        token = match.group(1)
        normalised = token.replace(",", "").replace("\u2212", "-")
        try:
            value = float(normalised)
        except ValueError:
            continue
        decimals = len(normalised.split(".", 1)[1]) if "." in normalised else 0
        out.append((value, bool(match.group(2)), f"{token}{match.group(2) or ''}", decimals))
    return out


def evidence_values_support(number: float, is_percent: bool, decimals: int, values: list[float]) -> bool:
    """True when a stated number can be read off one of the cited evidence values."""
    candidates = [number]
    if is_percent:
        candidates.append(number / 100.0)
    for stated in candidates:
        for raw in values:
            if not finite_number(raw):
                continue
            options = [float(raw)]
            if not is_percent and 0 <= float(raw) <= 1:
                options.append(float(raw) * 100.0)
            for option in options:
                if abs(option - stated) <= max(10 ** (-(decimals + 2)), 1e-9):
                    return True
                if decimals > 0:
                    if abs(round(option, decimals) - stated) <= 10 ** (-(decimals + 2)):
                        return True
                else:
                    if abs(round(option) - stated) < 1e-9:
                        return True
    return False
