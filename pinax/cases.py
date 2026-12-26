"""Fieldbook cases: collected data points, files and case state."""
from __future__ import annotations

import base64
import copy
import hashlib
import mimetypes
import os
import re
import tempfile
import threading
import uuid
from pathlib import Path

from .agents import ITEM_KINDS
from .util import (
    atomic_write_json, check_json_limits, finite_number, now_iso, parse_time, read_json,
)

MAX_ITEM_BYTES = 25 * 1024 * 1024
MAX_FILES = 3
PHOTO_KINDS = ("weed_photo", "leaf_photo")
CASE_FIELDS = {"title", "grower", "site", "crop", "notes", "lat", "lon"}


class CaseError(ValueError):
    """A case or data point is malformed."""


class CaseNotFound(LookupError):
    pass


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise CaseError(message)


def _safe_filename(name: str) -> str:
    base = os.path.basename(str(name or "").replace("\\", "/")).strip()
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip(".-")
    return (base or "file")[:100]


def _image_mime(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _validate_meta(payload: dict, *, creating: bool) -> dict:
    _need(isinstance(payload, dict), "case body must be a JSON object")
    unknown = set(payload) - CASE_FIELDS
    _need(not unknown, "unknown field(s): " + ", ".join(sorted(unknown)))
    if creating:
        _need(isinstance(payload.get("title"), str) and 1 <= len(payload["title"].strip()) <= 160,
              "title is required (1-160 characters)")
    out = {}
    limits = {"title": 160, "grower": 120, "site": 160, "crop": 80, "notes": 2000}
    for key, limit in limits.items():
        value = payload.get(key)
        if value is None:
            continue
        _need(isinstance(value, str) and len(value) <= limit, f"{key} must be a string (max {limit} characters)")
        out[key] = value.strip()
    for key, lo, hi in (("lat", -90, 90), ("lon", -180, 180)):
        value = payload.get(key)
        if value is None:
            continue
        _need(finite_number(value) and lo <= float(value) <= hi, f"{key} must be a number between {lo} and {hi}")
        out[key] = float(value)
    return out


def _validate_data(kind: str, data: dict) -> dict:
    _need(isinstance(data, dict), "data must be an object")
    try:
        check_json_limits(data, 16 * 1024, 6, "data")
    except ValueError as exc:
        raise CaseError(str(exc)) from exc
    if kind in ("note", "question"):
        text = data.get("text")
        limit = 4000 if kind == "note" else 2000
        _need(isinstance(text, str) and 1 <= len(text.strip()) <= limit,
              f"data.text is required (1-{limit} characters)")
        data = dict(data)
        data["text"] = text.strip()
    if kind == "question" and data.get("country") is not None:
        country = data["country"]
        _need(isinstance(country, str) and re.fullmatch(r"[a-z]{2}", country) is not None,
              "data.country must be a two-letter lower-case country code")
    if kind == "leaf_photo":
        if data.get("crop") is not None:
            _need(isinstance(data["crop"], str) and 1 <= len(data["crop"]) <= 60,
                  "data.crop must be a short string")
        if data.get("answers") is not None:
            _need(isinstance(data["answers"], dict), "data.answers must be an object")
    return data


def _decode_files(raw_files, kind: str) -> list[dict]:
    _need(isinstance(raw_files, list), "files must be a list")
    _need(len(raw_files) <= MAX_FILES, f"at most {MAX_FILES} files per data point")
    files = []
    total = 0
    for i, entry in enumerate(raw_files):
        w = f"files[{i}]"
        _need(isinstance(entry, dict), f"{w} must be an object")
        _need(set(entry) <= {"name", "content_b64", "mime"}, f"{w} has unknown fields")
        name = _safe_filename(entry.get("name") or f"file-{i + 1}")
        encoded = entry.get("content_b64")
        _need(isinstance(encoded, str) and encoded, f"{w}.content_b64 is required")
        if "," in encoded and encoded.split(",", 1)[0].startswith("data:"):
            encoded = encoded.split(",", 1)[1]
        try:
            content = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise CaseError(f"{w}.content_b64 is not valid base64") from exc
        _need(bool(content), f"{w} is empty")
        total += len(content)
        _need(total <= MAX_ITEM_BYTES, f"files exceed {MAX_ITEM_BYTES // (1024 * 1024)} MB per data point")
        image_mime = _image_mime(content)
        if kind in PHOTO_KINDS and not image_mime:
            raise CaseError(f"{w} is not a JPEG, PNG or WebP image")
        mime = image_mime or mimetypes.guess_type(name)[0] or "application/octet-stream"
        if entry.get("mime") is not None:
            _need(isinstance(entry["mime"], str), f"{w}.mime must be a string")
        files.append({"name": name, "content": content, "mime": mime})
    if kind in PHOTO_KINDS:
        _need(len(files) == 1, "a photo data point needs exactly one image")
        _need(files[0]["mime"].startswith("image/"), "photo data points accept JPEG, PNG or WebP images")
    return files


class CaseStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.dir = self.root / "data" / "cases"
        self._lock = threading.RLock()
        self._cases: dict[str, dict] = {}
        self.warnings: list[str] = []
        if self.dir.is_dir():
            for path in sorted(self.dir.glob("*/case.json")):
                try:
                    case = read_json(path)
                    if not isinstance(case, dict) or not isinstance(case.get("id"), str):
                        raise ValueError("not a case")
                    self._cases[case["id"]] = case
                except Exception as exc:  # noqa: BLE001 - skip a bad case file
                    self.warnings.append(f"{path}: {exc}")
        self._reconcile_interrupted()

    def _reconcile_interrupted(self) -> None:
        """Mark work left running by a crash/restart as failed with a reason.

        Jobs are in-memory only, so a persisted ``running`` state cannot be
        resumed. Treat it honestly instead of showing phantom running work.
        """
        for case_id, case in list(self._cases.items()):
            changed = False
            for run_id in list(case.get("runs") or []):
                path = self._case_dir(case_id) / "runs" / f"{run_id}.json"
                try:
                    run = read_json(path)
                except Exception:
                    continue
                if isinstance(run, dict) and run.get("status") == "running":
                    run["status"] = "failed"
                    run["error"] = "interrupted: Pinax restarted while this run was in progress"
                    run["finished_at"] = now_iso()
                    atomic_write_json(path, run)
                    changed = True
            if case.get("status") == "running":
                case["status"] = "failed"
                case["last_error"] = ("interrupted: Pinax restarted while this case was running; "
                                      "run analysis again")
                case["updated_at"] = now_iso()
                changed = True
            if changed:
                self._save(case)

    def _case_dir(self, case_id: str) -> Path:
        return self.dir / case_id

    def _save(self, case: dict) -> None:
        atomic_write_json(self._case_dir(case["id"]) / "case.json", case)

    def _get(self, case_id: str) -> dict:
        case = self._cases.get(case_id)
        if case is None:
            raise CaseNotFound(f"no case called {case_id!r}")
        return case

    def create(self, payload: dict) -> dict:
        meta = _validate_meta(payload, creating=True)
        case_id = "case-" + uuid.uuid4().hex[:10]
        stamp = now_iso()
        case = {
            "schema": 1, "id": case_id, **meta,
            "created_at": stamp, "updated_at": stamp, "revision": 0,
            "status": "collecting", "items": [], "runs": [], "reports": [], "latest_report": None,
        }
        with self._lock:
            self._save(case)
            self._cases[case_id] = case
        return copy.deepcopy(case)

    def get(self, case_id: str) -> dict:
        with self._lock:
            return copy.deepcopy(self._get(case_id))

    def list(self) -> list[dict]:
        with self._lock:
            cases = [copy.deepcopy(c) for c in self._cases.values()]
        cases.sort(key=lambda c: c.get("updated_at", ""), reverse=True)
        out = []
        for case in cases:
            out.append({k: case.get(k) for k in ("id", "title", "grower", "site", "crop", "status",
                                                 "updated_at", "revision", "latest_report")}
                       | {"items": len(case.get("items") or [])})
        return out

    def add_item(self, case_id: str, payload: dict) -> dict:
        _need(isinstance(payload, dict), "item body must be a JSON object")
        unknown = set(payload) - {"kind", "label", "captured_at", "notes", "data", "files"}
        _need(not unknown, "unknown field(s): " + ", ".join(sorted(unknown)))
        kind = payload.get("kind")
        _need(isinstance(kind, str) and kind in ITEM_KINDS,
              "kind must be one of " + ", ".join(ITEM_KINDS))
        label = payload.get("label")
        if label is not None:
            _need(isinstance(label, str) and 0 < len(label.strip()) <= 120, "label must be 1-120 characters")
            label = label.strip()
        else:
            label = kind.replace("_", " ").capitalize()
        captured_at = payload.get("captured_at")
        if captured_at is not None:
            try:
                parse_time(captured_at)
            except (ValueError, TypeError) as exc:
                raise CaseError("captured_at must be an ISO-8601 timestamp") from exc
        notes = payload.get("notes", "")
        _need(isinstance(notes, str) and len(notes) <= 2000, "notes must be a string (max 2000 characters)")
        data = _validate_data(kind, payload.get("data") or {})
        files = _decode_files(payload.get("files") or [], kind)
        if kind in ("soil_test", "weather", "satellite"):
            _need(bool(data) or bool(files), "a data point needs data or a file")

        item_id = "item-" + uuid.uuid4().hex[:10]
        with self._lock:
            case = self._get(case_id)
            item_dir = self._case_dir(case_id) / "files" / item_id
            stored_files = []
            if files:
                item_dir.mkdir(parents=True, exist_ok=True)
                for i, entry in enumerate(files, start=1):
                    target = item_dir / f"{i}-{entry['name']}"
                    target.write_bytes(entry["content"])
                    stored_files.append({
                        "name": entry["name"],
                        "path": str(target.relative_to(self._case_dir(case_id))),
                        "bytes": len(entry["content"]),
                        "sha256": hashlib.sha256(entry["content"]).hexdigest(),
                        "mime": entry["mime"],
                    })
            item = {
                "id": item_id, "kind": kind, "label": label,
                "captured_at": captured_at,
                "notes": notes.strip(),
                "data": data,
                "files": stored_files,
                "added_at": now_iso(),
            }
            case.setdefault("items", []).append(item)
            case["revision"] = int(case.get("revision", 0)) + 1
            case["updated_at"] = now_iso()
            if case.get("status") != "running":
                case["status"] = "needs_run" if case["items"] else "collecting"
            self._save(case)
            return copy.deepcopy(item)

    def item_path(self, case_id: str, item: dict, index: int = 0) -> Path:
        files = item.get("files") or []
        if not files:
            raise CaseError("this data point has no file")
        try:
            index = int(index)
        except (TypeError, ValueError) as exc:
            raise CaseError("bad file index") from exc
        if index < 0 or index >= len(files):
            raise CaseError("no such file")
        target = (self._case_dir(case_id) / files[index]["path"]).resolve()
        base = self._case_dir(case_id).resolve()
        if base not in target.parents:
            raise CaseError("file path escapes the case directory")
        return target

    def item_fingerprint(self, case_id: str, item: dict) -> str:
        digest = hashlib.sha256()
        import json as _json
        digest.update(str(item.get("kind")).encode())
        digest.update(_json.dumps(item.get("data") or {}, sort_keys=True, ensure_ascii=False).encode())
        for index, f in enumerate(item.get("files") or []):
            digest.update(f.get("sha256", "").encode())
            try:
                digest.update(self.item_path(case_id, item, index).read_bytes())
            except OSError:
                pass
        return digest.hexdigest()

    # -- runs and reports -------------------------------------------------
    def _read_run(self, case_id: str, run_id: str) -> dict | None:
        path = self._case_dir(case_id) / "runs" / f"{run_id}.json"
        try:
            return read_json(path)
        except Exception:
            return None

    def runs(self, case_id: str) -> list[dict]:
        with self._lock:
            case = self._get(case_id)
            ids = list(case.get("runs") or [])
        out = []
        for run_id in ids:
            run = self._read_run(case_id, run_id)
            if run:
                out.append(run)
        return out

    def record_run(self, case_id: str, run: dict) -> None:
        with self._lock:
            case = self._get(case_id)
            run_id = run["id"]
            atomic_write_json(self._case_dir(case_id) / "runs" / f"{run_id}.json", run)
            if run_id not in case.setdefault("runs", []):
                case["runs"].append(run_id)
            case["updated_at"] = now_iso()
            self._save(case)

    def record_case_report(self, case_id: str, report: dict) -> None:
        with self._lock:
            case = self._get(case_id)
            atomic_write_json(self._case_dir(case_id) / "reports" / f"{report['id']}.json", report)
            case.setdefault("reports", []).append(report["id"])
            case["latest_report"] = report["id"]
            case["updated_at"] = now_iso()
            self._save(case)

    def latest_report(self, case_id: str) -> dict | None:
        with self._lock:
            case = self._get(case_id)
            report_id = case.get("latest_report")
        if not report_id:
            return None
        try:
            return read_json(self._case_dir(case_id) / "reports" / f"{report_id}.json")
        except Exception:
            return None

    def get_report(self, case_id: str, report_id: str) -> dict:
        """Return a stored field report only when it belongs to ``case_id``."""
        with self._lock:
            case = self._get(case_id)
            known = list(case.get("reports") or [])
            if report_id not in known:
                raise CaseError(f"report {report_id!r} is not stored for case {case_id!r}")
            path = self._case_dir(case_id) / "reports" / f"{report_id}.json"
            try:
                report = read_json(path)
            except Exception:
                raise CaseError(f"report {report_id!r} is not stored for case {case_id!r}") from None
            if not isinstance(report, dict) or report.get("id") != report_id:
                raise CaseError(f"report {report_id!r} is not readable for case {case_id!r}")
            if report.get("case_id") not in (None, case_id):
                raise CaseError(f"report {report_id!r} does not belong to case {case_id!r}")
            return report

    def set_status(self, case_id: str, status: str) -> None:
        with self._lock:
            case = self._get(case_id)
            case["status"] = status
            case["updated_at"] = now_iso()
            self._save(case)

    def view(self, case_id: str) -> dict:
        with self._lock:
            case = copy.deepcopy(self._get(case_id))
        case["runs"] = self.runs(case_id)
        report = self.latest_report(case_id)
        if report is not None:
            case["latest_report_data"] = report
        return case
