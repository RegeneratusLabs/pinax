# Pinax

[![CI](https://github.com/RegeneratusLabs/pinax/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/RegeneratusLabs/pinax/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](pyproject.toml)

**One field, many readers.** A local fieldbook, model harness and shell for
regenerative-agriculture capability packs.

[Harness guide](docs/harness.md) · [Deployment](docs/deployment.md) · [Testing](docs/testing.md) · [Roadmap](ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

Pinax (Πίναξ) is Greek for a tablet, register or catalogue — the Pinakes of
Alexandria were the Library's great index. This shell is a pinax in that sense:
a catalogue of readers, each brought in only when you need it.

![Pinax, with the capabilities on the shelf](docs/screenshot-hub.png)

Each capability is a self-contained application — a model and reader, or a
deterministic engine for soil tests. Pinax shows what is available, downloads
and verifies model packs when you ask, and switches a capability on only when
its required files are actually on disk. Nothing is downloaded in the
background, and model calls stay on this machine unless the operator explicitly
allows a role in `PINAX_REMOTE_ROLES` and sets that provider's API-key variable
(see Agents and [deployment.md](docs/deployment.md)).

| Capability | Reads | Answers | Pack |
|---|---|---|---|
| [AUGURY](https://github.com/RegeneratusLabs/AUGURY) | a weed or plant photograph, or a species name | the soil conditions the plant indicates — moisture, pH, fertility, structure, salinity — with citations | `packs/augury/` |
| [Phyllomancy](https://github.com/RegeneratusLabs/phyllomancy) | a leaf photograph and a short questionnaire | a ranked differential, the mineral and soil angle, what to confirm first, and an organic/regenerative plan | `packs/phyllomancy/` |
| [OrgStandardsBot](https://github.com/RegeneratusLabs/orgstandardsbot) | a question about an organic product, input, record or certification requirement | the requirement, its source edition and clause, and an organic or regenerative path — or an honest refusal when the excerpts do not cover it | `packs/orgstandardsbot/` |
| [Soil test reader](https://github.com/RegeneratusLabs/soilengine) | a soil certificate — `.xlsx`, text-layer `.pdf` or operator-transcribed scan — or certificate data | one finding per sample with the deterministic amendment program, rule codes and wording, and deferrals; arithmetic-gate refusals name the row | `packs/soil/` |

Each lives in the shell as an embedded view, or opens in its own tab.

| AUGURY in the shell | Phyllomancy in the shell | OrgStandardsBot in the shell |
|---|---|---|
| ![AUGURY reader](docs/screenshot-augury.png) | ![Phyllomancy reader](docs/screenshot-phyllomancy.png) | ![OrgStandardsBot reader](docs/screenshot-orgstandardsbot.png) |

Greek naming drafts for the standards reader: [docs/greek-names.md](docs/greek-names.md).

## The fieldbook

A farmer or soil consultant creates a **case** and collects what they have in
one place: weed photos, leaf photos, soil tests, weather, satellite readings,
notes and standards questions. Each is a typed data point kept on this machine.

**Run analysis** plans stages from the agent manifests. The stage plan is shown
before it runs: soil test reading (deterministic `soilengine`, no model slot),
weed reading (AUGURY), leaf diagnosis (Phyllomancy), standards Q&A
(OrgStandardsBot), then field synthesis by the local curator. Soil test
certificates can be supplied as data or uploaded as `.xlsx`, text-layer `.pdf`
or a scan with operator transcription notes; the engine computes the program
and rule codes first, refuses an unreadable or arithmetically inconsistent
sample by naming the row, and never lets the curator invent a rate. Weather and
satellite readings feed synthesis as evidence without a dedicated stage.

Each model stage runs through its engine's existing loopback HTTP API. The
result is stored as a stage run, and a failed or refused stage does not stop
the others. Adding a data point re-runs only the affected stages; synthesis
re-runs whenever the evidence changes.

The case view shows the data collected, the stage plan and progress, each
stage's findings, and a **field report**. Every report block cites the evidence
it rests on (`I:` data point, `S:` stage run, `D:` intake fact). If the curator
model is not installed or fails, the stage results remain and the report is
labelled **facts-only** rather than guessing.

## One model at a time

Heavy compute is a hard constraint on these devices, so Pinax runs at most one
model bundle at any moment. Case stages, briefings and interactive readers all
queue for the same **model slot**:

- A stage with no bundle (the deterministic soil reader) takes no slot, starts
  and stops no process, and does not evict an open reader.
- A queued or running analysis stops any idle open reader first; while the slot
  is busy the top strip shows what is running and what is queued. Starting a
  reader while the slot is busy is refused with a clear message.
- Before a stage, Pinax stops every other active pack; after the stage, it stops
  the bundle it started (including the managed curator model). A bundled
  OrgStandardsBot Ollama reader is asked to unload its model after its stage.
- A model process Pinax did not start cannot be reclaimed; the slot refuses to
  start another bundle until it is stopped by hand.
- Set `PINAX_MODEL_MEMORY_MB` to refuse a bundle whose declared `memory_mb`
  exceeds the device budget instead of risking an OOM.

## Agents, briefings and the curator

Small models report to Pinax through `agents/<id>/agent.json` and structured
**reports** (`run`, `eval`, `error`, `note`, with optional metrics, errors and
feedback references). Stage runs report automatically; existing engines can
use the standalone stdlib client in `clients/pinax_report.py`.

An agent manifest may also declare a **skill** — prose from a local skills tree
(`PINAX_SKILLS_DIR`, default `<root>/skills`, e.g.
`soil/soil-amendment-engine/SKILL.md`) that is injected into the field-report
prompt as a `DOMAIN SKILL` block. Skills carry register and rules, never
numbers or authority. A case may carry at most three distinct skills; more are
refused for that case and logged. A deterministic agent carries `"model": {"family":
"none", ...}` and omits `stage.bundle`; it needs no model slot. The repo ships
the MIT-licensed soil skill at `skills/soil/soil-amendment-engine/SKILL.md` so
a clean clone boots all four agents; point `PINAX_SKILLS_DIR` elsewhere to use
a different tree. The skill is Pinax-first but portable: its folder includes a
README for using it in other agent harnesses (with the engine exposed as a
tool), and [skills/README.md](skills/README.md) documents the tree and limits.
See [docs/harness.md](docs/harness.md).

A **briefing** is the fleet-level synthesis. Pinax first computes the numbers
deterministically — report counts, metric changes (only where a metric declares
a direction), stale agents, error counts, shared error codes and feedback
follow-ups — then asks the **curator** for a summary, observations and
per-agent feedback. Every generated block must cite evidence, every number
must be traceable to the cited evidence, and invalid blocks are dropped; if
nothing valid remains, the briefing is **facts-only**.

Models are chosen by **role + priority** from `models/*/model.json`; no model
id is hardcoded in selection:

| Priority | Model | Transport | Roles | When eligible |
|---|---|---|---|---|
| 300 | **MiniCPM5-15B-A2.5B** (`minicpm5-15b-a2-5b`) | ModelBest API | curator + evaluator | role listed in `PINAX_REMOTE_ROLES` **and** `PINAX_MODELBEST_API_KEY` set |
| 200 | **MiniCPM-V 4.7 35B-A3B** (`minicpm-v-4-7-35b-a3b`) | local vLLM, prestaged | curator + evaluator | staged weights verified; the local production default |
| 50 | **MiniCPM-V 4.7 1B** (`minicpm-v-4-7-1b`) | local vLLM, prestaged | curator + evaluator | optional smaller local box |
| 10 | **MiniCPM5-2B** (`minicpm5-2b`) | local `llama-server` GGUF | curator | installed GGUF; constrained fallback |

**`PINAX_REMOTE_ROLES` is the explicit egress gate** (comma-separated roles,
default empty). A remote provider is eligible only when the role being selected
is listed there **and** its API-key variable is set. Production default is
100% local: a key in the environment does nothing while `PINAX_REMOTE_ROLES`
is empty. The limited-hardware testing profile sets
`PINAX_REMOTE_ROLES=curator,evaluator` plus `PINAX_MODELBEST_API_KEY`; a
local-curator + API-evaluator profile sets `PINAX_REMOTE_ROLES=evaluator`.
The gate is checked at selection and again when starting a bundle. A direct
start without a role cannot start a remote provider.

`PINAX_CURATOR_MODEL` / `PINAX_EVALUATOR_MODEL` force an id, but cannot
bypass the gate: the model must exist, declare the role and be eligible. A
rejected override gives that role **no model** (no fallthrough and no remote
call), and `/api/harness` reports it. The legacy rule that overrides bypassed
availability has been removed.

The local high-end manifest is **prestaged**: 24 artifacts (16 safetensors
shards plus tokenizer/config files, 70,446,032,576 bytes) with real sha256
values from pinned Hugging Face revision
`98e79ba972b586ac6146d3505771ce1467e199ba`. Pinax never downloads these
weights; `POST /api/models/<id>/install` returns staging instructions, start
verifies hashes, and an empty/missing/hash-mismatched directory is not
installed. The launch uses `{vllm}` (from `PINAX_VLLM`, default `vllm`) with
`--trust-remote-code`; sampling follows the model card. The `memory_mb` guard
(76000) is an estimate — roughly 74 GB of GPU memory at 16k bf16, to be
measured on the target box. The 1B manifest is the documented smaller-box
alternative; local MiniCPM5-2B remains the constrained curator fallback. The
step-by-step staging runbook and profile matrix are in
[deployment.md](docs/deployment.md).

**Evaluations** are a real subsystem now. `POST /api/evaluations` targets a
stored briefing or case field report; the deterministic metrics are always
recorded and a model review from the `evaluator` role is optional. Review
claims must cite target evidence, numbers must be supported by the cited
evidence or by the target's own generated text/deterministic stats, and
invalid blocks are dropped. A facts-only target, missing evaluator or runtime
error ends `deterministic-only` with a reason — never fabricated scores. When
the evaluator is the same model that wrote the target (including the ModelBest
testing profile and a single local high model used for both roles), the record
is flagged `same_as_target_model` and the UI/JSON mark it as **self-review, not
an independent judge**. Keys are read at call time and never stored in the
repo, logs, records or API responses. The synthetic benchmark corpus and
runner are in [eval/README.md](eval/README.md).

Full manifest/report/briefing schemas, examples and operating notes are in
[docs/harness.md](docs/harness.md).

## Run it

Python 3.10+; the hub is stdlib only (`pyproject.toml` declares no runtime
dependencies). It expects the engine checkouts beside it:

```
~/projects/pinax/
~/projects/AUGURY/          # override with PINAX_AUGURY_DIR
~/projects/pest-disease/    # Phyllomancy checkout; PINAX_PHYLLOMANCY_DIR
~/projects/orgstandardsbot/ # OrgStandardsBot checkout; PINAX_ORGSTANDARDSBOT_DIR
~/projects/soilengine/      # deterministic soil engine; clone from GitHub or set PINAX_SOIL_DIR
```

```bash
cd ~/projects/pinax
./scripts/check                     # tests, compileall, web syntax, diff check
python3 -m pinax --port 8100        # add --open to launch a browser
# or, pointing at a checkout/state root independently of the install location:
python3 -m pinax.server --root /opt/pinax --host 127.0.0.1 --port 8100
```

Open <http://127.0.0.1:8100>. `--root` (or `PINAX_HOME`) selects the directory
holding `web/`, `packs/`, `models/`, `agents/` and `data/`; the default stays
the checkout containing the package.

Service install, env files, backup/restore, target-box model staging and
verification steps are in [deployment.md](docs/deployment.md). Test layers and
the checks that were not run on this host are in [testing.md](docs/testing.md).

When the shell is opened from another device — the usual Tailscale case — it
frames a reader whose manifest says `http://127.0.0.1:<port>/` at
`https://<the-shell's-hostname>:<port>/` instead: the reader's loopback port is
exposed by Tailscale Serve under this node's HTTPS name, so keep the port and
change only the host. Expose each reader's port (tailnet only):

```bash
tailscale serve --bg --https=8095 http://127.0.0.1:8095   # AUGURY
tailscale serve --bg --https=8102 http://127.0.0.1:8102   # Phyllomancy
tailscale serve --bg --https=3000 http://127.0.0.1:3000   # OrgStandardsBot
```

The hub does **not** install an engine's runtime for it: each checkout still
needs its own virtualenv, llama.cpp build and any Python dependencies, as its
README describes. OrgStandardsBot also needs its backend dependencies, Python
venv, `backend/.env` reader configuration, and a built frontend
(`npm install && npm run build` in `frontend/`); its default reader is
MiniCPM5 through Ollama. What the hub manages is the model pack — the weights,
the projector, the retrieval index, the standards corpus — and the process
lifecycle once those are in place.

## The shell

A single build-free page in `web/`: a deep-green reading rail, a parchment
shelf, and a framed reader with a slim status bar (back, state, open-in-tab,
stop). Each capability's model pack opens in a drawer that lists every file,
its state, its sha256 prefix, and the verification promise. Installs show the
live message and a progress bar; the browser never downloads in the
background.

Type is self-hosted — Fraunces (display), Instrument Sans (UI), IBM Plex Mono
(hashes and sizes) and GFS Didot (the Greek wordmark) — all under the SIL Open
Font License 1.1; licence texts live in `web/theme/fonts/`. There are no external
requests, fonts or scripts. The theme is shared: the same `theme/` folder is
vendored unchanged into AUGURY and Phyllomancy, and embedded readers are opened
with `?embed=1` so they hide their own brand inside Pinax.

![Model pack drawer](docs/screenshot-pack.png)

The shelf on a 390 px phone: [screenshot-mobile.png](docs/screenshot-mobile.png).

## What "install" does

Press **Download model** or **Install model pack** on a card. Three mechanisms
are supported by the pack format:

- **Phyllomancy — hub-managed download.** The two GGUF files (672,003,680 and
  1,110,117,984 bytes) come from the official
  [`openbmb/MiniCPM-V-4.7-1B-gguf`](https://huggingface.co/openbmb/MiniCPM-V-4.7-1B-gguf)
  repo at a pinned revision. Each download lands in `<name>.part`, resumes with
  a Range request, and is checked against its size and sha256 before it is moved
  into place. Progress is per artifact and whole-pack.
- **AUGURY — delegated to its own installer.** AUGURY's installer already
  handles its narrator, projector, retrieval index and DINOv2 encoder, with its
  own checks. The hub runs `scripts/setup_augury.py` in the engine checkout and
  streams its output into the card's job panel. The manifest still declares the
  artifact paths and hashes, and the hub verifies them on install and before
  activation.
- **Soil test reader — deterministic, nothing to download.** The pack declares
  no model artifacts and takes no model slot. It uses the
  [`soilengine`](https://github.com/RegeneratusLabs/soilengine) checkout through
  `PINAX_SOIL_DIR` (default `../soilengine`, or clone it beside Pinax) and
  requires `soilengine/cli.py` and `profiles/default.json` to be present. Its
  `/packs/soil/index.html` page explains the ingest rungs and arithmetic gate;
  `soilengine` is a separate MIT project, not bundled by Pinax.
- **OrgStandardsBot — delegated to its own installer.** The pack runs the
  engine's `scripts/download_docs.py` (downloads and sha256-verifies the
  Australian standards) and `scripts/ingest.py` (builds the clause-aware
  vector store), with `HF_HOME` pointed at the checkout's `.hf_cache`. Its
  declared artifacts are the vector store, the standards manifest, the PDFs
  and the MiniCPM-Embedding-Light retrieval model. Readiness is presence and
  size; the PDF and ingestion scripts carry their own hash verification. The
  reader itself (MiniCPM5 via Ollama, or any OpenAI-compatible endpoint) is
  configured in `backend/.env` and managed by that engine, not by Pinax.

When an install finishes, the browser activates the pack on its own. A
capability with processes is started and health-checked before it is shown as
**Active**; a capability with no processes is already active once its files are
verified. Either way the browser opens the reader when the pack comes ready.
**Stop** terminates the whole process group — Phyllomancy's own llama-server and
AUGURY's narrator go with it.

**Present is cheap; verified is honest.** The per-poll file state is presence
and size only, so a poll never hashes gigabytes. Every artifact that declares a
sha256 is hashed when you install and again before activation (cached by mtime,
size and hash). A same-size but corrupt file is removed and replaced by install,
and refused at activation rather than being trusted. AUGURY's narrator also
carries a `verify` check (`/v1/models` must contain `augury-3-vl`), so a
different llama-server on port 8091 is not adopted as the narrator.

## How a capability is declared

One JSON file per capability: `packs/<id>/pack.json`.

```json
{
  "schema": 1,
  "id": "phyllomancy",
  "name": "Phyllomancy",
  "tagline": "Read the leaf. Fix the ground.",
  "summary": "One or two sentences for the card.",
  "kind": "vision",
  "reads": "One leaf photograph and a short questionnaire",
  "answers": "A ranked differential and an organic/regenerative plan",
  "engine": {
    "repo": "https://github.com/RegeneratusLabs/phyllomancy",
    "default_dir": "../pest-disease",
    "dir_env": "PINAX_PHYLLOMANCY_DIR",
    "python": ".venv/bin/python",
    "require": [".venv/bin/python", "src/phyllomancy/cli.py", "bin/llama.cpp/llama-server"]
  },
  "acquisition": "download",
  "artifacts": [
    {
      "id": "model",
      "label": "Leaf vision model",
      "kind": "model",
      "path": "models/minicpm-v-4.7-1b/MiniCPM-V-4_7-1B-Q4_K_M.gguf",
      "bytes": 672003680,
      "sha256": "<64 hex characters>",
      "url": "https://huggingface.co/…/resolve/<revision>/MiniCPM-V-4_7-1B-Q4_K_M.gguf"
    }
  ],
  "launch": {
    "processes": [
      {
        "name": "web",
        "argv": ["{python}", "-m", "phyllomancy.cli", "serve", "--port", "8102", "--llama-port", "8103"],
        "env": {"PYTHONPATH": "{engine}/src"},
        "health": "http://127.0.0.1:8102/api/health",
        "startup_timeout_s": 240
      }
    ],
    "ui": "http://127.0.0.1:8102/"
  }
}
```

- `{python}` expands to the engine checkout's interpreter, `{engine}` to its
  directory.
- `PINAX_<ID>_UI_URL` overrides `launch.ui` without editing the manifest and
  takes precedence over the automatic same-port hostname rewrite used when the
  shell is opened from another device. An explicit override is useful for a
  different HTTPS port or hostname, for example
  `PINAX_ORGSTANDARDSBOT_UI_URL=https://pinax.example.ts.net:8463/`.
- `engine.require` paths (globs allowed) must exist before a pack can be ready.
  `engine.fallback_dir` is an optional second location consulted only when the
  default directory is absent; a shipped pack may leave it unset.
- `engine` may be omitted for a **static capability**: it has no processes and
  no installer, its artifacts resolve inside its own pack directory, and its
  `ui` may point at `/packs/<id>/<file>`, which the hub serves. A no-model
  atlas is then one `pack.json` plus one HTML file.
- An artifact is checked by `path` or `glob`; `bytes` and `sha256` are required
  for hub-downloaded artifacts.
- `acquisition` is `download` (the hub fetches the declared artifacts) or
  `installer` (the hub runs `install.commands` and then verifies the artifacts).
- Only `launch.processes` are started, and only after readiness. A pack with no
  processes is treated as a static capability: ready means active, and the
  browser opens it as soon as its install finishes.

Adding a capability is therefore a directory and a manifest, not a change to
the shell. A static capability — the
[soil food web atlas](https://github.com/RegeneratusLabs/rhizosphere), for
example — needs no engine:

```json
{
  "schema": 1, "id": "rhizosphere", "name": "Rhizosphere",
  "tagline": "The living soil.", "summary": "A single-file field atlas.",
  "kind": "atlas", "artifacts": [],
  "ui": "/packs/rhizosphere/soil-food-web.html"
}
```

Copy the HTML into `packs/rhizosphere/` and the hub shows the card, serves the
file at `/packs/rhizosphere/soil-food-web.html`, and opens it in the viewer.
Every file under `packs/` is servable by the hub, so a pack directory should
contain only public pack files — never private data.

## API

Everything the UI does is JSON, so a future desktop or mobile shell can call
the same endpoints. Full capability state:

```
GET  /api/health
GET  /api/capabilities
GET  /api/capabilities/<id>
POST /api/capabilities/<id>/install      -> {"job_id": "job-…"}
POST /api/capabilities/<id>/activate
POST /api/capabilities/<id>/deactivate
GET  /api/jobs/<job_id>                  -> state, phase, progress, log tail, error

GET  /api/scheduler                      -> model slot owner, queue, interactive
POST /api/scheduler/cancel               -> {"job_id": "…"}

GET  /api/models                         -> managed/remote models + available_by_role, prestaged
POST /api/models/<id>/install            -> {"job_id": "job-…"} or prestaged staging instructions
GET  /api/harness                        -> remote_roles, curator + evaluator selections, skips, overrides

GET  /api/agents
POST /api/agents/reload
GET  /api/agents/<id>
POST /api/agents/<id>/reports            -> {"id", "received_at", "duplicate"}
GET  /api/agents/<id>/reports
GET  /api/agents/<id>/feedback
GET  /api/reports?agent=&kind=&since=&until=&limit=
GET  /api/reports/<id>

GET  /api/cases
POST /api/cases
GET  /api/cases/<id>
POST /api/cases/<id>/items
POST /api/cases/<id>/run                 -> {"job_id": "job-…"}
POST /api/cases/<id>/cancel
GET  /api/cases/<id>/items/<item>/files/<n>

GET  /api/briefings
POST /api/briefings                      -> {"job_id": "job-…"}
GET  /api/briefings/<id>

GET  /api/evaluations?target_type=&target_id=
POST /api/evaluations                    {"target": {...}} -> {"job_id": "job-…"}
GET  /api/evaluations/<id>               -> immutable evaluation record
```

A capability object carries `ready`, `active`, `artifacts[]` with per-file
`state` (`present | missing | partial | wrong-size`), its sha256, the installed
and expected bytes, `download_bytes`, `size_bytes`, `engine`, process health
and the latest `install` state.

## What is verified

Run `./scripts/check` (items 1–4) after any change; CI runs the same command
on Python 3.10 and 3.12 with Node 20. It needs no model weights, engines or
API keys.

- `python3 -m unittest discover -s tests -v` — **215 tests** on this checkout
  (engine-dependent soil cases run when `../soilengine` is cloned, and skip in
  CI without it): model-policy/egress matrix, grounding issue codes, evaluation
  store/validator/job, benchmark runner with a fake candidate and fake judge,
  evaluation HTTP routes, pipeline/briefing/case behavior, scaffold/backup/
  startup reconciliation, pack/agent/manifest validation, HTTP security and
  the model slot, plus the soil pack: skill resolution and injection,
  xlsx/PDF/scan-seam ingest, the arithmetic gate, and deterministic
  `soil.read` findings with no model slot.
- Fake-provider tests prove the request/response contract, role gating,
  override fail-closed behavior, validation/drop stats, usage/latency metadata,
  cancellation and secret non-leakage with loopback stdlib servers.
- `python3 -m compileall -q pinax tests clients`, `node --check web/app.js`
  and `git diff --check HEAD` pass.
- The shipped manifests load and validate (including the prestaged 35B-A3B and
  1B manifests, the soil pack and `soil-reader` agent); the local high argv
  expands `{vllm}`/`{model_dir}` and the pinned Hugging Face bytes/sha256 values
  were read from the pinned revisions. The MIT-licensed soil skill is vendored
  under `skills/`, so a clean checkout boots all four agents without a host
  symlink (`PINAX_SKILLS_DIR` can still point at another tree).
- The deterministic soil pack runs a real `.xlsx` certificate through the hub
  on this dev host: `soil-reading` returned `ok` with three sample findings,
  amendment programs and rule codes, verify records, an auto-submitted
  `soil-reader` report, no bundle/process and an empty model slot; the field
  report was facts-only because no curator model is installed. The engine is
  the public `soilengine` checkout (`../soilengine` by default, or
  `PINAX_SOIL_DIR`); engine-dependent tests skip with a message when that
  checkout is absent, so CI stays green without it.
- The benchmark corpus has 18 synthetic scenarios (including five adversarial
  variants); validation rejects malformed scenarios before any model starts;
  the runner writes no production store entries. Committed baselines are an
  environment/unrun snapshot, a clearly labelled fake-model smoke, and a live
  ModelBest API **self-review** run (synthetic scenarios, judge == candidate);
  they are grounding/behaviour checks, not independently judged quality.
- The evaluation subsystem produces complete/partial/deterministic-only
  records with grounded review blocks, records self-review honestly, stops the
  evaluator model in a `finally`, handles cancellation and never persists an
  API key.
- **Real engine stages** ran through the hub on this dev host with temporary
  roots, no curator model and no remote roles: AUGURY on a local plant photo
  (`ok`, 21.9 s, Parkinsonia), Phyllomancy on the repo's
  `tomato_late_blight.jpg` sample (`ok`, 40.2 s, Late blight), and
  OrgStandardsBot on a synthetic transition-period question with its local
  Ollama reader (`refused`, 48.2 s, citation verifier; retrieved sources
  retained). Each stage auto-submitted a case run/agent report and each field
  report was **facts-only** because no curator model is installed. Raw photos
  and full evidence packets stay in gitignored `eval/private/`; the committed
  sanitized summary is `eval/baselines/real-engines-2026-12-26.json`.
- The shell has role-policy/egress panels on Agents, Evaluation panels on
  briefings and case reports, and Evaluations list/detail routes. The optional
  dev-only Playwright smoke `e2e/smoke.py` passed headless at 1440 px and
  390 px against a throwaway root: create case, add note, facts-only analysis,
  deterministic-only evaluation, Agents policy panel, facts-only briefing,
  Evaluations list/detail, no horizontal overflow. It is not part of
  `./scripts/check`; CI does not run a browser.

### Live checks on this host

This build-out was done on a 6-core, ~15 GB, GPU-less dev host with no
`vllm` and no local curator model weights. The engine checkouts were present
and their real stages ran (above), using a local plant photo and a repo leaf
sample (kept out of the repo).

After a ModelBest API key was supplied (kept only in a `0600` host env file),
the live API benchmark baseline was run on 2026-12-26 in the testing profile
(`PINAX_REMOTE_ROLES=curator,evaluator`): **16 synthesised, 2 partial, 0
facts-only, 0 errors** across the 18 synthetic scenarios; all 18 targets got a
model review, but judge == candidate, so they are **self-review**, not
independent quality scores. The committed snapshot is
`eval/baselines/modelbest-api-2026-12-26.{json,md}`.

Still **unrun**, not claimed: a real local curator/evaluator model run
(MiniCPM5-2B weights not installed; `llama-server`/vLLM absent); actual vLLM
startup of the 35B-A3B (or 1B) model (no GPU/weights); a browser flow with
real engines/model review (the real engine stage runs and the model-free
`e2e/smoke.py` ran separately); and systemd validation on the target box.
The exact target commands, expected memory caveat and checklist are in
[docs/testing.md](docs/testing.md) and [docs/deployment.md](docs/deployment.md).
Historical prototype results from an earlier session are not treated as
evidence for this build-out.

## Limits and next steps

- **Evaluation is not always independent.** When the evaluator is the same
  model as the target's curator (the ModelBest testing profile, or a single
  local high model for both roles), `same_as_target_model` marks it as
  self-review; treat those scores as a self-check. A separate local evaluator
  or an API evaluator with a local curator avoids that.
- **No automatic cross-provider fallback.** A runtime error or blocked call
  degrades to facts-only/deterministic-only with a reason; it does not quietly
  retry another provider. Change the environment and rerun.
- **The local high model needs a real GPU.** The 35B-A3B manifest is staged
  for an 80 GB-class GPU by default (about 74 GB estimated at 16k bf16); a
  smaller box should use the 1B manifest or the 2B GGUF fallback. Actual vLLM
  startup and memory measurements still need the target box.
- **Benchmark data is synthetic.** `eval/scenarios/` is de-identified test
  data; it measures grounding/validation behavior, not agronomic accuracy.
  Keep real evidence under gitignored `eval/private/` and only commit results
  that are free of private data and secrets.
- **Engine provisioning is not handled.** The hub wraps existing checkouts and
  their runtimes. Cloning and building an engine, creating its venv, fetching
  llama.cpp and cloning [`soilengine`](https://github.com/RegeneratusLabs/soilengine)
  (`PINAX_SOIL_DIR`) are still manual. Soil test ingest is deterministic for `.xlsx` and text-layer
  `.pdf` (`pdftotext` from poppler); a scan or phone photo only works through
  operator transcription notes in v1 — no vision path is built.
- **No central artifact store yet.** Downloads go to the paths the engine
  expects. That keeps each app standalone but ties a pack to its checkout;
  a store with symlinks would be the portable form.
- **No authentication.** The hub and readers expose no login and are intended
  for local or tailnet use only. Tailscale Serve can publish their ports to the
  tailnet; do not expose them to the public internet. A reader's framed URL is
  automatically rewritten to the shell's hostname and the same port when the
  shell is not opened from loopback, or explicitly with `PINAX_<ID>_UI_URL`.
- **One active reader.** Because of the model slot, the shell no longer runs two
  interactive readers at once; opening a second reader is refused while the
  first holds the slot. Stop it first, or let a queued analysis stop it.
- **Stage adapters cover the current engines.** AUGURY, Phyllomancy,
  OrgStandardsBot and the deterministic soil reader have adapters; a new engine
  needs a small Python adapter plus a stage manifest. The stage handler registry
  is not a general plugin API yet. Field reports are shown in the UI but not
  exported to PDF or Markdown yet.
- **Curator runtime is llama.cpp-first.** Other local OpenAI-compatible servers
  can be used through a `models/` manifest, but the shipped launch path and the
  Ollama keep-alive release are tested against this machine's stack. The
  `memory_mb` values are estimates for the optional guard.
- **The hub only stops what it started.** A capability server started by hand,
  or surviving a previous hub process, is adopted while healthy and left
  running by **Stop**. The API now says so (`external_left_running`) and the
  page reports it.
- **Identity checks are opt-in per process.** The narrator is verified by model
  id; the web front ends are trusted on their ports.
- **Mobile path.** The API and manifests are the contract, but AUGURY has an
  Android shell while Phyllomancy's engine is Python; a phone build needs the
  engines ported or hosted. The shell is responsive and needs no build step.
- **Readers keep their own layouts.** AUGURY, Phyllomancy and OrgStandardsBot
  share the Pinax theme and typography but each has its own page inside the
  frame; OrgStandardsBot's standalone page now uses the shared theme directly.
- **AUGURY's pack downloads only its declared installer route**; it does not
  expose the optional f16 narrator variant as a separate model choice yet.
- The fine-tuned Phyllomancy adapter (`runs/full-1ep`) is not exported to GGUF
  yet; the pack currently downloads the base model.

## Layout

```
pinax/
  pinax/
    server.py       stdlib HTTP API + static SPA
    packs.py        capability manifest validation, resolution, readiness
    models.py       managed model manifests and runtime resolution
    agents.py       reporting agent manifests and stage declarations
    reports.py      report validation, idempotent store, queries
    collate.py      deterministic briefing facts and evidence
    grounding.py    evidence/number checks with structured issue codes
    harness.py      model client, metadata sink and grounded synthesis
    briefing_job.py briefing job orchestration
    briefings.py    immutable briefing store and feedback lookup
    evaluations.py  immutable evaluation store, target and review validation
    evaluation_job.py evaluation job: deterministic metrics + optional model review
    benchmark.py    synthetic benchmark corpus runner (writes eval/results)
    scheduler.py    the single model slot (FIFO jobs + interactive reader)
    cases.py        fieldbook cases, data points and file storage
    adapters.py     loopback handlers for AUGURY, Phyllomancy, OrgStandardsBot and soil.read
    skills.py       skill reference resolution and bounded skill text
    soil_ingest.py  soil certificate ingest ladder: xlsx, text-layer PDF, scan seam
    soil_engine.py  external soilengine loading, profile and program summaries
    soil_verify.py  arithmetic gate before any amendment program
    pipeline.py     stage planning/execution and field report synthesis
    artifacts.py    artifact state, resumable verified downloads
    jobs.py         background job records the API can poll
    supervisor.py   process start / health / stop, process-group clean-up
  packs/<id>/pack.json     includes packs/soil/ (deterministic soil reader UI)
  agents/<id>/agent.json   includes agents/soil-reader/ with its skill reference
  skills/README.md        skill tree, limits and other-harness reuse
  skills/soil/soil-amendment-engine/   vendored MIT skill (SKILL.md, README.md, LICENSE)
  models/<id>/model.json   ModelBest testing model + prestaged local vLLM models + 2B GGUF
  clients/pinax_report.py
  scripts/          check and backup-data.sh
  deploy/           systemd unit and placeholder env examples (no secrets)
  eval/             scenarios, results (ignored), baselines, runner docs
  e2e/              optional Playwright smoke (development-only)
  docs/             harness, testing, deployment, build-out plan and screenshots
  web/              the shell (vanilla JS, no build, no external requests)
    theme/          shared theme: tokens, controls, self-hosted type
      theme.css     palette, type, base resets, .eyebrow / .badge / .btn
      fonts.css     @font-face rules
      fonts/        the four typefaces and their OFL licence texts
  tests/            unittest suite
  docs/             screenshots and harness/fieldbook guide
```

## Licence

Pinax source code, documentation and benchmark fixtures are licensed under the
**Apache License, Version 2.0** — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

AUGURY and Phyllomancy are separately Apache-2.0; OrgStandardsBot, the
vendored soil skill and [`soilengine`](https://github.com/RegeneratusLabs/soilengine)
are MIT. The `soilengine` checkout keeps its own licence.
Capability repositories, model weights, standards documents and datasets carry
their own licences (see each pack's repository and model card); this repository
does not redistribute model weights. The self-hosted typefaces are under the
SIL Open Font License 1.1; the licence texts are in `web/theme/fonts/`.
