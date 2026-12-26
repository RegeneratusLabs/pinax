"""Stage handlers for the existing capability engines (loopback HTTP only)."""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request

from .packs import engine_dir

TIMEOUT = 300.0


class AdapterError(RuntimeError):
    pass


def _post(url: str, body: dict, timeout: float = TIMEOUT) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"},
                                     method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            payload = response.read(8 * 1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status = exc.code
        payload = exc.read(2 * 1024 * 1024).decode("utf-8", "replace")
    try:
        parsed = json.loads(payload) if payload else {}
    except json.JSONDecodeError:
        parsed = {"message": payload[:500]}
    if not isinstance(parsed, dict):
        parsed = {"message": str(parsed)[:500]}
    return status, parsed


def _finding(item: dict, title: str, text: str, data: dict, citations: list | None = None) -> dict:
    return {
        "id": "find-" + __import__("uuid").uuid4().hex[:10],
        "item_id": item["id"],
        "title": str(title)[:160],
        "text": str(text),
        "data": data,
        "citations": citations or [],
    }


def _result(findings: list[dict], errors: list[dict], refusals: int) -> dict:
    ok_count = sum(1 for f in findings if f.get("_ok", True))
    if errors and ok_count == 0 and not findings:
        status = "failed"
    elif errors:
        status = "partial"
    elif findings and ok_count == 0:
        status = "refused"
    else:
        status = "ok"
    for finding in findings:
        finding.pop("_ok", None)
    return {"status": status, "findings": findings, "errors": errors}


def _image_for(app, case_id: str, item: dict) -> tuple[bytes, str]:
    path = app.cases.item_path(case_id, item)
    return path.read_bytes(), path.name


def _base64_for(app, case_id: str, item: dict) -> tuple[str, str]:
    data, name = _image_for(app, case_id, item)
    return base64.b64encode(data).decode("ascii"), name


# -- AUGURY weed reading ---------------------------------------------------
def augury_read(app, agent, stage, case, items):
    base = app.pack_api_base(stage["bundle"]["pack"], "web")
    findings, errors, refusals = [], [], 0
    for item in items:
        b64, name = _base64_for(app, case["id"], item)
        data = item.get("data") or {}
        body = {"image_b64": b64, "region": data.get("region") or "Australia",
                "text": item.get("notes") or ""}
        status, payload = _post(base + "/api/read", body)
        if status >= 400 or payload.get("kind") == "error":
            errors.append({"item_id": item["id"], "message": payload.get("message") or payload.get("error")
                           or f"AUGURY returned HTTP {status}"})
            continue
        answer = payload.get("answer") or payload.get("headline") or ""
        title = payload.get("common") or payload.get("species") or "Weed reading"
        facts = payload.get("facts") or {}
        citations = []
        for value in facts.values():
            if isinstance(value, str) and "source" in value.lower():
                citations.append(value[:200])
        findings.append(_finding(item, title, answer or title, {
            "kind": payload.get("kind"),
            "species": payload.get("species"),
            "common": payload.get("common"),
            "facts": facts,
            "verification": payload.get("verification"),
            "candidates": payload.get("candidates") or [],
            "source_file": name,
        }, citations))
    return _result(findings, errors, refusals)


# -- Phyllomancy leaf diagnosis -------------------------------------------
def phyllomancy_analyze(app, agent, stage, case, items):
    base = app.pack_api_base(stage["bundle"]["pack"], "web")
    findings, errors, refusals = [], [], 0
    for item in items:
        b64, name = _base64_for(app, case["id"], item)
        data = item.get("data") or {}
        body = {
            "image": "data:image/jpeg;base64," + b64,
            "crop": data.get("crop") or case.get("crop") or None,
            "answers": data.get("answers") or {},
            "filename": name,
        }
        status, payload = _post(base + "/api/analyze", body)
        if status == 422:
            refusals += 1
            text = payload.get("message") or payload.get("detail") or payload.get("error") or "Analysis refused"
            title = "Photo refused"
            finding = _finding(item, title, text, payload)
            finding["_ok"] = False
            findings.append(finding)
            continue
        if status >= 400:
            errors.append({"item_id": item["id"], "message": payload.get("error") or payload.get("message")
                           or f"Phyllomancy returned HTTP {status}"})
            continue
        hypotheses = payload.get("hypotheses") or []
        top = hypotheses[0] if hypotheses else {}
        title = top.get("name") or "Leaf differential"
        markdown = payload.get("markdown") or ""
        text = markdown[:6000] if markdown else f"Top hypothesis: {title}"
        findings.append(_finding(item, title, text, {
            "crop_name": payload.get("crop_name"),
            "hypotheses": hypotheses,
            "minerals": payload.get("minerals"),
            "actions": payload.get("actions"),
            "confirm": payload.get("confirm"),
            "vision": payload.get("vision"),
            "image": payload.get("image"),
            "model": payload.get("model"),
            "elapsed_s": payload.get("elapsed_s"),
            "source_file": name,
        }))
    return _result(findings, errors, refusals)


def _unload_local_ollama(app, pack_id: str) -> None:
    """Ask a loopback Ollama reader to release its model after the stage.

    OrgStandardsBot can be configured with any OpenAI-compatible endpoint.  Only
    a loopback Ollama endpoint gets the keep_alive=0 unload; anything else is
    left to the operator and the scheduler still stops the API process itself.
    """
    try:
        engine = engine_dir(app.packs[pack_id], app.root)
        env_path = engine / "backend" / ".env"
        config = {}
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            config[key.strip()] = value.strip().strip('"').strip("'")
        base = config.get("LLM_BASE_URL") or ""
        model = config.get("LLM_MODEL") or ""
        parsed = urllib.parse.urlparse(base)
        if not model or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            return
        url = f"{parsed.scheme}://{parsed.netloc}/api/generate"
        request = urllib.request.Request(
            url, data=json.dumps({"model": model, "keep_alive": 0}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=5):
            pass
    except Exception:  # noqa: BLE001 - best-effort release; the scheduler stops the pack itself
        return


# -- OrgStandardsBot standards question -----------------------------------
def orgstandards_query(app, agent, stage, case, items):
    base = app.pack_api_base(stage["bundle"]["pack"], "api")
    findings, errors, refusals = [], [], 0
    try:
        return _orgstandards_items(base, case, items, findings, errors, refusals)
    finally:
        _unload_local_ollama(app, stage["bundle"]["pack"])


def _orgstandards_items(base, case, items, findings, errors, refusals):
    for item in items:
        data = item.get("data") or {}
        question = data.get("text") or item.get("notes") or item.get("label") or ""
        body = {"question": question, "country": data.get("country") or "au", "top_k": 5}
        status, payload = _post(base + "/api/query", body)
        if status >= 400:
            errors.append({"item_id": item["id"], "message": payload.get("error") or payload.get("detail")
                           or f"OrgStandardsBot returned HTTP {status}"})
            continue
        refused = bool(payload.get("refused"))
        if refused:
            refusals += 1
        answer = payload.get("answer") or payload.get("refusal_reason") or "No answer"
        title = "Standards answer" if not refused else "Standards refusal"
        finding = _finding(item, title, answer, {
            "sources": payload.get("sources") or [],
            "confidence": payload.get("confidence"),
            "verified": payload.get("verified"),
            "refused": refused,
            "refusal_reason": payload.get("refusal_reason"),
            "model": payload.get("model"),
            "country": payload.get("country") or body["country"],
        })
        if refused:
            finding["_ok"] = False
        findings.append(finding)
    return _result(findings, errors, refusals)


HANDLERS = {
    "augury.read": augury_read,
    "phyllomancy.analyze": phyllomancy_analyze,
    "orgstandards.query": orgstandards_query,
}
