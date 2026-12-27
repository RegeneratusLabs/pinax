"""Stage handlers for the existing capability engines (loopback HTTP only)."""
from __future__ import annotations

import base64
import json
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .packs import engine_dir
from .soil_engine import (
    SoilEngineError, analyse_sample, code_text_map, ideal_ppm_targets, load_profile,
    load_soilengine, program_summary,
)
from .soil_ingest import IngestError, canonical_from_data, ingest_file
from .soil_verify import verify_coa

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


# -- Soil test reader (deterministic soilengine, no model) -----------------
def _soil_refusal(item: dict, text: str, data: dict) -> dict:
    finding = _finding(item, "Soil test refused", text, data)
    finding["_ok"] = False
    return finding


def soil_read(app, agent, stage, case, items):
    findings: list[dict] = []
    errors: list[dict] = []
    refusals = 0
    options = stage.get("options") or {}
    for item in items:
        data = item.get("data") or {}
        label = item.get("label") or item.get("id")
        source = "data"
        try:
            canonical = canonical_from_data(data)
        except IngestError as exc:
            refusals += 1
            findings.append(_soil_refusal(item, f"{exc.code}: {exc.message}", {
                "sample": label, "refusal_code": exc.code,
                "where": exc.where or "item.data",
            }))
            continue
        if canonical is None:
            files = item.get("files") or []
            if not files:
                refusals += 1
                findings.append(_soil_refusal(
                    item, "This soil test has neither certificate data nor a file.",
                    {"sample": label, "refusal_code": "soil_empty_item"},
                ))
                continue
            try:
                path = app.cases.item_path(case["id"], item)
                payload = path.read_bytes()
            except Exception as exc:  # noqa: BLE001 - an unreadable item is a refusal
                refusals += 1
                findings.append(_soil_refusal(item, f"Could not read the soil certificate file: {exc}", {
                    "sample": label, "refusal_code": "soil_unreadable",
                }))
                continue
            filename = files[0].get("name") or path.name
            try:
                csv_text, source = ingest_file(
                    payload, filename, notes=str(item.get("notes") or ""), root=app.root,
                )
            except SoilEngineError as exc:
                errors.append({"item_id": item["id"], "message": str(exc)})
                continue
            except IngestError as exc:
                refusals += 1
                findings.append(_soil_refusal(item, f"{exc.code}: {exc.message}", {
                    "sample": label, "refusal_code": exc.code,
                    "where": exc.where or filename,
                }))
                continue
        else:
            csv_text, source = canonical

        try:
            mods = load_soilengine(app.root)
        except SoilEngineError as exc:
            errors.append({"item_id": item["id"], "message": str(exc)})
            continue

        with tempfile.TemporaryDirectory(prefix="pinax-soil-") as td:
            csv_path = Path(td) / "coa.csv"
            try:
                csv_path.write_text(csv_text, encoding="utf-8")
            except OSError as exc:
                errors.append({"item_id": item["id"], "message": f"could not stage the certificate: {exc}"})
                continue
            try:
                coa = mods.eal.read_coa(str(csv_path))
            except Exception as exc:  # noqa: BLE001 - unreadable certificate is a refusal
                refusals += 1
                findings.append(_soil_refusal(item, f"soil_unreadable: {exc}", {
                    "sample": label, "refusal_code": "soil_unreadable", "source": source,
                }))
                continue
            if coa.test_type == "plant":
                refusals += 1
                findings.append(_soil_refusal(
                    item,
                    "This is a plant tissue test, not a soil test; the engine handles soil tests only.",
                    {"sample": label, "refusal_code": "soil_plant_tissue",
                     "source": source, "test_type": "plant"},
                ))
                continue
            try:
                profile = load_profile(mods, options)
            except SoilEngineError as exc:
                errors.append({"item_id": item["id"], "message": str(exc)})
                continue
            gate = verify_coa(str(csv_path), mods, coa=coa)
            for index, sample in enumerate(coa.samples):
                check = gate["samples"][index]
                verify_data = {"status": check["status"], "checks": check["checks"]}
                if check.get("failures"):
                    verify_data["failures"] = check["failures"]
                if check["status"] != "ok":
                    refusals += 1
                    failures = check.get("failures") or []
                    detail = "; ".join(
                        f"{failure['check']} {failure['row']}: {failure['value']} "
                        f"should reconcile to {failure['expected']}"
                        for failure in failures
                    ) or "arithmetic check failed"
                    findings.append(_soil_refusal(
                        item,
                        f"Arithmetic gate refused this sample: {detail}",
                        {"sample": sample.sample_id, "source": source,
                         "verify": verify_data},
                    ))
                    continue
                try:
                    analysis, rec = analyse_sample(mods, sample, profile, case, options)
                    codes = list(rec.codes())
                    finding_data = {
                        "sample": sample.sample_id,
                        "source": source,
                        "verify": verify_data,
                        "rule_codes": codes,
                        "rule_text": code_text_map(mods, rec, profile),
                        "program": program_summary(rec),
                        "ideal_ppm": ideal_ppm_targets(analysis, profile),
                    }
                    text = (
                        "Program computed by soilengine. "
                        f"{len(codes)} rule code(s) fired: {', '.join(codes) or 'none'}."
                    )
                    if source == "vision":
                        spots = [
                            f"{line['product']} {line['kg_ha']:.0f} kg/ha"
                            for line in finding_data["program"]
                            if line.get("product")
                        ]
                        text += (
                            " Transcribed from an image; the operator should spot-check "
                            + (", ".join(spots[:4]) if spots else "every certificate figure")
                            + "."
                        )
                    findings.append(_finding(item, f"Soil test — {sample.sample_id}",
                                             text, finding_data))
                except Exception as exc:  # noqa: BLE001 - an engine crash is an error, not a finding
                    errors.append({
                        "item_id": item["id"],
                        "message": f"soilengine failed on sample {sample.sample_id!r}: {exc}",
                    })
    return _result(findings, errors, refusals)


HANDLERS = {
    "augury.read": augury_read,
    "phyllomancy.analyze": phyllomancy_analyze,
    "orgstandards.query": orgstandards_query,
    "soil.read": soil_read,
}
