"""Artifact state and verified, resumable downloads.

Every installable thing is an artifact: a file with an expected size and
sha256. Downloads stream into ``<name>.part`` and are checked against both
values before the file is moved into place. A check that only needs to know
whether a capability can start never hashes a gigabyte - it stats the file.
"""
from __future__ import annotations

import hashlib
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CHUNK = 1 << 20
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
USER_AGENT = "Pinax/0.1 (+local)"


class ArtifactError(RuntimeError):
    """An artifact could not be described, fetched or verified."""


def safe_join(root: Path, rel: str) -> Path:
    root = Path(root).resolve()
    target = (root / rel).resolve()
    if target != root and root not in target.parents:
        raise ArtifactError(f"path escapes the engine directory: {rel}")
    return target


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _check_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and parsed.hostname in LOOPBACK:
        return
    raise ArtifactError("artifact URLs must be https (http is allowed on loopback only)")


def verify_artifact(spec: dict, root: Path) -> tuple[bool, str]:
    """Hash the declared file and compare it with the manifest sha256.

    Only meaningful when the spec declares a sha256; an artifact without one is
    trusted by presence (and, when declared, size). Returns ``(ok, detail)``.
    """
    expected = (spec.get("sha256") or "").lower()
    if not expected:
        return True, "no sha256 declared"
    if not spec.get("path"):
        return False, "sha256 declared without a path"
    path = safe_join(root, spec["path"])
    if not path.is_file():
        return False, "missing"
    if spec.get("bytes") and path.stat().st_size != spec["bytes"]:
        return False, "wrong size"
    actual = sha256_file(path)
    if actual != expected:
        return False, f"sha256 mismatch: expected {expected}, got {actual}"
    return True, "sha256 ok"


def artifact_state(spec: dict, root: Path) -> dict:
    """Return {"state", "bytes", "expected"} without hashing the file.

    States: present, missing, partial (a .part is waiting), wrong-size.
    An artifact may be a single path or a glob whose first match is the probe.
    """
    expected = spec.get("bytes")
    if spec.get("path"):
        path = safe_join(root, spec["path"])
        part = path.with_name(path.name + ".part")
        if path.is_file():
            size = path.stat().st_size
            state = "present" if not expected or size == expected else "wrong-size"
            return {"state": state, "bytes": size, "expected": expected}
        if part.is_file():
            return {"state": "partial", "bytes": part.stat().st_size, "expected": expected}
        return {"state": "missing", "bytes": 0, "expected": expected}
    if spec.get("glob"):
        try:
            found = any(p.exists() for p in Path(root).glob(spec["glob"]))
        except (ValueError, OSError):
            found = False
        return {"state": "present" if found else "missing", "bytes": None, "expected": None}
    return {"state": "missing", "bytes": None, "expected": None}


def download(spec: dict, root: Path, progress=None) -> dict:
    """Download one artifact into ``root`` and verify it.

    ``progress(done, total)`` is called as bytes arrive. Returns the final
    state dict. A partial file is kept only when the transfer was interrupted,
    so a retry resumes; a sha256 mismatch deletes it instead.
    """
    if not spec.get("path") or not spec.get("url"):
        raise ArtifactError(f"artifact {spec.get('id', '?')!r} has no path and url")
    url = str(spec["url"])
    _check_url(url)
    target = safe_join(root, spec["path"])
    expected = spec.get("bytes")
    expected_sha = (spec.get("sha256") or "").lower()
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")

    if target.is_file():
        size = target.stat().st_size
        if (not expected or size == expected) and not (
            expected_sha and sha256_file(target) != expected_sha
        ):
            if progress:
                progress(size, expected or size)
            return {"state": "present", "bytes": size, "expected": expected}
        # Same-size-but-wrong is the dangerous case: it must be replaced, not trusted.
        target.unlink()

    existing = part.stat().st_size if part.is_file() else 0
    if expected and existing > expected:
        part.unlink()
        existing = 0

    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if existing:
        headers["Range"] = f"bytes={existing}-"

    try:
        response = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and existing and expected and existing == expected:
            response = None
        else:
            raise ArtifactError(f"HTTP {exc.code} from {url}") from exc
    except Exception as exc:
        raise ArtifactError(f"could not reach {url}: {exc}") from exc

    if response is not None:
        with response:
            status = getattr(response, "status", 200)
            mode = "ab" if existing else "wb"
            total = expected
            if status == 206:
                content_range = response.headers.get("Content-Range", "")
                if existing and content_range and not content_range.startswith(f"bytes {existing}-"):
                    part.unlink(missing_ok=True)
                    return download(spec, root, progress)
            elif existing:
                # The server ignored the range; start again.
                mode, existing = "wb", 0
            length = response.headers.get("Content-Length")
            if total is None and length and length.isdigit():
                total = existing + int(length)
            done = existing
            with part.open(mode) as f:
                while True:
                    chunk = response.read(CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total or done)

    if not part.is_file():
        raise ArtifactError("download produced no file")
    size = part.stat().st_size
    if expected and size != expected:
        raise ArtifactError(f"expected {expected} bytes, got {size} (partial file kept for resume)")
    if expected_sha:
        actual = sha256_file(part)
        if actual != expected_sha:
            part.unlink(missing_ok=True)
            raise ArtifactError(f"sha256 mismatch: expected {expected_sha}, got {actual}")
    os.replace(part, target)
    return {"state": "present", "bytes": size, "expected": expected}
