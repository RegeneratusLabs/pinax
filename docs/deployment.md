# Deploying Pinax

Pinax runs as a single stdlib-Python process with a loopback web shell. The
default profile is **100% local**: no remote model is eligible unless the
operator names its role in `PINAX_REMOTE_ROLES` *and* sets the provider's
API-key environment variable. Pinax has no authentication layer yet; keep it
on loopback and expose it only through Tailscale Serve or an authenticated
reverse proxy.

## Profile matrix

| Profile | Environment | Curator | Evaluator |
| --- | --- | --- | --- |
| Local production (default) | no `PINAX_REMOTE_ROLES`; local high model staged | local high `minicpm-v-4-7-35b-a3b` (priority 200), else local 1B/5-2B if installed | local high 200; else deterministic-only (the optional 1B local model can serve as a smaller local evaluator) |
| Limited-hardware testing API | `PINAX_REMOTE_ROLES=curator,evaluator` + `PINAX_MODELBEST_API_KEY` | ModelBest `minicpm5-15b-a2-5b` (priority 300); local fallback if key missing | ModelBest 300; local fallback if key missing |
| Local curator + API evaluator | `PINAX_REMOTE_ROLES=evaluator` + key | local high 200, else local fallback | ModelBest 300 |
| Forced local override | `PINAX_CURATOR_MODEL` / `PINAX_EVALUATOR_MODEL` | forced id only if installed and it declares the role; otherwise no model | same rule |
| Forced remote override without role permission | override env to a provider id | rejected: no model, no fallback, no remote call | rejected: deterministic-only, no fallback |

A blocked override returns **no model** for that role; it never falls through
to normal priority selection. A blocked remote call or a runtime model error
degrades to facts-only / deterministic-only results with a reason; Pinax never
silently sends data to a provider and never automatically falls back across
providers.

What a remote provider receives while a role is selected: the synthesis
evidence packet for curator calls; for evaluator calls the target evidence
packet, the validated candidate blocks and deterministic metrics. Case photos
and raw uploaded files are not part of those packets.

## Engine checkouts and the deterministic soil engine

Pinax wraps existing checkouts rather than bundling them. On the target box,
put them where the pack defaults or `PINAX_<ID>_DIR` point: AUGURY
(`PINAX_AUGURY_DIR`), Phyllomancy (`PINAX_PHYLLOMANCY_DIR`), OrgStandardsBot
(`PINAX_ORGSTANDARDSBOT_DIR`) and the deterministic soil engine (`PINAX_SOIL_DIR`).
The soil pack requires `soilengine/cli.py` and `profiles/default.json`; the
shipped default is the sibling `../soilengine`, so clone
[`soilengine`](https://github.com/RegeneratusLabs/soilengine) beside Pinax or set
`PINAX_SOIL_DIR` to a checkout readable by the `pinax` user. The soil stage
takes no model slot, needs no GPU and runs offline. The default skills tree is vendored at
`<root>/skills/soil/soil-amendment-engine/SKILL.md`; set `PINAX_SKILLS_DIR` if
you want to use a different skills checkout.

## Host preparation

```bash
sudo useradd --system --home /opt/pinax --shell /usr/sbin/nologin pinax
sudo mkdir -p /opt/pinax /etc/pinax /var/backups/pinax
sudo chown -R pinax:pinax /opt/pinax
# Put the Pinax checkout at /opt/pinax (web/, packs/, agents/, models/, pinax/).
# Runtime state is created under /opt/pinax/data.
sudo install -m 0644 deploy/pinax.service /etc/systemd/system/pinax.service
sudo install -m 0600 -o root -g root /dev/null /etc/pinax/pinax.env
sudo editor /etc/pinax/pinax.env   # copy one of the deploy/*.example files; never commit it
sudo systemctl daemon-reload
sudo systemctl enable --now pinax.service
```

`deploy/pinax.service` runs:

```text
python3 -m pinax.server --root /opt/pinax --host 127.0.0.1 --port 8100
```

The service user writes only `/opt/pinax/data`; `--root` (or `PINAX_HOME`)
lets the unit point at the checkout and state independently of where the
package is installed. `PINAX_HOME` is also honoured by `python3 -m
pinax.benchmark`.

## Local production profile (100% local)

Start from `deploy/pinax.env.local.example`. Leave `PINAX_REMOTE_ROLES`
unset/empty and do not put a provider key in the service environment. Then
Pinax can select only local manifests. Point `PINAX_VLLM` at the vLLM binary
(default `vllm` from `PATH`) if it is in a virtualenv.

### Stage the high-end local model

Weights are **not downloaded in the background**. Stage the pinned snapshot
explicitly on the target box; the manifest's sha256 list comes from this
revision:

- Repository: `openbmb/MiniCPM-V-4.7-35B-A3B`
- Pinned revision: `98e79ba972b586ac6146d3505771ce1467e199ba`
- Licence: Apache-2.0 (keep the upstream `LICENSE`/attribution with the weights)
- Directory: `/opt/pinax/data/models/minicpm-v-4-7-35b-a3b/`

```bash
/opt/pinax/.venv/bin/pip install -U "vllm" "huggingface_hub[hf_transfer]"
/opt/pinax/.venv/bin/hf download openbmb/MiniCPM-V-4.7-35B-A3B \
  --revision 98e79ba972b586ac6146d3505771ce1467e199ba \
  --local-dir /opt/pinax/data/models/minicpm-v-4-7-35b-a3b
# Optional sanity check of a few declared hashes:
cd /opt/pinax/data/models/minicpm-v-4-7-35b-a3b
sha256sum model-00001-of-00016.safetensors tokenizer.json config.json
chown -R pinax:pinax /opt/pinax/data/models/minicpm-v-4-7-35b-a3b
```

The manifest declares 24 artifacts (16 safetensors shards, `tokenizer.json`,
`tokenizer_config.json`, `model.safetensors.index.json`, `config.json`,
`generation_config.json`, `chat_template.jinja`, `preprocessor_config.json`,
`processor_config.json`) totalling 70,446,032,576 bytes. Pinax refuses a
missing or hash-mismatched artifact before starting vLLM; it reports an empty
or missing model directory as not installed. `install_model` for a prestaged
manifest returns staging instructions only and never starts a download.

The manifest launches:

```text
{PINAX_VLLM} serve <model_dir> --served-model-name MiniCPM-V-4.7-35B-A3B \
  --host 127.0.0.1 --port 8091 --max-model-len 16384 \
  --gpu-memory-utilization 0.9 --trust-remote-code
```

`--trust-remote-code` is required by the model catalog for MiniCPM-V 4.7.
Sampling in the manifest follows the model card: `temperature=0.7`, `top_p=0.95`,
`top_k=100`, `min_p=0.0`, `presence_penalty=0.0`, `repetition_penalty=1.03`,
`max_tokens=2000`, with `enable_thinking=false` so the JSON synthesis is not
crowded out by a reasoning block. Pinax's single model slot starts this server
only for a synthesis/evaluation stage and stops it afterwards.

**Hardware caveat:** the MiniCPM catalog's estimator puts bf16 serving at
roughly **73.6 GB of GPU memory per GPU at 16,384 tokens**; the manifest's
`memory_mb` guard is an estimate (76,000 MB), not a measurement. An 80 GB GPU
is the realistic minimum here; measure the actual footprint (`nvidia-smi`,
vLLM startup log) and lower `--max-model-len` or use a quantized variant if
needed. Do not assume an OOM is recoverable inside one job.

### Smaller local box

`models/minicpm-v-4-7-1b/model.json` is an optional smaller local manifest
(roles curator + evaluator, priority 50, vLLM port 8092, `--max-model-len
8192`, `--trust-remote-code`, declared `memory_mb` 6000 as a guard) for boxes
that cannot host the 35B-A3B. Stage it explicitly at revision
`ad9bf379feb71204c888b22923d63322452407f9` into
`/opt/pinax/data/models/minicpm-v-4-7-1b/`; its 8 artifacts total
3,129,058,503 bytes (Apache-2.0). If it is not staged, the local evaluator
simply has no local model and evaluation stays deterministic-only. Local
MiniCPM5-2B (curator only, priority 10) remains the constrained GGUF fallback.
Pinax never falls back to a remote model on the local profile.

### Verify local production

```bash
curl -s http://127.0.0.1:8100/api/health | python3 -m json.tool
curl -s http://127.0.0.1:8100/api/harness | python3 -m json.tool
# remote_roles should be [], and curator/evaluator selections should name only local ids.
curl -s http://127.0.0.1:8100/api/models | python3 -m json.tool
curl -s http://127.0.0.1:8100/api/scheduler | python3 -m json.tool
python3 -m pinax.benchmark --root /opt/pinax --tag local-high
```

Run a real case with a weed photo, a leaf photo/questionnaire and a standards
question, then evaluate the field report and the briefing. `GET /api/harness`
reports `remote_roles`, skipped candidates and rejected overrides.

## Limited-hardware testing profile (ModelBest API)

Start from `deploy/pinax.env.testing-api.example`:

```bash
PINAX_HOME=/opt/pinax
PINAX_REMOTE_ROLES=curator,evaluator
PINAX_MODELBEST_API_KEY=<from your secret store>
```

Place the file at `/etc/pinax/pinax.env`, root-owned mode `0600`, outside the
repository. With both roles allowed and the key present, ModelBest
`MiniCPM5-15B-A2.5B` (manifest id `minicpm5-15b-a2-5b`, priority 300) is first
pick for curator and evaluator; local models remain the fallback when the key
is absent. The model is the same for curator and evaluator in this profile, so
evaluation is flagged `same_as_target_model` / self-review in the API and UI;
it is not an independent judge.

For local curator + API evaluator only set `PINAX_REMOTE_ROLES=evaluator` (plus
the key) and stage a local curator model. A role absent from
`PINAX_REMOTE_ROLES` is never eligible, even if a key exists.

### Key handling and rotation

- Pinax reads API keys from the environment variable named in the provider
  manifest (`PINAX_MODELBEST_API_KEY` for ModelBest) at call time. Keys are
  never written to the repo, model manifests, job logs, evaluation records or
  API responses; `/api/harness` exposes only the variable name.
- To rotate: update `/etc/pinax/pinax.env` (`sudo install -m 0600` / editor as
  root), `sudo systemctl restart pinax.service`, then verify `/api/health` and
  `/api/harness`. Revoke the old key at the provider.
- `grep -RIn 'Bearer ' /opt/pinax/data/logs` should never show a real token.

## Backup, restore, logs and upgrades

```bash
# State only; model weights are excluded by default:
scripts/backup-data.sh -o /var/backups/pinax/data-$(date -u +%F).tar.gz
# Include weights explicitly only if you mean to:
scripts/backup-data.sh --with-models -o /var/backups/pinax/full.tar.gz

# Restore into an empty or matching root:
sudo mkdir -p /opt/pinax-restore
sudo tar -xzf /var/backups/pinax/data-YYYY-MM-DD.tar.gz -C /opt/pinax-restore
# Stop the service before replacing /opt/pinax/data; keep a copy of the old data/.
```

The archive contains `data/cases` (including uploaded files), `data/reports`,
`data/briefings`, `data/evaluations` and logs, but not `data/models` unless
asked. After restore, verify a case, a briefing and its evaluation open in the
shell. Model weights are reproducible from their pinned revisions above.

Runtime logs live under `/opt/pinax/data/logs/`; jobs are in memory and vanish
on restart. A case persisted as `running` (or a run persisted as `running`) is
reconciled at startup to `failed` with an interruption reason, so the UI never
shows phantom running work; run analysis again after a restart. Uploaded
photos and weights account for most disk use: watch `data/models` (about 70 GB
for the 35B-A3B), `data/cases` and backups. Model installs/downloads are
explicit, never background.

Upgrade/rollback: pull the new checkout to `/opt/pinax` (or swap a release
directory), run `./scripts/check`, restart the unit, and re-run the
verification curls and a benchmark. Keep the previous checkout/data backup for
rollback; evaluation and case records are immutable once written, so do not
hand-edit files under `data/evaluations`, `data/briefings` or `data/cases`.

## Network exposure

The unit binds `127.0.0.1` only. To reach it from the tailnet, use Tailscale
Serve (or an authenticated reverse proxy) on the target node, for example:

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:8100
```

Because a loopback-bound Pinax refuses cross-origin mutation and unknown Host
headers, tell it the exact public proxy host:port (the Host header a browser
sends through Tailscale Serve) in the service environment:

```bash
PINAX_TRUSTED_HOSTS=pinax.example.ts.net:8443
```

`PINAX_TRUSTED_HOSTS` is a comma-separated exact allowlist (no wildcards,
schemes or paths). It only relaxes the Host allowlist for loopback-bound POSTs;
`Origin` must still match `Host`, so a different web origin cannot submit
mutations. Keep loopback and `localhost` entries working automatically. Without
this setting, GET pages load through the proxy but POSTs such as creating a case
return `403 cross-origin request refused`. Restart the service after changing it.

Pinax currently has **no user accounts, RBAC or authentication**. Anyone who
can reach the proxy can create cases, upload files, submit reports and run
models; do not expose it publicly. Treat the tailnet/proxy identity as the
only access control and revisit this limitation before multi-user use.

## Dev-host engine validation (2026-12-26)

The engine stages themselves were exercised on the development host through
the hub using the existing AUGURY, Phyllomancy and OrgStandardsBot checkouts
(see `eval/baselines/real-engines-2026-12-26.json`): AUGURY and Phyllomancy
returned cited stage findings and OrgStandardsBot returned an honest
citation-verifier refusal with sources; all field reports were facts-only
because no curator model was installed. This does **not** validate the
target-box service, vLLM, the 35B-A3B model or the API profiles below.

## Target-box checklist (not verified on this dev host)

- [ ] `pinax.service` starts as the non-login `pinax` user with `/etc/pinax/pinax.env` mode 0600.
- [ ] `/api/health`, `/api/harness`, `/api/models`, `/api/scheduler` answer on loopback.
- [ ] With no `PINAX_REMOTE_ROLES`, `/api/harness.remote_roles == []` and no provider key is needed.
- [ ] Staged 35B-A3B snapshot passes Pinax's start-time sha256 verification; vLLM starts on 8091 and answers `/v1/models`; memory use is measured.
- [ ] One real case runs through its engine stage(s), field report and evaluation; self-review caveat is visible when applicable.
- [ ] Backup restores into a temporary root with cases, reports, briefings and evaluations intact.
- [ ] No secret appears in tracked files, `/opt/pinax/data/logs` or `/api/harness`.
