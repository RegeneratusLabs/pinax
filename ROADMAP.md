# Roadmap

Pinax is usable now as a local fieldbook and reporting harness. This roadmap
records the next steps toward a robust public project; it is a direction, not
a promise of dates. See [docs/harness.md](docs/harness.md) and
[docs/deployment.md](docs/deployment.md) for what is implemented today.

## Near term

1. **Validate the local production profile on the target GPU box.**
   Stage MiniCPM-V 4.7 35B-A3B and its optional 1B smaller-box sibling, verify
   vLLM startup and memory use, then publish local benchmark baselines. Local
   remains the default; no remote fallback is automatic.
2. **Real-world field validation.** Run the capability stages on more real
   photos, soil certificates (Excel, text-layer PDF, then transcription), and
   standards questions, capture sanitized evidence packets as scenarios, and
   collect feedback from farmers and consultants. The deterministic soil
   reader and its arithmetic gate are now in place; a vision rung for scans is
   only a seam.
3. **Independent evaluation.** Add an independent local judge or a
   human-scored rubric so quality claims are not based on self-review. Keep
   deterministic grounding metrics separate from subjective scores.
4. **Deployment polish.** Target-box service validation, backup/restore drill,
   upgrade notes, and clear operator runbooks for local-only and optional
   remote-evaluator profiles.

## Later

- **Multi-user / authentication** with per-grower isolation, then a SQLite or
  similar store when file-backed stores become the bottleneck.
- **Offline field entry**: mobile-friendly capture and sync/export for
  intermittent connectivity.
- **Provider resilience**: bounded rate-limit handling, optional local
  fallback policy, and clearer cost/latency reporting.
- **Rich fieldbook** features: photo management, case export/import, and
  longitudinal comparisons across seasons.
- **More capability packs and model manifests** contributed by the community,
  each validated against the pack/manifest contracts.

## Non-goals for now

- Uploading raw case photos or private field data to a provider by default.
- Background model downloads or silently switching to a remote model.
- Replacing the capability engines; Pinax wraps them as independent projects.
