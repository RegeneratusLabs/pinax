"""Evidence checks for text written by a small local model.

The model is allowed to phrase a synthesis, but every block must cite evidence
from the packet it was given and every number it states must be readable from
one of those cited evidence records.  A block that fails is dropped; callers
retry once and otherwise keep only the deterministic material.

Validation issues carry a stable structured code so callers can report
diagnostic counts without persisting the dropped model text.
"""
from __future__ import annotations

from .util import evidence_values_support, finite_number, text_numbers

CONFIDENCE = ("low", "medium", "high")
ISSUE_CODES = (
    "schema", "unknown_evidence", "agent_ownership", "confidence", "numeric",
    "block_limit", "citations",
)


class GroundingError(ValueError):
    """A validation failure with a stable issue code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class GroundingIssue(str):
    """A human-readable message that still carries its structured code.

    It is a ``str`` subclass so existing log/error consumers keep working;
    ``issue.code`` is the structured value.
    """

    def __new__(cls, code: str, message: str):
        obj = super().__new__(cls, message)
        obj.code = code
        return obj

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"GroundingIssue({getattr(self, 'code', '?')!r}, {str(self)!r})"


def _fail(code: str, message: str) -> None:
    raise GroundingError(code, message)


def _issue(code: str, message: str) -> GroundingIssue:
    return GroundingIssue(code, message)


def _block(block, evidence: dict, max_text: int, where: str, *, require_agent: str | None = None,
           require_confidence: bool = False) -> dict:
    if not isinstance(block, dict):
        _fail("schema", f"{where} must be an object")
    text = block.get("text")
    if not isinstance(text, str) or not text.strip():
        _fail("schema", f"{where}.text must be 1-{max_text} characters")
    if len(text.strip()) > max_text:
        _fail("block_limit", f"{where}.text must be 1-{max_text} characters")
    text = text.strip()
    cited = block.get("evidence")
    if not isinstance(cited, list) or not cited or len(cited) > 12:
        _fail("citations", f"{where}.evidence must cite 1-12 evidence ids")
    if not all(isinstance(e, str) for e in cited):
        _fail("citations", f"{where}.evidence entries must be strings")
    missing = [e for e in cited if e not in evidence]
    if missing:
        _fail("unknown_evidence", f"{where} cites unknown evidence: {', '.join(missing[:3])}")
    if require_agent is not None:
        if not any(evidence[e].get("agent") == require_agent for e in cited):
            _fail("agent_ownership", f"{where} must cite evidence for agent {require_agent!r}")
    values: list[float] = []
    for e in cited:
        for value in evidence[e].get("values") or []:
            if finite_number(value):
                values.append(float(value))
    for number, is_percent, token, decimals in text_numbers(text, cited):
        if not evidence_values_support(number, is_percent, decimals, values):
            _fail("numeric", f"{where} states a number not supported by cited evidence: {token}")
    out = {"text": text, "evidence": list(dict.fromkeys(cited))}
    if require_confidence:
        confidence = block.get("confidence")
        if confidence not in CONFIDENCE:
            _fail("confidence", f"{where}.confidence must be low, medium or high")
        out["confidence"] = confidence
    elif block.get("confidence") in CONFIDENCE:
        out["confidence"] = block["confidence"]
    return out


def _list(value, where: str, maximum: int) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        _fail("schema", f"{where} must be a list")
    if len(value) > maximum:
        _fail("block_limit", f"{where} may contain at most {maximum} entries")
    return value


def validate_briefing(parsed, evidence: dict, agent_ids: set[str]) -> tuple[dict, list[GroundingIssue]]:
    """Validate a briefing synthesis, returning the kept blocks and drop reasons."""
    errors: list[GroundingIssue] = []
    kept = {"summary": None, "observations": [], "feedback": []}
    if not isinstance(parsed, dict):
        return kept, [_issue("schema", "output must be a JSON object")]

    summary = parsed.get("summary")
    if summary is None:
        errors.append(_issue("schema", "summary is missing"))
    else:
        try:
            kept["summary"] = _block(summary, evidence, 1200, "summary")
        except GroundingError as exc:
            errors.append(_issue(exc.code, str(exc)))

    try:
        observations = _list(parsed.get("observations"), "observations", 12)
    except GroundingError as exc:
        errors.append(_issue(exc.code, str(exc)))
        observations = []
    for i, item in enumerate(observations):
        try:
            kept["observations"].append(_block(item, evidence, 600, f"observations[{i}]"))
        except GroundingError as exc:
            errors.append(_issue(exc.code, str(exc)))

    try:
        feedback = _list(parsed.get("feedback"), "feedback", 20)
    except GroundingError as exc:
        errors.append(_issue(exc.code, str(exc)))
        feedback = []
    for i, item in enumerate(feedback):
        w = f"feedback[{i}]"
        if not isinstance(item, dict):
            errors.append(_issue("schema", f"{w} must be an object"))
            continue
        agent = item.get("agent")
        if not isinstance(agent, str) or agent not in agent_ids:
            errors.append(_issue("agent_ownership", f"{w}.agent must name a registered agent"))
            continue
        try:
            block = _block(item, evidence, 600, w, require_agent=agent, require_confidence=True)
        except GroundingError as exc:
            errors.append(_issue(exc.code, str(exc)))
            continue
        block["agent"] = agent
        kept["feedback"].append(block)

    return kept, errors


def validate_field_report(parsed, evidence: dict) -> tuple[dict, list[GroundingIssue]]:
    errors: list[GroundingIssue] = []
    kept = {"summary": None, "findings": [], "actions": [], "open_questions": []}
    if not isinstance(parsed, dict):
        return kept, [_issue("schema", "output must be a JSON object")]

    summary = parsed.get("summary")
    if summary is None:
        errors.append(_issue("schema", "summary is missing"))
    else:
        try:
            kept["summary"] = _block(summary, evidence, 1400, "summary")
        except GroundingError as exc:
            errors.append(_issue(exc.code, str(exc)))

    for key, max_items, max_text in (("findings", 12, 800), ("actions", 12, 500), ("open_questions", 12, 500)):
        try:
            items = _list(parsed.get(key), key, max_items)
        except GroundingError as exc:
            errors.append(_issue(exc.code, str(exc)))
            items = []
        for i, item in enumerate(items):
            w = f"{key}[{i}]"
            try:
                if key == "findings":
                    if not isinstance(item, dict):
                        _fail("schema", f"{w} must be an object")
                    title = item.get("title")
                    if not isinstance(title, str) or not title.strip():
                        _fail("schema", f"{w}.title must be 1-140 characters")
                    if len(title.strip()) > 140:
                        _fail("block_limit", f"{w}.title must be 1-140 characters")
                    block = _block(item, evidence, max_text, w, require_confidence=True)
                    title_numbers = text_numbers(title, block["evidence"])
                    # Validate the title against the same evidence values.
                    values = [float(v) for e in block["evidence"] for v in evidence[e].get("values") or []
                              if finite_number(v)]
                    for number, is_percent, token, decimals in title_numbers:
                        if not evidence_values_support(number, is_percent, decimals, values):
                            _fail("numeric", f"{w}.title states a number not supported by cited evidence: {token}")
                    block["title"] = title.strip()
                    kept["findings"].append(block)
                else:
                    block = _block(item, evidence, max_text, w)
                    if key == "actions":
                        # An action must rest on the field data or a stage
                        # result, not only on the generated intake summary.
                        if not any((evidence[e].get("type") in ("item", "stage")) for e in block["evidence"]):
                            _fail("citations", f"{w} must cite item or stage evidence")
                        if isinstance(item.get("when"), str) and item["when"].strip():
                            if len(item["when"].strip()) > 80:
                                _fail("block_limit", f"{w}.when must be at most 80 characters")
                            block["when"] = item["when"].strip()
                    kept[key].append(block)
            except GroundingError as exc:
                errors.append(_issue(exc.code, str(exc)))

    return kept, errors


def keep_status(kept: dict, errors: list) -> str:
    has_text = bool(kept.get("summary") or kept.get("observations") or kept.get("findings")
                    or kept.get("actions") or kept.get("open_questions") or kept.get("feedback"))
    if not has_text:
        return "facts-only"
    return "partial" if errors else "synthesised"
