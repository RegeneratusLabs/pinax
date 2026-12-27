"""The soil arithmetic gate: reconcile a canonical certificate before any rate.

Every check reads only the canonical CSV (parsed through soilengine's own
reader) and the engine's chemistry/limits.  A failed sample is refused before
soilengine computes a program for it.
"""
from __future__ import annotations

import re
import statistics

#: Equivalent weights (g/eq x 10) used by the certificate's unit triplets.
UNIT_TRIPLET_EQ = {"Ca": 200.4, "Mg": 121.52, "K": 390.98, "Na": 229.90}
UNIT_TOLERANCE = 0.02          # 2% relative
CHARGE_TOLERANCE = 0.15        # 15% relative
BS_TOLERANCE = 1.0             # 1.0 percentage point
CATIONS = ("Ca", "Mg", "K", "Na")
_RAW_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_NULLISH = {"", "---", "n/a", "na", "nd", "nil", "-"}


def _numeric(result):
    return result is not None and result.status == "ok" and result.value is not None


def _within_relative(actual: float, expected: float, tolerance: float) -> bool:
    if expected == 0:
        return actual == 0
    return abs(actual - expected) <= tolerance * abs(expected)


def _failure(sample_id: str, check: str, row: str, value, expected) -> dict:
    return {
        "sample": sample_id,
        "check": check,
        "row": row,
        "value": value,
        "expected": expected,
    }


def _sample_factor(sample, mods) -> float | None:
    """This sample's own reported ppm -> kg/ha factor, inferred from its triplets.

    Lab certificates in the fixtures carry historical fixed factors (2.5 in
    the multi-sample fixture, 2.24 in the single/no-texture fixtures) while a
    certificate produced by this engine's current physical model carries a
    per-sample derived factor.  Reconciling each sample against its own median
    reported factor catches an inconsistent kg/ha cell without refusing a
    certificate that legitimately varies factor by sample.  One pair alone
    cannot be reconciled (its median would be itself), so it is skipped.
    """
    ratios: list[float] = []
    for element in CATIONS:
        param = mods.constants.EXCHANGEABLE_PARAM[element]
        mg = sample.get(param, "mg/kg")
        kg = sample.get(param, "kg/ha")
        if _numeric(mg) and _numeric(kg) and mg.value > 0 and kg.value > 0:
            ratios.append(kg.value / mg.value)
    if len(ratios) < 2:
        return None
    return float(statistics.median(ratios))


def verify_sample(sample, mods, sample_id: str, factor: float | None) -> dict:
    """Run the four gate categories for one parsed sample."""
    checks = 0
    failures: list[dict] = []
    exchangeable = mods.constants.EXCHANGEABLE_PARAM
    bs_params = mods.constants.LAB_BS_PARAM
    max_reading = float(mods.eal.MAX_READING)

    # ---- unit triplets ---------------------------------------------------
    unit_checks = 0
    for element in CATIONS:
        param = exchangeable[element]
        cmol = sample.get(param, "cmol+/kg")
        mg = sample.get(param, "mg/kg")
        kg = sample.get(param, "kg/ha")
        if _numeric(cmol) and _numeric(mg):
            unit_checks += 1
            expected_mg = cmol.value * UNIT_TRIPLET_EQ[element]
            if not _within_relative(mg.value, expected_mg, UNIT_TOLERANCE):
                failures.append(_failure(sample_id, "unit_triplet", f"{param} / mg/kg",
                                         mg.value, round(expected_mg, 6)))
        if _numeric(mg) and _numeric(kg) and factor is not None:
            unit_checks += 1
            expected_kg = mg.value * factor
            if not _within_relative(kg.value, expected_kg, UNIT_TOLERANCE):
                failures.append(_failure(sample_id, "unit_triplet", f"{param} / kg/ha",
                                         kg.value, round(expected_kg, 6)))
    if unit_checks:
        checks += 1

    # ---- charge balance --------------------------------------------------
    cec = sample.get("Total Cation Exchange Capacity", "cmol+/kg")
    cation_values = [sample.get(exchangeable[element], "cmol+/kg") for element in CATIONS]
    if _numeric(cec) and all(_numeric(value) for value in cation_values):
        checks += 1
        total = sum(value.value for value in cation_values)
        if not _within_relative(cec.value, total, CHARGE_TOLERANCE):
            failures.append(_failure(sample_id, "charge_balance",
                                     "Total Cation Exchange Capacity / cmol+/kg",
                                     cec.value, round(total, 6)))

    # ---- base saturation -------------------------------------------------
    bs_checks = 0
    if _numeric(cec) and cec.value > 0:
        for element in CATIONS:
            reported = sample.get(bs_params[element], "%")
            cmol = sample.get(exchangeable[element], "cmol+/kg")
            if _numeric(reported) and _numeric(cmol):
                bs_checks += 1
                expected = cmol.value / cec.value * 100.0
                if abs(reported.value - expected) > BS_TOLERANCE:
                    failures.append(_failure(
                        sample_id, "base_saturation", f"{bs_params[element]} / %",
                        reported.value, round(expected, 4)))
    if bs_checks:
        checks += 1

    # ---- plausibility ----------------------------------------------------
    checks += 1
    for (param, unit), result in sample.results.items():
        row = f"{param} / {unit}"
        raw = (result.raw or "").strip()
        value = result.value
        if result.status == "unreadable":
            failures.append(_failure(sample_id, "plausibility", row, raw,
                                     "a readable reading"))
        if value is not None and value < 0:
            failures.append(_failure(sample_id, "plausibility", row, value, ">= 0"))
        if value is not None and value > max_reading:
            failures.append(_failure(sample_id, "plausibility", row, value,
                                     f"<= {max_reading:g}"))
        if raw.startswith("<"):
            if result.status != "below_lor" or value is not None:
                failures.append(_failure(sample_id, "plausibility", row, value,
                                         "below LOR, not a number"))
        if raw in _NULLISH:
            if value is not None:
                failures.append(_failure(sample_id, "plausibility", row, value,
                                         "missing/null, not a number"))
        if _RAW_NUMBER_RE.match(raw):
            parsed_raw = float(raw)
            if parsed_raw < 0:
                failures.append(_failure(sample_id, "plausibility", row, parsed_raw, ">= 0"))
            if parsed_raw > max_reading:
                failures.append(_failure(sample_id, "plausibility", row, parsed_raw,
                                         f"<= {max_reading:g}"))

    # Keep one failure per (check, row) if a raw and parsed check both fired.
    deduped: list[dict] = []
    seen: set[tuple] = set()
    for failure in failures:
        key = (failure["check"], failure["row"], failure["value"], failure["expected"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(failure)
    out = {"sample": sample_id, "status": "ok" if not deduped else "failed",
           "checks": checks}
    if deduped:
        out["failures"] = deduped
    return out


def verify_coa(csv_path, mods, coa=None) -> dict:
    """Verify every sample in one canonical CSV; returns per-sample results."""
    if coa is None:
        coa = mods.eal.read_coa(str(csv_path))
    samples = [
        verify_sample(sample, mods, sample.sample_id, _sample_factor(sample, mods))
        for sample in coa.samples
    ]
    return {
        "status": "failed" if any(sample["status"] == "failed" for sample in samples) else "ok",
        "samples": samples,
    }
