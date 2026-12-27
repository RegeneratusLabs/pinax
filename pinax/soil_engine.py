"""Bridge to the external, deterministic soil engine.

The engine is standard-library Python at ``PINAX_SOIL_DIR`` (default
``../soilengine`` beside the Pinax checkout).  Pinax never re-implements
agronomy: it loads the engine and passes through the numbers it computes.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

_REQUIRED = ("soilengine/cli.py", "profiles/default.json")
_LOCK = threading.RLock()
_LOADED: dict[str, SimpleNamespace] = {}


class SoilEngineError(RuntimeError):
    """The external soil engine is missing or crashed while being loaded."""


def soil_engine_dir(root) -> Path:
    env = os.environ.get("PINAX_SOIL_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return (Path(root) / ".." / "soilengine").resolve()


def load_soilengine(root) -> SimpleNamespace:
    """Import the engine modules from the resolved engine checkout."""
    engine = soil_engine_dir(root)
    key = str(engine)
    with _LOCK:
        if key in _LOADED:
            return _LOADED[key]
        missing = [rel for rel in _REQUIRED if not (engine / rel).is_file()]
        if missing:
            raise SoilEngineError(
                f"the soil engine at {engine} is missing " + ", ".join(missing)
                + " (set PINAX_SOIL_DIR to the soilengine checkout)"
            )
        # A test or deployment may point PINAX_SOIL_DIR at another copy; never
        # mix modules imported from a different engine directory.
        existing = sys.modules.get("soilengine")
        if existing is not None:
            current = os.path.realpath(getattr(existing, "__file__", "") or "")
            wanted = os.path.realpath(str(engine / "soilengine" / "__init__.py"))
            if current != wanted:
                for name in [n for n in sys.modules
                             if n == "soilengine" or n.startswith("soilengine.")]:
                    del sys.modules[name]
        if key not in sys.path:
            sys.path.insert(0, key)
        try:
            import soilengine.eal as eal
            import soilengine.physical as physical
            import soilengine.profile as profile
            import soilengine.recommend as recommend
            import soilengine.soil as soil
            import soilengine.constants as constants
        except Exception as exc:  # noqa: BLE001 - an import failure is an engine error
            raise SoilEngineError(f"could not import soilengine from {engine}: {exc}") from exc
        modules = SimpleNamespace(
            engine_dir=engine, eal=eal, physical=physical, profile=profile,
            recommend=recommend, soil=soil, constants=constants,
        )
        _LOADED[key] = modules
        return modules


def _context(mods, case: dict, options: dict):
    """Build the engine Context from the case and stage options."""
    opts = options or {}
    ctx_cls = mods.recommend.Context
    kwargs = {
        "crop": str(case.get("crop") or opts.get("crop") or ""),
        "crop_class": opts.get("crop_class") or "generic",
        "production_system": opts.get("system") or "regenerative",
        "certification": str(opts.get("certification") or ""),
        "is_legume": bool(opts.get("is_legume", False)),
        "area_ha": opts.get("area_ha"),
        "has_fertigation": bool(opts.get("has_fertigation", False)),
        "has_foliar": bool(opts.get("has_foliar", False)),
        "foliar_handles_wettable": bool(opts.get("foliar_handles_wettable", True)),
        "copper_fungicide_history": bool(opts.get("copper_fungicide_history", False)),
        "compost_available": bool(opts.get("compost_available", False)),
        "budget_constrained": bool(opts.get("budget_constrained", False)),
    }
    return ctx_cls(**kwargs)


def load_profile(mods, options: dict):
    name = (options or {}).get("profile") or "default"
    if not isinstance(name, str) or not name.strip():
        raise SoilEngineError("stage.options.profile must be a profile name")
    profile = mods.profile.load_profile(name.strip(), allow_path=True)
    if not profile.raw:
        detail = "; ".join(profile.warnings) or f"profile {name!r} is empty"
        raise SoilEngineError(f"could not load soil profile {name!r}: {detail}")
    return profile


def code_text_map(mods, rec, profile) -> dict:
    """Every rule code that fired, with the wording a narrative layer should use."""
    out: dict[str, str] = {}
    for flag in list(rec.flags) + list(rec.ratio_flags):
        out[flag["code"]] = flag.get("text") or flag["code"]
    for amendment in rec.amendments:
        for code in amendment.rule_codes:
            if code in out:
                continue
            text = profile.message(code) if profile is not None else None
            if text:
                out[code] = text
            else:
                out[code] = "; ".join(n for n in amendment.notes if n) or (
                    f"{amendment.element}: {amendment.product} required for this element."
                )
    return out


def analyse_sample(mods, sample, profile, case: dict, options: dict):
    ctx = _context(mods, case, options)
    factor = (options or {}).get("factor")
    if factor is not None:
        try:
            factor = float(factor)
        except (TypeError, ValueError) as exc:
            raise SoilEngineError("stage.options.factor must be a number") from exc
    analysis = mods.soil.analyse_sample(
        sample, profile, crop_class=ctx.crop_class, ppm_to_kgha=factor,
    )
    rec = mods.recommend.recommend(analysis, ctx, profile)
    return analysis, rec


def program_summary(rec) -> list[dict]:
    return [{
        "step": amendment.step,
        "product": amendment.product,
        "element": amendment.element,
        "element_pct": amendment.element_pct,
        "deficit_ppm": amendment.deficit_ppm,
        "kg_ha": amendment.product_kg_ha,
        "kg_ha_uncapped": amendment.product_kg_ha_uncapped,
        "capped": amendment.capped,
        "ca_ppm_supplied": amendment.ca_ppm_supplied,
        "deferred_ppm": amendment.deferred_ppm,
        "rule_codes": list(amendment.rule_codes),
    } for amendment in rec.amendments]


def ideal_ppm_targets(analysis, profile) -> dict:
    out: dict = {}
    if profile is not None:
        for key, value in (profile.ideal_ppm or {}).items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                out[key] = value
    for element, cation in analysis.cations.items():
        if cation.ideal_ppm_max is not None:
            out[element] = cation.ideal_ppm_max
    return out


#: Parameter names the soil engine reads plus the wider EAL certificate
#: vocabulary seen in real synthetic fixtures.  PDF ingestion flags anything
#: outside this set as ``pdf_unknown_parameter`` without refusing the file.
KNOWN_PARAMETERS = frozenset({
    "Aluminium", "Aluminium - Exchangeable", "Ammonium-N - KCl extractable",
    "Basic Colour", "Basic Texture", "Boron",
    "Boron - CaCl2 extractable", "Calcium", "Calcium/Magnesium Ratio",
    "Carbon - Total", "Cobalt", "Copper", "Copper - DTPA", "Depth",
    "Electrical Conductivity",
    "Estimated Organic Matter", "Exchangeable Calcium", "Exchangeable Magnesium",
    "Exchangeable Potassium", "Exchangeable Sodium", "Hydrogen", "Iron - DTPA",
    "Magnesium", "Manganese - DTPA", "Maximum Soil Chloride Estimate",
    "Mehlich Phosphorus", "Molybdenum", "Nitrate-N - KCl extractable",
    "Nitrogen - Total", "Other Bases", "Paramagnetism", "pH (H2O)",
    "Phosphorus", "Phosphorus - Bray 2", "Potassium", "Sample Depth",
    "Sampling Depth", "Silicon - CaCl2 extractable", "Sodium - ESP",
    "Soluble Calcium", "Soluble Magnesium", "Soluble Phosphorus",
    "Soluble Potassium", "Sulfur", "Sulfur - KCl extractable", "Total Carbon",
    "Total Cation Exchange Capacity", "Zinc", "Zinc - DTPA",
})
