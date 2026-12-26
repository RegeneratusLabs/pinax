# Pinax benchmark — fake-model-smoke

> **Fake-model smoke only.** The candidate and judge are a synthetic stdlib fixture,
> not a real model. Scores demonstrate the runner and validators; they are not model quality.

Generated: 2026-12-26T05:19:46.011881Z  
Environment: Python 3.12.3, Linux x86_64, 6 CPU(s)
Candidate (curator): fake-smoke-model — `role curator, priority 10: installed`
Judge (evaluator): fake-smoke-model — `role evaluator, priority 10: installed`
Remote roles allowed: none (local-only)

> **Self-review caveat:** the judge and candidate are the same model in 18 scenario(s). Those scores are a self-check, not an independent judge, and must not be read as independent evaluation.

## Summary

| Scenarios | synthesised | partial | facts-only | error | unavailable | judged | self-review |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 18 | 18 | 0 | 0 | 0 | 0 | 18 | 18 |

## Scenarios

| Scenario | Kind | Status | Attempts | Kept | Dropped | Judge | Scores g/e/c/u | Self-review |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `adversarial-briefing-bad-confidence` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `adversarial-briefing-cross-agent-feedback` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `adversarial-briefing-unknown-evidence` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `adversarial-briefing-unsupported-number` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `adversarial-field-wrong-action-citation` | field | synthesised | 1 | 2 | 0 | complete | 4/4/3/4 | yes |
| `briefing-conflicting-metrics` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `briefing-empty-period` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `briefing-errors-feedback` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `briefing-multi-agent` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `briefing-single-agent` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `briefing-stale-agent` | briefing | synthesised | 1 | 3 | 0 | complete | 4/4/3/4 | yes |
| `field-case-id-date-quoting` | field | synthesised | 1 | 2 | 0 | complete | 4/4/3/4 | yes |
| `field-contract-action-citation` | field | synthesised | 1 | 2 | 0 | complete | 4/4/3/4 | yes |
| `field-multi-item` | field | synthesised | 1 | 2 | 0 | complete | 4/4/3/4 | yes |
| `field-refused-stage` | field | synthesised | 1 | 2 | 0 | complete | 4/4/3/4 | yes |
| `field-soil-test-note` | field | synthesised | 1 | 2 | 0 | complete | 4/4/3/4 | yes |
| `field-sparse-evidence` | field | synthesised | 1 | 2 | 0 | complete | 4/4/3/4 | yes |
| `field-stage-caveats` | field | synthesised | 1 | 2 | 0 | complete | 4/4/3/4 | yes |

## Notes

- Results are synthetic scenario runs; no production briefing, case or evaluation store is written.
- Kept/dropped counts come from the same grounding validators used for production synthesis.
- Facts-only or errored targets receive no model review.
- Judge scores are only present when an evaluator model was eligible and returned grounded blocks.
