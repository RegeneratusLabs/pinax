# Testing Pinax

Pinax's runtime is stdlib Python and a no-build web shell. Tests use only
standard-library fake HTTP servers and temporary roots; they never call a real
engine, download model weights or contact a provider API.

## Prerequisites

- Python 3.10 or newer (CI runs 3.10 and 3.12; this dev host has 3.12).
- Node.js 20+ for `node --check web/app.js`.
- `git` for the diff hygiene check and `.gitignore` assertions.

No packages need installing for the check command. Playwright is optional,
development-only browser tooling. Soil ingest test cases import the external
[`soilengine`](https://github.com/RegeneratusLabs/soilengine) checkout
(`PINAX_SOIL_DIR`, default `../soilengine`) and skip with a message when it is
not present, so CI stays green offline. Clone it beside Pinax to exercise them
locally:

```bash
git clone https://github.com/RegeneratusLabs/soilengine.git ../soilengine
```

## One command

```bash
./scripts/check
```

It runs, in order:

1. `python3 -m unittest discover -s tests -v` — all unit and fake-provider tests.
2. `python3 -m compileall -q pinax tests clients` — byte-compiles every module.
3. `node --check web/app.js` — web shell syntax.
4. `git diff --check HEAD` (or `git diff --check` outside a commit) — whitespace
   and conflict-marker hygiene.

CI (`.github/workflows/ci.yml`) runs the same command on Python 3.10 and 3.12
with Node 20. CI deliberately runs **no** live models, engines, API keys or
network probes.

## Test map

| Area | Files |
| --- | --- |
| Reports, grounding validators, scheduling, legacy model selection | `tests/test_harness.py` |
| Egress policy, overrides, role availability, prestaged manifests | `tests/test_model_policy.py` |
| Grounding issue codes, synthesis stats, usage/latency metadata | `tests/test_grounding_codes.py` |
| Evaluation store, review validator, evaluation job and HTTP routes | `tests/test_evaluations.py` |
| Fieldbook, pipeline, remote-provider synthesis path (fake model) | `tests/test_pipeline.py` |
| Hub API, install/activate flows, HTTP security | `tests/test_server.py`, `tests/test_harness_server.py` |
| Pack/manifest validation | `tests/test_packs.py` |
| Process supervisor | `tests/test_supervisor.py` |
| Benchmark runner, fake candidate/judge, scenario validation | `tests/test_benchmark.py` |
| Scaffold, backup script, `.gitignore`, CI, `--root` CLI | `tests/test_ops.py` |
| Startup reconciliation and case-report lookup | `tests/test_reconcile.py` |
| Agent skill manifests, resolution, limits and native prompt injection | `tests/test_agents.py`, `tests/test_skill_prompt.py` |
| Soil ingest ladder (xlsx, text-layer PDF, scan seam) and arithmetic gate | `tests/test_soil_ingest.py`, `tests/test_soil_gate.py` |
| Deterministic `soil.read` stage, slot bypass, evidence numbers, server flow | `tests/test_soil_read.py`, `tests/test_pipeline.py`, `tests/test_server.py` |

Fake-provider tests start a loopback stdlib HTTP server in the test process.
They prove the request/response shape, role gating, secret handling and
degradation paths; they do not prove real model quality.

## Fake-model benchmark smoke

```bash
python3 -m unittest tests.test_benchmark -v
```

`tests/test_benchmark.py` creates a temporary root with a fake managed model
and a fake evaluator, runs the scenario corpus through the real runner, and
asserts that no production briefing/case/evaluation store is written.

To run the runner by hand against this checkout (it will report every scenario
as `unavailable` when no candidate is installed; that is an honest environment
snapshot, not a quality result):

```bash
python3 -m pinax.benchmark --root . --tag environment
```

Outputs go to `eval/results/` (gitignored) as JSON and markdown.

## Live checks (not run by CI)

### Local production / vLLM baseline

Requires the target GPU box, vLLM and staged weights (see
[deployment.md](deployment.md)):

```bash
export PINAX_HOME=/opt/pinax
export PINAX_VLLM=/opt/pinax/.venv/bin/vllm
python3 -m pinax.benchmark --root /opt/pinax --tag local-high
curl -s http://127.0.0.1:8100/api/harness | python3 -m json.tool
```

The benchmark candidate is the local high model (`minicpm-v-4-7-35b-a3b`,
priority 200) and the judge is the same model unless a different local
evaluator is staged; every such run is marked **self-review** in JSON and
markdown. Expect the 35B-A3B to need roughly 74 GB of GPU memory at 16k
context in bf16 (an estimate from the model catalog, not a measured guarantee)
plus KV-cache headroom.

### ModelBest API testing profile

Only with the operator's explicit key and role opt-in:

```bash
export PINAX_HOME=/opt/pinax
export PINAX_REMOTE_ROLES=curator,evaluator
export PINAX_MODELBEST_API_KEY='…from the secret store…'
python3 -m pinax.benchmark --root /opt/pinax --tag modelbest-api
```

The benchmark sends each synthetic scenario's evidence packet (and candidate
blocks + deterministic metrics for the judge) to ModelBest. No case photos or
real private data are included in the scenarios. The API and judge are the
same model in this profile, so the self-review caveat applies. With
`PINAX_REMOTE_ROLES=evaluator` only, the curator stays local (stage the local
model first) and the judge uses the API.

A minimal live API check with a supplied key is:

```bash
PINAX_REMOTE_ROLES=curator,evaluator PINAX_MODELBEST_API_KEY="$KEY" \
  python3 -m pinax.benchmark --root . --tag live-api
```

Never paste a key into a command you save to shell history on a shared host;
use the `0600` env file described in the deployment runbook.

**Run 2026-12-26 (ModelBest API supplied via a `0600` host env file):**
`MiniCPM5-15B-A2.5B` was candidate and judge on all 18 synthetic scenarios:
16 synthesised, 2 partial, 0 facts-only, 0 errors; 18 judged, all
self-review. Committed snapshot: `eval/baselines/modelbest-api-2026-12-26.{json,md}`.
The first pass exposed inconsistent scenario fixtures (prose dates/case ids
were missing from `values`) and ambiguous evidence-id prefix examples in the
prompts; `validate_scenario` now rejects internally inconsistent scenario
numeric evidence, fixtures were corrected, and prompts now say to copy ids
verbatim. The corpus score is a grounding/behaviour check, not independent
agronomic quality.

### Deterministic soil pack (run 2026-12-27 on this dev host)

The soil certificate path needs no model, no network and no model slot. A
temporary-root hub with `PINAX_SOIL_DIR` pointing at the archived
`soilengine` checkout and an `.xlsx` certificate uploaded as the first file of a
`soil_test` item ran `soil-reading` in 0.011 s: `ok`, three sample findings
(North Paddock, South Block, Deep Profile), each with verify `ok` (2 checks
applied), rule codes, program and `ideal_ppm` in `finding.data`, an
auto-submitted `soil-reader` report, no bundle and an empty model slot; the
field report was facts-only because no curator model is installed. The xlsx
used the synthetic test certificate, so no private data is involved; the full
ignored summary is `eval/private/soil-live-validation.json`. Covered
automatically by `tests/test_soil_ingest.py`, `tests/test_soil_gate.py`,
`tests/test_soil_read.py`, `tests/test_skill_prompt.py` and the
pipeline/server tests.

### Real engines (run 2026-12-26 on this dev host)

The three engine checkouts (`~/projects/AUGURY`, `~/projects/pest-disease`,
`~/projects/orgstandardsbot`) were present with their bundled llama.cpp builds
and model files. Each stage was run through a temporary-root hub with
`PINAX_AUGURY_DIR` / `PINAX_PHYLLOMANCY_DIR` / `PINAX_ORGSTANDARDSBOT_DIR`
pointing at the checkouts, no curator model installed and no remote roles
enabled:

| Engine | Input | Stage result | Finding |
| --- | --- | --- | --- |
| AUGURY | local web-session plant photo (kept local, not committed) | `ok`, 21.9 s, 1 finding | Parkinsonia |
| Phyllomancy | `web/samples/tomato_late_blight.jpg`, crop tomato | `ok`, 40.2 s, 1 finding | Late blight |
| OrgStandardsBot | synthetic organic transition-period question, country au, local Ollama reader `orgstandardsbot` | `refused`, 48.2 s, 1 finding | honest citation-verifier refusal with retrieved sources retained |

All three stage runs were recorded as `run` reports under the case and the
agent registry showed the auto-submitted reports. Because no curator model is
installed on this host, each field report was **facts-only** (the model
selection reason names the policy-blocked API model and the uninstalled local
models). OrgStandardsBot's reader was started locally with
`OLLAMA_MODELS=~/projects/orgstandardsbot/.local/ollama-home/.ollama/models`
and no remote LLM was used. Raw photos, the full evidence packets and the
source excerpts stay in the gitignored `eval/private/`; the committed
sanitized snapshot is `eval/baselines/real-engines-2026-12-26.json`.

### Browser smoke / target service

1. Browser smoke: the optional `e2e/smoke.py` (Python Playwright, dev-only) was
   run headless on this dev host at 1440 px and 390 px against a throwaway
   root. It covered create case → add note → run analysis → facts-only field
   report → deterministic-only evaluation → Agents egress panel → facts-only
   briefing → deterministic-only evaluation → Evaluations list/detail → no
   horizontal overflow at 390 px. The full live-engine browser flow (photo
   upload, real stage reports, evaluation with a real model, self-review
   caveat in the browser) was not run; the manual sequence is: create case →
   add item with upload → run → field report → Agents (curator/evaluator role
   panels and egress warning) → Briefings → Run evaluation → Evaluations list
   and detail. The headless real-engine stage runs above used the API/adapters,
   not the browser.
2. Target service: install `deploy/pinax.service` and a `0600`
   `/etc/pinax/pinax.env` on the target box, start it as the non-login
   `pinax` user, then check `/api/health`, `/api/harness`, `/api/models`,
   `/api/scheduler` and a real case run.

## Unrun on this development host (recorded honestly)

- The initial build-out had no provider key (`PINAX_MODELBEST_API_KEY`
  unset). A key was later supplied for a live ModelBest API self-review
  baseline (`modelbest-api-2026-12-26.{json,md}`); no independently judged
  API baseline was run.
- No local model weights are installed (`data/models/` is empty, `llama-server`
  and `vllm` are absent), so no real local synthesis/evaluation baseline ran.
- This host has 6 CPU cores, ~15 GB RAM and no GPU; it cannot host the
  35B-A3B model or a real vLLM startup.
- No GPU/vLLM and no staged local curator/evaluator weights, so no real
  local model synthesis/evaluation ran; the real engine stages all produced
  facts-only field reports. `eval/baselines/environment.*` records the
  environment snapshot from the benchmark runner and
  `real-engines-2026-12-26.json` records the sanitized real engine runs.
- The browser smoke ran without engines/models; a live-engine browser flow and
  a real model review rendered in the browser were not run.
- The soil deterministic stage ran with the external `soilengine` checkout. A
  scan/phone photo rung remains the operator-transcription seam only; no
  fine-tuned vision path was built, and no independent agronomic field
  validation of a lab program was performed.

## Secret hygiene checks

```bash
git grep -nE 'sk-[A-Za-z0-9]{16,}|Authorization: Bearer [A-Za-z0-9]' -- . ':!docs' || true
grep -RIn --exclude-dir=.git -E 'Bearer [A-Za-z0-9]{8,}' data/logs 2>/dev/null || true
```

Real keys belong only in a host env file with mode `0600` (for example
`/etc/pinax/pinax.env`), never in the repository, fixtures, job logs or API
responses. `tests/test_evaluations.py` asserts that a test key is sent to the
fake provider but absent from the saved evaluation and job records.
