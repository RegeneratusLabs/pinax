# Soil amendment engine skill

**Pinax-first, portable across agent harnesses.** This directory is a complete
skill unit for turning an EAL soil certificate of analysis into a deterministic
amendment program with named rule codes. It is MIT licensed; keep
[`LICENSE`](LICENSE) with it when you copy it.

The skill is **prose, register and routing only**. It does not contain the
arithmetic: every number comes from the separate deterministic
[`soilengine`](https://github.com/RegeneratusLabs/soilengine). Make sure the
target harness exposes that engine as a tool (or, in Pinax, runs the `soil.read`
stage).

## Files

| File | Purpose |
| --- | --- |
| [`SKILL.md`](SKILL.md) | The skill text: when to use it, the never-calculate rule, the certificate traps, the physical basis and the profile layer. |
| [`LICENSE`](LICENSE) | MIT licence for this skill text. |
| `README.md` | This page: ports, engine-tool contract and installation notes. |

The engine and its default profile are not bundled here. `soilengine/` and
`profiles/default.json` live in the separate
[`RegeneratusLabs/soilengine`](https://github.com/RegeneratusLabs/soilengine)
repository.

## In Pinax (the primary target)

No tool call is required in a Pinax report turn. The shipped
`agents/soil-reader/agent.json` declares `"skill": "soil/soil-amendment-engine"`
and the deterministic `soil.read` stage. The stage runs the ingest ladder,
arithmetic gate and engine, and puts the results in each finding's `data`
(`sample`, `source`, `verify`, `rule_codes`, `rule_text`, `program`,
`ideal_ppm`); those values are collected into `S:` evidence. The skill then
narrates only that evidence packet.

Pinax resolves skills from `PINAX_SKILLS_DIR` (default `<root>/skills`) with
the `<category>/<skill>/SKILL.md` layout. This repository vendors its default
tree, so a clean checkout boots all shipped agents. At most 12,000 characters
of a skill are injected (files over 16,000 characters are refused at load); a
case may carry at most three distinct skills and more are refused with a log
line. See [`skills/README.md`](../../README.md).

## In another agent harness

1. Copy or link this directory into the target harness's skills directory,
   keeping the `soil/soil-amendment-engine/` path and the `LICENSE` file.
2. Expose the deterministic engine as a tool the agent can call. Do not let the
   model calculate, adjust or estimate a rate itself.
3. Keep the skill's one rule: quote only engine/tool output. A figure that is
   not in the tool result is not a number you may state.

### Engine-tool surfaces

| Harness | Surface |
| --- | --- |
| Pinax | `soil.read` stage, automatic for a `soil_test` item (no tool call) |
| Hermes soil plugin | `soil_amendment` / `soil_test_read` tools returning JSON |
| Any other harness | a tool or MCP wrapper around `python -m soilengine.cli <coa.csv> --json ...` |

A wrapper around the engine CLI can run, from the `soilengine` checkout:

```bash
python -m soilengine.cli certificate.csv --json \
    --crop "Ginger" --system regenerative --profile default
```

The JSON carries the per-sample parsed analysis and `recommendation` (the
amendment program, requirements and flags). The Hermes plugin tools also map
each fired code to its profile wording as `rule_codes` / `rule_text`; a custom
wrapper should return the same fields when it can, or pass through only the
numbers the CLI actually printed. The skill never needs to parse a PDF or
spreadsheet itself.

If the harness has **no engine tool**, ask the operator to run the engine (or
paste its JSON), or refuse the request. An unreadable figure is a question, not
a guess.

### Scan and photograph route

Pinax v1 ingests `.xlsx` and text-layer `.pdf` certificates; a scan or phone
photo requires operator transcription into the canonical CSV shape first and is
otherwise refused as `vision_unreadable`. In another harness use its supported
transcription/vision route to produce the canonical certificate CSV, pass that
to the engine tool, and tell the operator which figures came from an image.
Transcription is not analysis.

## Limits

The skill does not schedule applications, does not produce a pH or
lime-requirement model, and keeps plant tissue and sap tests refused rather
than coerced. Profiles are the deployment layer: product names, ceilings,
target levels, wording and units live in `profiles/<name>.json`; pass a profile
name from the deployment, not a filesystem path chosen by the model.
