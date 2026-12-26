# Pinax evaluation corpus and benchmark

`eval/` contains the synthetic benchmark corpus and committed reference
snapshots. It never contains real field data, provider keys or private farmer
information; put any private/real fixtures under the gitignored
`eval/private/` directory and benchmark outputs under the gitignored
`eval/results/`.

## Scenarios

`eval/scenarios/*.json` are schema v1 synthetic evidence packets:

```json
{
  "schema": 1,
  "id": "briefing-conflicting-metrics",
  "kind": "briefing",
  "title": "...",
  "agent_ids": ["a", "b"],
  "evidence": {"F:...": {"id": "F:...", "type": "fact", "agent": "a",
                          "text": "...", "values": [1.2, 2]}}
}
```

- `kind`: `briefing` (needs `agent_ids`) or `field` (item/stage/derived evidence).
- Evidence ids are `F:` facts, `R:` reports, `S:` stage results, `I:` items and
  `D:` derived intake. `type` is one of `fact`, `report`, `item`, `stage`,
  `derived`; `values` are the numbers a grounded synthesis may quote.
- The corpus has 18 scenarios: six briefing shapes (single agent, multi-agent,
  conflicting metric directions, stale agent, empty period, errors with
  feedback follow-up), six field shapes (soil test + note, sparse evidence,
  stage with caveats, contract action citation, case-id/date quoting,
  multi-item, plus a refused stage), and five adversarial variants
  (unsupported number, unknown evidence, cross-agent feedback, bad confidence,
  wrong field action citation).

All scenarios are synthetic and de-identified. Validate with `load_scenarios`
or simply run the benchmark: every file is validated before any model starts.

## Runner

```bash
python3 -m pinax.benchmark [--root PATH] [--scenarios DIR] [--out DIR]
                           [--model ID] [--judge ID] [--tag NAME]
```

The runner:

- selects the candidate with the `curator` role and the judge with the
  `evaluator` role through the same priority, `PINAX_REMOTE_ROLES`, API-key
  and availability gates as the hub; `--model`/`--judge` are fail-closed
  overrides (a rejected override exits 2 and writes nothing);
- starts/stops managed models through the same Supervisor and
  single-model-at-a-time ordering, with a temporary log directory;
- runs scenarios through the same `synthesise` + grounding validators as
  production, and judges with the same review prompt/validator as the
  evaluation job;
- writes **no** `data/briefings`, `data/cases`, `data/evaluations` or
  `data/logs` entries;
- writes `benchmark-<UTC>[-tag].json` and `.md` to `eval/results/` (gitignored).

No candidate model available (and no `--model` override) is reported honestly
as an `unavailable` scoreboard, exit 0. A judge that is unavailable or returns
invalid blocks leaves deterministic metrics plus a reason; it never fabricates
scores. When the judge and candidate are the same model, every affected record
has `same_as_target_model` / `self_review_caveat: true` and the markdown and
JSON carry the self-review caveat: this is a self-check, not an independent
judge. That applies to the ModelBest testing profile (curator and evaluator are
the same API model) and to a single local high model used for both roles.

## Baselines

`eval/baselines/` holds small, committed snapshots:

- `environment.{json,md}` — the honest unrun benchmark baseline from the
  development host: no GPU/vLLM/local model weights, no ModelBest key, engine
  checkouts present; lists the checks that must run on the target box.
- `fake-model-smoke.{json,md}` — output of the runner against a synthetic
  stdlib fake candidate/judge. It proves the runner, validators and self-review
  caveat; it is **not** a model-quality baseline.
- `modelbest-api-2026-12-26.{json,md}` — live ModelBest MiniCPM5-15B-A2.5B run
  on the 18 synthetic scenarios in the testing profile (`curator` +
  `evaluator` both API): 16 synthesised, 2 partial, 0 facts-only, 0 errors; all
  18 reviewed. The judge is the same model, so scores are **self-review** and
  not independent quality evidence. Evidence-packet values now match their
  prose numbers, and prompt ID-prefix guidance was clarified before this run.
- `real-engines-2026-12-26.json` — sanitized summary of real engine **stages**
  run through the hub on this dev host (AUGURY Parkinsonia `ok` 21.9 s,
  Phyllomancy Late blight `ok` 40.2 s, OrgStandardsBot citation-verifier
  refusal 48.2 s). No curator model was installed, so the field reports were
  facts-only; raw photos/evidence remain local in ignored `eval/private/`.

Live baselines (run where available, copied here only if small and free of
secrets/private data):

```bash
# local production (after staging weights / vLLM on the target box)
python3 -m pinax.benchmark --root /opt/pinax --tag local-high
# limited-hardware testing profile, only with explicit operator key/role opt-in
PINAX_REMOTE_ROLES=curator,evaluator PINAX_MODELBEST_API_KEY="$KEY" \
  python3 -m pinax.benchmark --root /opt/pinax --tag modelbest-api
# local curator + remote evaluator
PINAX_REMOTE_ROLES=evaluator PINAX_MODELBEST_API_KEY="$KEY" \
  python3 -m pinax.benchmark --root /opt/pinax --tag local-curator-api-judge
```

Do not commit keys, private scenarios or bulky results. `eval/private/` and
`eval/results/` are ignored.
