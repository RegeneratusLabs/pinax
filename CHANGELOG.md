# Changelog

All notable changes to Pinax are recorded here. The project follows a simple
`MAJOR.MINOR.PATCH` scheme while in early `0.x` releases.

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
