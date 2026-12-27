# Changelog

All notable changes to Pinax are recorded here. The project follows a simple
`MAJOR.MINOR.PATCH` scheme while in early `0.x` releases.

## [Unreleased]

### Added

- **Deterministic soil capability pack** (`packs/soil/`, `agents/soil-reader/`):
  a soil certificate becomes one finding per sample with the amendment program,
  named rule codes/text and `ideal_ppm` computed by the external
  [`soilengine`](https://github.com/RegeneratusLabs/soilengine) (`PINAX_SOIL_DIR`).
  It takes no model slot, starts no process and needs no model download.
- **Soil certificate ingest ladder**: `data.coa_csv` / `data.parameters` (rung
  0), stdlib `.xlsx` (layout A/B, repeated parameter names by unit, `< 10` and
  `---` preserved), text-layer `.pdf` via `pdftotext -layout` with no-text-layer
  and column-mismatch refusals, and an operator-transcription seam for scans
  and phone photos (no vision path yet).
- **Soil arithmetic gate** before any program: unit triplets (per-sample derived
  kg/ha factor when enough pairs exist), charge balance, base saturation and
  plausibility; a failed sample is refused with the offending row and gets no
  program. Plant-tissue tests are refused, not coerced.
- **Harness skills**: agent manifests can declare prose `skill` references from
  a `PINAX_SKILLS_DIR` tree (default `<root>/skills`); the field-report system
  prompt receives a `DOMAIN SKILL` block while the eight evidence rules and
  evidence packet stay unchanged. The MIT-licensed soil skill is vendored under
  `skills/soil/soil-amendment-engine/SKILL.md` for clean-clone boot.
- **Deterministic stages without a bundle**: `model.family=none` agents and
  stages that omit `bundle`; no model slot is taken, no process starts or stops
  and an open reader is not evicted.
- **Portable soil skill**: the vendored MIT `soil-amendment-engine` skill is
  Pinax-first (evidence-packet narration after `soil.read`) and reusable in
  other agent harnesses. The skill folder and [`skills/README.md`](skills/README.md)
  document the prose-only boundary, the engine-tool contract (Pinax stage,
  Hermes tools, or a wrapper around the `soilengine` CLI) and the MIT copies.

### Fixed

- A pack with no processes no longer reclaims/ejects an open reader before its
  early return.
- Replaced a host-specific skills symlink with the vendored skill so a clean
  checkout boots all four shipped agents.

### Validation

- `./scripts/check` passes with 215 tests when the public `soilengine` checkout
  is beside the repo (190 with 5 skipped in CI without it), including soil
  ingest, gate, stage, skill injection, server acceptance, clean-clone boot and
  the portable skill docs; compileall/web syntax/diff checks pass.

## [0.1.0] — 2026-12-26

Initial public release.

### Added

- **Capability shelf** and embedded readers for AUGURY, Phyllomancy and
  OrgStandardsBot pack manifests, with explicit model-pack installs and
  verification.
- **Fieldbook** cases with typed data points, uploaded photos, staged local
  analysis, evidence-linked field reports, and facts-only degradation.
- **Reporting harness** for structured small-model reports, deterministic
  collation, briefing synthesis and grounded feedback.
- **Single model slot** serializing case stages, briefings, evaluations and
  interactive readers on constrained hardware.
- **Role + priority model selection** with managed local runtimes, prestaged
  vLLM models, an opt-in ModelBest provider manifest, and the explicit
  `PINAX_REMOTE_ROLES` egress gate with fail-closed overrides.
- **Evaluation subsystem** with deterministic metrics, validated model
  reviews, self-review disclosure and honest deterministic-only fallback.
- **Synthetic benchmark corpus** (18 scenarios), isolated runner, fake-model
  tests and sanitized live baselines.
- **Deployment scaffold**: systemd unit, environment-file examples, backup
  script, startup reconciliation, Tailscale Serve guidance and trusted proxy
  Host allowlist.
- **Web shell** (no build step) with Fieldbook, Agents, Briefings and
  Evaluations views, plus a responsive mobile layout.
- Full test/check script, GitHub Actions CI on Python 3.10/3.12, harness and
  deployment docs.

### Validation notes

- The local high-end vLLM model (MiniCPM-V 4.7 35B-A3B) and local curator
  weights still require a GPU target box for startup validation.
- A live ModelBest API baseline exists for the testing profile; the judge and
  candidate are the same model, so its scores are self-review only.
