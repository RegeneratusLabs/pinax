---
name: soil-amendment-engine
description: Turn a soil test into an amendment program with rule codes.
license: MIT
---
# Soil amendment engine

> **Pinax first:** in Pinax the `soil.read` stage has already loaded the certificate,
> checked it and run the engine. This skill then narrates only the numbers in the
> soil-reading evidence packet. There are no `soil_amendment`, `read_file` or
> `vision_analyze` tools in a Pinax report turn, and an untranscribed scan is refused
> before it becomes evidence.

## When to Use

- A soil test (EAL certificate of analysis, CSV) needs turning into an amendment program.
- Any question about base saturation, cation exchange capacity, mineral deficits, or
  product application rates for a soil test.
- Someone asks why a rate came out the way it did, or wants a soil test read.
- Configuring a deployment's product table or target levels.

## Using this skill in another agent harness

The same skill is portable. Pinax needs no tool call because its `soil.read` stage runs
the engine for the case; another harness reaches the deterministic engine through a
tool instead. The skill itself never computes.

| Harness | How the deterministic engine is reached |
|---|---|
| Pinax | `soil.read` stage (automatic; `agents/soil-reader/agent.json`) |
| Hermes soil plugin | `soil_amendment` / `soil_test_read` tools (JSON) |
| Any other harness | a tool or MCP wrapper around `python -m soilengine.cli <coa.csv> --json ...` from [`RegeneratusLabs/soilengine`](https://github.com/RegeneratusLabs/soilengine) |

If the harness has **no engine tool**, do not calculate a program: ask the operator to
run the engine (or paste its JSON), or refuse the request. See `README.md` in this
directory for the full engine-tool contract and installation notes.

## The one rule that matters

**Never calculate these numbers yourself.** In Pinax the `soil.read` stage has already
loaded the test and run the engine; narrate what the soil-reading evidence returns. In
another harness, call its soilengine tool and narrate only that result. The engine does
the arithmetic and applies the ceilings. A language model doing this in its head gets
it wrong, because several of the rules are counter-intuitive and one of them is an
ordering dependency.

## Where the numbers come from

In Pinax, the soil stage returns one finding per sample. Its data carries `sample`,
`source`, `verify`, `rule_codes`, `rule_text`, `program` and `ideal_ppm`, and those
values are collected into the `S:` evidence. Write prose only from those values.
`rule_text` gives the wording behind each rule code; the program lines carry product
rates, ceilings and `deferred_ppm`. If a number is not in the evidence packet, do not
state it.

In another harness, the engine tool returns JSON per sample: the parsed analysis and
requirements, a `recommendation` with the amendment program and flags, and (when the
wrapper provides them, as the Hermes tools do) `rule_codes` and `rule_text`. Quote only
values that are in that result.

## When the report is a scan or a photograph

Pinax v1 ingests `.xlsx` and text-layer `.pdf` certificates. A scan or phone photo
needs operator transcription into the canonical CSV shape before the stage will accept
it. Without that transcription the item is refused as `vision_unreadable`, and no
program is computed. In another harness, use its supported transcription or vision
route to produce the canonical certificate CSV, then pass that CSV to the engine tool.

- **Never guess a figure from an image.** A figure that cannot be read is a question,
  not a plausible guess.
- **Say which numbers came from an image.** A Pinax-transcribed item carries
  `source: "vision"`; otherwise tell the operator which figures were image-transcribed.
  Decimal points, thousands separators and `<` signs are what transcription misses.
- **Ask for the missing transcription or values**, not for a different engine or a
  hand-calculated program.

## What the engine guarantees

- **Phosphorus before calcium.** A combined P/Ca source carries about 20% calcium, so
  calcium is netted against it. Calculating calcium first over-applies it.
- **Total calcium is capped per year** across all sources. The excess is returned as
  `deferred_ppm` and flagged, never dropped.
- **Per-product annual ceilings** are enforced (lime, gypsum, soft rock, potassium
  sulfate, trace sulfates, and so on). Anything capped is marked `capped: true`.
- **Sulfur and calcium supplied by one input are deducted from the next requirement.**
- **Rule codes are named, not numbered**, and `rule_text` gives the wording.

## Soil-test traps the engine already handles

1. **Two report layouts.** One keys on an internal Report ID, one is method-first with
   a single sample and no Report ID. Both parse.
2. **Parameter names repeat within a file.** `('Calcium','%')` is a base saturation;
   `('Calcium','mg/kg')` is a total acid-extractable reserve. Keys are `(name, unit)`.
   Reading the reserve as the base saturation (or vice versa) is a silent, large error.
3. **`< 2` is not zero.** Below-LOR results are kept with their status; LOR/2 is used
   only for balance arithmetic.
4. **Molybdenum and cobalt on a total-acid pack are reserves**, tens of ppm, not
   comparable with an available-test target. They return `status: reserve_only` and no
   deficit. Do not report them as deficient or adequate.
5. **Sodium and aluminium are excesses**, never deficiencies. They appear in the base
   saturation table, never in the deficit table.
6. **Silicon usually has no product**, so the deficit is reported without a rate.

## The physical basis (do not turn this back into a constant)

The ppm → kg/ha conversion is **derived per sample**, not fixed:

```
kg/ha = ppm x sampling_depth(m) x bulk_density(t/m3) x 10
```

Bulk density **falls as clay content rises** (clay aggregates, so it holds less mass
per unit volume). A light sandy soil therefore needs MORE product per ppm than a clay.
Do not "correct" this in the other direction.

At 15 cm this gives: sand 2.475, sandy soil 2.325, loam 2.250, clay loam 2.175,
clay 2.025. Historical fixed constants were 2.5 and 2.24 (bulk densities 1.67 and
1.49); pass `factor` to reproduce one of those, but do not reinstate it as a default.

Two depth hazards are flagged rather than hidden: a **deep or subsoil sample** gives a
large factor that would badly overstate an amendment to the working layer
(`depth_atypical`), and an **unqualified number** like `150` is interpreted by
magnitude (`depth_unit_inferred`). Both need a human eye.

## Profiles - the deployment layer

Everything a deployment changes lives in a JSON profile, not in code:

```
profiles/default.json
  branding            report title, subtitle, disclaimer
  ideal_ppm           target soil levels
  base_saturation_by_tec   target base saturations per exchange-capacity band
  high_k_tec_overrides     potassium target for high-K crops
  max_kg_ha_yr        per-product annual ceilings
  product_selections  which product is chosen for each situation
  messages.codes      wording for every rule code
  thresholds          pH cut-offs, ratio tolerances, alert levels
  bulk_density_by_texture
```

To rebrand or switch supplier: copy the default profile, change the product names and
analysis percentages under `product_selections` and `max_kg_ha_yr`, add any new
products to both, and edit `messages.codes`. No code changes. Select it with the
`profile` value under the agent's `stage.options` in Pinax, the `profile` setting in
the Hermes plugin, or `--profile NAME` on the engine CLI. Pass a deployment profile
name, not a filesystem path chosen by the model.

Profiles are JSON rather than YAML so the package stays dependency-free.

## Provenance and integrity

- The shipped engine and profile contain **no vendor names or trademarks** - enforced
  by a test that scans both for brand strings. Keep it that way: put customer-facing
  product names in a profile, never in the engine.
- Ideal base saturations vary with exchange capacity, which is why a single "68%
  calcium" rule is wrong on a light soil.
- The rule wording in the shipped profile is generic agronomic text. If a deployment
  supplies wording from its own materials, that text is theirs and belongs in their
  profile.

## What ships with this skill

- `SKILL.md` — this file.
- `README.md` — installation and engine-tool notes for other agent harnesses.
- `LICENSE` — MIT; keep it with the skill when copying the directory.

The engine and default profile live in the separate
[`RegeneratusLabs/soilengine`](https://github.com/RegeneratusLabs/soilengine)
repository and are not bundled here.

## What this does not do

- No prose generation: it returns codes and wording, and the model writes the text.
- No product program scheduling: no seed treatments, foliar programs, tank-mix order
  or seasonal timing. It stops at the calculated soil requirement.
- No pH or lime-requirement modelling: pH only selects between a carbonate and a
  sulfate calcium source.
- Plant tissue and sap tests are a different problem with different units and targets
  and are refused, not coerced.
