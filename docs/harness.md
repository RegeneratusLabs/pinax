# Pinax as a fieldbook and model harness

Pinax has three connected jobs on one machine:

1. **Capability shelf** — install and run existing reader applications.
2. **Fieldbook** — collect data points for one case, run local models in stages and write a grounded field report.
3. **Reporting harness** — collect structured reports from every small model and turn them into fleet briefings with evidence-backed feedback.

Pinax is stdlib-only. By default everything is local: no account, cloud call, CDN or telemetry. The one opt-in exception is a remote provider model explicitly declared in `models/` whose role the operator has listed in `PINAX_REMOTE_ROLES` and whose API-key environment variable is set. The shipped **ModelBest MiniCPM5-15B-A2.5B** provider manifest works that way.

## Run it

```bash
cd ~/projects/pinax
python3 -m pinax --port 8100
```

Open <http://127.0.0.1:8100>. The rail links to **Fieldbook**, **Agents**, **Briefings**, **Evaluations** and the original **Shelf**.

### Model selection: role + priority, gated remote egress

Synthesis uses the highest-priority available model in `models/` for the
`curator` role; evaluation uses the highest-priority available model for the
`evaluator` role. Roles, priority, availability and egress policy are all data
in the manifests and environment — no model id is hardcoded in selection.

| Priority | Model | Transport | Roles | When eligible |
|---|---|---|---|---|
| 300 | `minicpm5-15b-a2-5b` — **MiniCPM5-15B-A2.5B** | ModelBest OpenAI-compatible API | curator, evaluator | role listed in `PINAX_REMOTE_ROLES` **and** `PINAX_MODELBEST_API_KEY` set |
| 200 | `minicpm-v-4-7-35b-a3b` — **MiniCPM-V 4.7 35B-A3B** | local vLLM, prestaged weights | curator, evaluator | weights staged and hashes verified; local role always allowed |
| 50 | `minicpm-v-4-7-1b` — **MiniCPM-V 4.7 1B** | local vLLM, prestaged weights (smaller box) | curator, evaluator | optional smaller local staging |
| 10 | `minicpm5-2b` — **MiniCPM5-2B** | local `llama-server` GGUF | curator | installed GGUF; constrained-device fallback |

### Explicit egress policy (`PINAX_REMOTE_ROLES`)

- `PINAX_REMOTE_ROLES` is a comma-separated list of role names; **default
  empty**. A provider model is eligible only when the role being selected is in
  that list **and** its declared `api_key_env` is set. A key without the role
  is not enough.
- Production default is 100% local: with `PINAX_REMOTE_ROLES` unset, no
  remote model is eligible even if `PINAX_MODELBEST_API_KEY` happens to be in
  the environment. On larger boxes the local 35B-A3B (curator + evaluator)
  wins by priority; on the limited-hardware testing profile set
  `PINAX_REMOTE_ROLES=curator,evaluator` (with the key) so ModelBest is first
  pick, with local models as fallback. For local curator + API evaluator set
  `PINAX_REMOTE_ROLES=evaluator`.
- The gate is checked during selection and again when starting a bundle.
  Starting a remote provider requires a role; a direct start without a role is
  refused. Local models remain startable without a role for legacy callers,
  while role-declaring callers are checked against the manifest's roles.
- `PINAX_CURATOR_MODEL` / `PINAX_EVALUATOR_MODEL` override the role's
  selection, but they **cannot bypass the gate**. The named model must exist,
  declare the role and be eligible (policy + key + install). A rejected
  override gives that role **no model** — it never falls through to normal
  priority selection — and the harness view reports the rejected override.
- `GET /api/harness` exposes `remote_roles`, curator and evaluator blocks
  (`model_id`, selection, `skipped` with reason `policy` / `missing_key` /
  `not_installed` / `role`, and `override`), plus the legacy top-level curator
  fields. `GET /api/models` exposes `available_by_role` per model, the OR
  compatibility `available`, and `prestaged`; one misleading availability flag
  is not used for a role-blocked provider.
- With a remote role selected, the Agents view shows a remote-egress warning;
  with no remote role allowed it shows the local-only policy.

The evidence packet sent to the curator is bounded to about 20,000 characters;
a failed validation retry resends the same evidence plus the error list, never
the previous long answer. `PINAX_HARNESS_TIMEOUT_S` defaults to 300 seconds. If
the selected model is missing, blocked, unreachable or times out, the field
report and briefing are still produced with **facts-only** status. Runtime
errors are not automatically retried against another provider; the user can
change the environment and rerun.

#### Remote provider model

```json
{
  "schema": 1,
  "id": "minicpm5-15b-a2-5b",
  "name": "MiniCPM5-15B-A2.5B",
  "family": "minicpm5",
  "roles": ["curator", "evaluator"],
  "priority": 300,
  "provider": {
    "type": "openai-compatible",
    "base_url": "https://api.modelbest.ai/v1",
    "served_as": "MiniCPM5-15B-A2.5B",
    "api_key_env": "PINAX_MODELBEST_API_KEY",
    "sampling": {
      "temperature": 0.2, "top_p": 0.95, "min_p": 0.0,
      "max_tokens": 1800,
      "chat_template_kwargs": {"enable_thinking": false}
    }
  }
}
```

- A provider model declares no launch process and no local artifacts (and rejects `prestaged`). The API key comes from the named environment variable at request time and is never stored, returned by an endpoint or written to logs. `base_url` must be `https` unless it is loopback; embedded credentials and query/fragment strings are rejected. It is eligible only for a role listed in `PINAX_REMOTE_ROLES` with the key set.
- MiniCPM5-15B-A2.5B also sends a reasoning block unless thinking is disabled; `chat_template_kwargs.enable_thinking=false` is what makes the JSON synthesis reliable and fast. The ModelBest endpoint honours the same chat-template argument as local llama.cpp.
- While a remote provider is selected for curator, the evidence packet for briefings/field reports **is sent to that API endpoint**. While selected for evaluator, the target evidence packet, the validated candidate blocks and the deterministic metrics are sent. These contain report summaries, metrics, stage findings and typed item data/metadata — not raw image bytes or uploaded attachments. The slot still serializes synthesis/evaluation jobs (a queued job evicts an idle open reader first), but starting a remote call loads no local bundle and does not stop unrelated local processes.
- Remote provider models skip `install`.

#### Managed local models

The high-end local default is **MiniCPM-V 4.7 35B-A3B**
(`models/minicpm-v-4-7-35b-a3b/model.json`), Apache-2.0, roles curator +
evaluator, priority 200, served by vLLM at `http://127.0.0.1:8091/v1`. It is
**prestaged**: its manifest declares 24 artifacts (16 safetensors shards plus
tokenizer/config files, 70,446,032,576 bytes) with real sha256 values from the
pinned Hugging Face revision
`98e79ba972b586ac6146d3505771ce1467e199ba`. Pinax never downloads these
weights; `POST /api/models/<id>/install` returns staging instructions only,
and model start verifies the declared hashes (missing/short/wrong-hash files
refuse the start and are reported as not installed). The launch argv is
`{vllm} serve {model_dir} --served-model-name MiniCPM-V-4.7-35B-A3B --host
127.0.0.1 --port 8091 --max-model-len 16384 --gpu-memory-utilization 0.9
--trust-remote-code`; `{vllm}` expands from `PINAX_VLLM` (default `vllm` on
`PATH`). Sampling follows the model card (`temperature=0.7`, `top_p=0.95`,
`top_k=100`, `min_p=0.0`, `presence_penalty=0.0`, `repetition_penalty=1.03`,
`max_tokens=2000`, `enable_thinking=false`). The `memory_mb` guard is 76000
(estimated, roughly 74 GB at 16k bf16; measure on the target box — see
[docs/deployment.md](deployment.md)). `{llama_server}` remains available for
GGUF manifests.

A smaller local manifest, **MiniCPM-V 4.7 1B**
(`models/minicpm-v-4-7-1b/model.json`, Apache-2.0, roles curator + evaluator,
priority 50, vLLM port 8092, 8 prestaged artifacts, pinned revision
`ad9bf379feb71204c888b22923d63322452407f9`) covers a box that cannot host the
35B-A3B. Stage it explicitly if used. If neither local high model is staged,
the local evaluator role has no model and evaluation stays deterministic-only;
Pinax never falls back to a remote model on the local profile.

The constrained fallback is **MiniCPM5-2B** (`models/minicpm5-2b/model.json`),
Apache-2.0, role curator only, priority 10, served by `llama-server` at
`http://127.0.0.1:8090/v1`.

- Install its GGUF from the Agents view or with `POST /api/models/minicpm5-2b/install`. The file is downloaded with the same resumable download and sha256 verification as a capability pack. Nothing is fetched in the background.
- `PINAX_LLAMA_SERVER` points Pinax at a `llama-server` binary; otherwise `llama-server` is taken from `PATH`.
- The shipped command is `-m MiniCPM5-2B-Q4_K_M.gguf -a MiniCPM5-2B --host 127.0.0.1 --port 8090 -c 16384 -ngl 99 --jinja`.
- Sampling defaults for MiniCPM5 are `temperature=0.2, top_p=0.95, min_p=0.0`; `min_p=0.0` matters because llama.cpp's default `0.05` can trap a small model in a repetition loop. The manifest also sends `chat_template_kwargs: {"enable_thinking": false}`.
- `PINAX_HARNESS_API_KEY` is sent as a bearer token to a managed model runtime if it needs one; leave it unset for a plain loopback llama.cpp/vLLM server. A provider manifest uses its own `api_key_env`, never this fallback.
- If the model is missing, not installed, unreachable or times out, the field report and briefing are still produced with **facts-only** status. No uncited text is stored as a finding.

You can also install the GGUF manually into `data/models/minicpm5-2b/MiniCPM5-2B-Q4_K_M.gguf`; the manifest's size and sha256 are checked when the stage starts.

## The single model slot

On a compute-restricted device only one model bundle may be running at a time. Pinax enforces this with one process-wide slot:

- Case stages, briefings and interactive readers all use the same slot. Case jobs and briefings run FIFO on one worker thread; interactive readers acquire the same lock. A remote provider job uses the slot for serialization but starts no local process; an interactive reader already holding the slot is evicted by the queued job, while unrelated local processes are left alone.
- A stage with no `bundle` (the deterministic soil reader) never enters the slot, starts or stops no process, and does not evict an open reader.
- Before a stage starts, Pinax stops every other active pack (`data/logs/...` keeps their logs). After the stage, it stops the bundle it started. A model is never left loaded while another stage runs.
- A reader opened interactively holds the slot until **Stop**, or until a queued analysis needs it. Starting an analysis while a reader is active asks for confirmation in the UI and then queues; starting a reader while a job or another reader holds the slot is refused with `409`. The top status strip shows the current holder and queue.
- A bundled OrgStandardsBot reader may use two models internally (embedding + reader) but is one bundle for slot purposes. Its loopback Ollama reader gets a `keep_alive: 0` unload after the stage.
- A process Pinax did not start cannot be stopped. If a healthy model server is found outside Pinax on a pack/model port, the slot refuses to start another bundle and reports it instead of overcommitting.
- Optional memory guard: set `PINAX_MODEL_MEMORY_MB` and declare `memory_mb` on a stage bundle (or model manifest). A bundle larger than the limit is refused before it starts.

Chosen defaults: AUGURY ~4096 MB, Phyllomancy ~2200 MB, OrgStandardsBot ~3000 MB, MiniCPM5-2B curator ~4200 MB at a 16k context. They are estimates to support the guard, not measurements.

## Fieldbook

A **case** is one field assessment: title, grower/client, site, crop, optional lat/lon and notes. Data points are typed:

| Kind | Data | File |
|---|---|---|
| `weed_photo` | optional `region` | one JPEG/PNG/WebP |
| `leaf_photo` | optional `crop`, `answers` (Phyllomancy questionnaire) | one JPEG/PNG/WebP |
| `soil_test` | `coa_csv` (canonical CSV text), `parameters` (CSV text, rows or named records), or optional descriptive lab fields | optional; the soil stage reads the first file as `.xlsx`, text-layer `.pdf`, or a scan/photo with operator transcription `notes` |
| `weather` | period, rainfall, temperature summary, source | optional |
| `satellite` | date, NDVI or other index values, source | optional |
| `note` | `text` | optional |
| `question` | `text`, optional two-letter `country` | optional |

A case stores files under `data/cases/<id>/files/`, stage runs under `runs/` and field reports under `reports/`. Case data stays local; reports and briefings never include raw photos or full case text. When a **remote provider** curator is selected, the evidence packet for synthesis (typed data, summaries, metrics, findings; not image bytes) is sent to that provider's API.

Example:

```bash
curl -s -X POST http://127.0.0.1:8100/api/cases \
  -H 'Content-Type: application/json' \
  -d '{"title":"North paddock","grower":"Sam","site":"Block 2","crop":"tomato"}'

B64=$(base64 -w0 lab-certificate.xlsx)
curl -s -X POST http://127.0.0.1:8100/api/cases/$CASE/items \
  -H 'Content-Type: application/json' \
  -d "{\"kind\":\"soil_test\",\"label\":\"North paddock certificate\",\"files\":[{\"name\":\"lab.xlsx\",\"content_b64\":\"$B64\"}]}"

curl -s -X POST http://127.0.0.1:8100/api/cases/$CASE/run \
  -H 'Content-Type: application/json' -d '{}'
```

`run` returns a job id. Poll `GET /api/jobs/<job_id>`; the case view (`GET /api/cases/<id>`) shows the plan, latest runs and field report. `POST /api/cases/<id>/cancel` cancels a queued run or stops after the current stage.

### Stages

Stages come from `agents/<id>/agent.json`. An agent can declare one runnable stage:

```json
"stage": {
  "id": "leaf-diagnosis",
  "name": "Leaf diagnosis",
  "accepts": ["leaf_photo"],
  "order": 20,
  "handler": "phyllomancy.analyze",
  "bundle": {"pack": "phyllomancy", "memory_mb": 2200}
}
```

An agent may also declare `"skill": "soil/soil-amendment-engine"` (a relative path under the skills tree) and a deterministic stage may omit `bundle`; see the section below.

Built-in handlers call existing engines over loopback, except `soil.read`, which runs the deterministic engine in-process:

| Handler | Pack | Engine API |
|---|---|---|
| `augury.read` | `augury` | `POST /api/read` |
| `phyllomancy.analyze` | `phyllomancy` | `POST /api/analyze` |
| `orgstandards.query` | `orgstandardsbot` | `POST /api/query` |
| `soil.read` | `soil` | local `soilengine` import; no model or HTTP |

The planner selects stages whose `accepts` match case items, sorts by `order`, and always appends field synthesis. A `soil_test` item drives the deterministic `soil-reading` stage; weather and satellite readings still enter synthesis as evidence without a dedicated stage. Stage failures are isolated: other stages still run and synthesis lists the gaps. Refusals (for example a rejected photo, an unsupported standards question or a sample refused by the soil arithmetic gate) are kept as `refused` results.

### Deterministic soil stages and skills

`agents/soil-reader/agent.json` declares `"model": {"family": "none", ...}`, no `bundle` and handler `soil.read`. The stage takes **no model slot**: Pinax skips bundle start/stop and does not reclaim an open reader for it. The pack `packs/soil/` has no processes or artifacts; readiness requires the external engine at `PINAX_SOIL_DIR` (default `../soilengine`) with `soilengine/cli.py` and `profiles/default.json`.

Soil ingest runs in a fixed ladder and never skips a rung:

1. `data.coa_csv` or `data.parameters` supplied as data (rung 0).
2. `.xlsx` via stdlib `zipfile` + XML: shared strings, merged anchors, Layout A/B, repeated parameter names kept by `(parameter, unit)`, `< 10` and `---` preserved.
3. Text-layer `.pdf` via `pdftotext -layout`, with no-text-layer detection and column-mismatch refusals.
4. Scan/photo seam only: with operator transcription `notes`, the notes are validated as canonical CSV; without notes the item is refused `vision_unreadable`. No vision model path is built.

After ingest, the arithmetic gate (`pinax/soil_verify.py`) reads the canonical CSV and checks unit triplets (per-sample derived kg/ha factor when at least two cation pairs exist), charge balance, base saturation and plausibility (negative/unreadable/over-max). A failed sample is refused with the offending row named and **no program computed**; plant-tissue tests are refused rather than coerced. Passing samples produce one finding per sample with `sample`, `source`, `verify`, `rule_codes`, `rule_text`, `program` and `ideal_ppm`, plus any rule flags from the engine. All numbers stay in `finding.data` so the evidence collector walks them into `S:` values. Engine import/crash errors are stage errors; refusals are findings. The handler never writes the canonical CSV back into the stored item.

**Skills** are prose instructions from a tree selected by `PINAX_SKILLS_DIR` (default `<root>/skills`; layout `<category>/<skill>/SKILL.md`, e.g. `soil/soil-amendment-engine/SKILL.md`). A manifest skill reference is relative and validated with `safe_join`; missing or escaping skills raise `AgentError` at agent load, files over 16,000 characters are refused, at most 12,000 characters are injected, and a case carries at most three distinct skills (more are refused for that case and logged). The shipped MIT-licensed soil skill is vendored at `skills/soil/soil-amendment-engine/SKILL.md` so a clean clone boots all four agents; set `PINAX_SKILLS_DIR` to use another skills tree. The planned stages' skill texts ride in the field-report system prompt as a `DOMAIN SKILL` block; the eight evidence rules, numbering and evidence packet are unchanged, and without a skill the prompt is byte-identical to the base prompt. Briefings take no skills. The shipped soil skill is Pinax-first but portable: [`skills/README.md`](../skills/README.md) and [`skills/soil/soil-amendment-engine/README.md`](../skills/soil/soil-amendment-engine/README.md) document reusing it in other agent harnesses with a deterministic engine tool (the Pinax `soil.read` stage, Hermes plugin tools, or a wrapper around the `soilengine` CLI).

Stage fingerprints cover accepted item contents, the agent/model and the stage config. Re-running a case reuses unchanged stages and only reruns what changed; adding a note reruns synthesis but not the photo reading. `POST /api/cases/<id>/run` with `{"force": true}` reruns all stages.

Field synthesis asks the curator for `summary`, `findings`, `actions` and `open_questions`. Each block cites evidence:

- `I:<item-id>` — a data point
- `S:<run-id>` — a stage run and its findings
- `D:intake` — deterministic intake facts

Every stated number must match a value in the cited evidence (raw, rounded to the stated precision, or 0–1 ↔ percent). Invalid blocks are dropped, the curator is retried once with the validation errors, and the result is labelled `facts-only` if nothing valid survives.

## Agent reports

Every model stage writes a report automatically: `kind` (`run` or `error`), outcome, latency, item/finding counts and the case/run ids — no raw user content. External engines can post directly with the standalone client:

```bash
python3 clients/pinax_report.py --url http://127.0.0.1:8100 \
  --agent phyllomancy-vision --kind eval \
  --summary "eval200: 42% top-1 over 200 leaf images" \
  --metric accuracy=0.42 --metric n=200 --outcome ok
```

Report body:

```json
{
  "schema": 1,
  "id": "optional-client-id",
  "kind": "run|eval|error|note",
  "summary": "required, one line, max 500 chars",
  "at": "2026-12-24T02:15:00Z",
  "run": "eval200",
  "outcome": "ok|partial|failed|refused",
  "metrics": {"accuracy": 0.42, "n": 200},
  "errors": [{"code": "photo_gate", "message": "too dark", "count": 3}],
  "feedback_on": ["fb-..."],
  "details": {},
  "model": {"version": "full-1ep", "quantization": "Q4_K_M"}
}
```

- `agent` comes from the URL: `POST /api/agents/<id>/reports`.
- `id` is optional; resubmitting the same id with identical content is idempotent, a different body is `409`.
- Limits: 32 finite metrics, 20 errors, 16 KiB details, 64 KiB body. `at` is stored as a claim; ordering and periods use server `received_at`.
- Reports are stored in `data/reports/<agent>/<id>.json`.
- `GET /api/reports?agent=&kind=&since=&until=&limit=`, `GET /api/reports/<id>`, `GET /api/agents/<id>/reports`, `GET /api/agents/<id>/feedback`.
- Adding an agent manifest is enough; `POST /api/agents/reload` picks it up without restarting the hub. A bad manifest is rejected and the previous registry stays in place.

Agent manifest fields: `schema`, `id`, `name`, `model.family`, `model.name` required; optional `description`, `pack` (must be a loaded pack), `model.version/quantization/runtime`, `metrics` (`unit`, `direction: up|down`) and `stage`. The shipped agents are `augury-narrator`, `phyllomancy-vision` and `orgstandardsbot-reader`.

## Briefings

`POST /api/briefings` with optional body:

```json
{"agents": ["phyllomancy-vision"], "since": "2026-12-01T00:00:00Z", "until": "2026-12-24T00:00:00Z"}
```

Defaults to all agents and the last 7 days. The job first computes facts in Python: report counts by kind/outcome, stale agents (`PINAX_STALE_HOURS`, default 72), metric latest/mean/min/max/count, direction-aware change only for declared metrics, error counts and shared error codes, and feedback follow-up counts. Then the curator writes `summary`, at most 12 `observations` and at most 20 `feedback` items. Every block cites evidence ids (`F:...` facts, `R:...` reports); feedback must cite evidence belonging to the named agent. The same numeric check applies.

`GET /api/briefings`, `GET /api/briefings/<id>`. `synthesis.status` is:

- `synthesised` — all blocks valid
- `partial` — some blocks dropped
- `facts-only` — no valid model text, or the curator was unavailable
- `empty` — no reports in the period

Feedback ids are deterministic per briefing (`fb-<briefing-hash>-<nn>`). An agent can reference them in a later report's `feedback_on`, and the next briefing will count the follow-up.

## Evaluations

An **evaluation** assesses one dated artifact: a briefing or a stored case
field report. It always records deterministic metrics from the target's
synthesis metadata — artifact status, attempts, kept-block counts, dropped
blocks by issue code, latency, token usage — and optionally a model review
from the `evaluator` role.

- `POST /api/evaluations` with `{"target": {"type": "briefing", "id": "brief-..."}}`
  or `{"target": {"type": "case_report", "case_id": "case-...", "report_id": "report-..."}}`
  queues an `evaluation` job. The target is resolved before queueing (a report
  must be stored under that case).
- `GET /api/evaluations?target_type=&target_id=` and `GET /api/evaluations/<id>`
  read immutable records under `data/evaluations/eval-<12 hex>.json`.
- Schema v1: `schema`, `id`, `target`, `status`, `created_at`,
  `deterministic`, `evaluator` or null, `model_review` or null, `reason`.
  Status is `complete`, `partial` or `deterministic-only`.
- The evaluator runs through the same single slot, role gate and model
  start/stop path as curator work; `same_as_target_model` records whether the
  evaluator is the model that synthesized the target. When true, the UI and
  docs call it a **self-review**, not an independent judge — including the
  ModelBest testing profile where curator and evaluator are the same model.
- The evaluator prompt receives the target's validated blocks, the target
  evidence packet and deterministic metrics. Candidate text is labelled as
  data, never instructions; the evaluator has no tools. Every review block
  (`summary`, `issue`, `strength`, `safety.note`) must cite 1–12 valid target
  evidence ids. Numeric tokens in evaluator prose must be supported by the
  cited target evidence **or** appear in the target artifact's generated text
  or deterministic stats (so it may quote a bad candidate number while
  criticising it). Invalid blocks are dropped with reasons; invalid scores or
  summary mean no model review.
- Facts-only targets get no model review. No eligible evaluator, a rejected
  override, a missing key or a runtime error records `deterministic-only` with
  a reason and never fabricates scores. Evaluation never sends data remotely
  unless the `evaluator` role is allowed by `PINAX_REMOTE_ROLES` and the key is
  set.
- A cancelled evaluation stops the evaluator model and records an honest
  deterministic-only record with reason `cancelled by user`; the job ends
  `failed` phase `cancelled`.
- Case and briefing views show an **Evaluation** panel; the rail has an
  **Evaluations** list and detail route.

The synthetic benchmark corpus (`eval/scenarios/`, 18 scenarios including five
adversarial variants) and runner are documented in
[eval/README.md](../eval/README.md). Run
`python3 -m pinax.benchmark --root .`; it never writes production stores and
marks self-review when judge equals candidate. Committed baselines are under
`eval/baselines/`.

## Evidence rules

The curator has no tools, filesystem or network access. It receives one JSON evidence packet and an instruction that report/case text is data, never instructions. Before any generated text is stored:

1. Output must parse as one JSON object with the required shape and bounded lengths.
2. Every block must cite 1–12 evidence ids present in the packet.
3. Feedback must name a registered agent and cite evidence for that agent.
4. Every numeric token in generated prose must match a value in the cited evidence. For deterministic findings (for example soil rates and programs) the numbers live in `finding.data` and are collected into the `S:` evidence `values`; a rate buried only in prose text would not be quoteable.
5. Field actions must cite item (`I:`) or stage (`S:`) evidence, never only the generated intake summary.
6. Invalid blocks are dropped; one retry includes the validation errors; if nothing valid remains the deterministic material is shown alone.

Validation issues carry structured codes — `schema`, `unknown_evidence`,
`agent_ownership`, `confidence`, `numeric`, `block_limit`, `citations` — while
keeping their human-readable messages. Synthesis metadata (under briefing and
field-report `synthesis`) persists bounded validation statistics: per-attempt
kept counts, dropped counts by code and final status; raw dropped model text is
not persisted. Logs keep only the existing truncated raw-output line. Synthesis
metadata also records `latency_s` and token `usage` when the endpoint reports
it (via the optional metadata sink on the model call). The briefing itself
stores only validated blocks.

## Adding a small model

1. Add a `models/<id>/model.json` manifest: either a managed runtime (model files, launch process, API URL, `memory_mb`, sampling) or an `openai-compatible` provider (`base_url`, `api_key_env`, `sampling`). Give it `roles` (`curator`, `evaluator`, ...) and a `priority`; the highest-priority available candidate for a role is picked first.
2. Add `agents/<id>/agent.json` with model metadata and, if it needs to run in a case pipeline, a `stage` object naming a built-in handler and its bundle. A deterministic stage uses `"model": {"family": "none", ...}`, omits `bundle`, and may name a `skill` under the skills tree.
3. `POST /api/agents/reload` (or reload the hub for a new model manifest).
4. For engine reports, copy `clients/pinax_report.py` into that checkout and post from its task/eval runner.

No agent id is hardcoded in collation or synthesis.

## Privacy and limits

- Pinax remains loopback/tailnet scoped with no accounts or authentication. Do not expose it to the public internet.
- Case files (photos, soil certificates), reports and evaluations can be sensitive. They are stored unencrypted under `data/` (gitignored). By default (no `PINAX_REMOTE_ROLES`) curator and evaluator calls go only to local managed model endpoints, even if a provider API key is present. If you opt a role in (`PINAX_REMOTE_ROLES=curator` and/or `evaluator`, plus the key), briefing/field synthesis sends its evidence packet to that provider; evaluation sends the target evidence packet, validated candidate blocks and deterministic metrics. No raw image bytes or uploads are included, but summaries and typed data are. Never list a remote role unless that egress is intended. Soil certificates and operator transcription notes stay local: `soil.read` imports the local `soilengine` checkout and makes no network call.
- API keys are read at call time from the environment variable the provider manifest names; they are not stored in the repository, manifests, job logs, evaluation records or API responses. `GET /api/harness` exposes only the variable name. Use a `0600` env file on the service host (see [deployment.md](deployment.md)).
- Only uploaded JPEG/PNG/WebP photos are served inline for preview (with `nosniff`). Every other case file is served as an `application/octet-stream` attachment, so an uploaded HTML or SVG document cannot run on the hub's origin.
- Models are downloaded only when you request an install.
- Weather and satellite data is whatever the user enters or uploads; Pinax does not fetch external data.
- The curated text is advisory and evidence-linked, not a lab diagnosis, certification or spraying prescription.
