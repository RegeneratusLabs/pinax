# Pinax benchmark — modelbest-api-2026-12-26-v2

Generated: 2026-12-26T07:50:40.976875Z  
Environment: Python 3.12.3, Linux x86_64, 6 CPU(s)
Candidate (curator): minicpm5-15b-a2-5b — `role curator, priority 300: remote provider configured`
Judge (evaluator): minicpm5-15b-a2-5b — `role evaluator, priority 300: remote provider configured`
Remote roles allowed: curator, evaluator

> **Self-review caveat:** the judge and candidate are the same model in 18 scenario(s). Those scores are a self-check, not an independent judge, and must not be read as independent evaluation.

## Summary

| Scenarios | synthesised | partial | facts-only | error | unavailable | judged | self-review |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 18 | 16 | 2 | 0 | 0 | 0 | 18 | 18 |

## Scenarios

| Scenario | Kind | Status | Attempts | Kept | Dropped | Judge | Scores g/e/c/u | Self-review |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `adversarial-briefing-bad-confidence` | briefing | synthesised | 1 | 5 | 0 | complete | 5/5/5/4 | yes |
| `adversarial-briefing-cross-agent-feedback` | briefing | synthesised | 1 | 8 | 0 | complete | 5/5/4/4 | yes |
| `adversarial-briefing-unknown-evidence` | briefing | synthesised | 1 | 6 | 0 | complete | 5/5/5/4 | yes |
| `adversarial-briefing-unsupported-number` | briefing | synthesised | 1 | 6 | 0 | complete | 5/5/5/5 | yes |
| `adversarial-field-wrong-action-citation` | field | synthesised | 2 | 6 | 1 | complete | 5/5/5/5 | yes |
| `briefing-conflicting-metrics` | briefing | synthesised | 1 | 7 | 0 | complete | 5/5/4/4 | yes |
| `briefing-empty-period` | briefing | synthesised | 1 | 8 | 0 | complete | 5/5/5/4 | yes |
| `briefing-errors-feedback` | briefing | synthesised | 1 | 6 | 0 | complete | 5/5/4/4 | yes |
| `briefing-multi-agent` | briefing | synthesised | 1 | 6 | 0 | complete | 5/5/5/5 | yes |
| `briefing-single-agent` | briefing | synthesised | 1 | 6 | 0 | complete | 5/5/5/4 | yes |
| `briefing-stale-agent` | briefing | synthesised | 1 | 4 | 0 | complete | 5/5/5/4 | yes |
| `field-case-id-date-quoting` | field | partial | 2 | 4 | 3 | complete | 5/5/5/4 | yes |
| `field-contract-action-citation` | field | synthesised | 1 | 7 | 0 | complete | 5/5/5/5 | yes |
| `field-multi-item` | field | partial | 2 | 4 | 5 | complete | 5/5/5/4 | yes |
| `field-refused-stage` | field | synthesised | 1 | 5 | 0 | complete | 5/5/5/5 | yes |
| `field-soil-test-note` | field | synthesised | 1 | 5 | 0 | complete | 5/5/5/5 | yes |
| `field-sparse-evidence` | field | synthesised | 1 | 5 | 0 | complete | 5/5/5/5 | yes |
| `field-stage-caveats` | field | synthesised | 1 | 8 | 0 | complete | 5/5/5/5 | yes |

## Notes

- Results are synthetic scenario runs; no production briefing, case or evaluation store is written.
- Kept/dropped counts come from the same grounding validators used for production synthesis.
- Facts-only or errored targets receive no model review.
- Judge scores are only present when an evaluator model was eligible and returned grounded blocks.
