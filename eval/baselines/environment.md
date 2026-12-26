# Pinax benchmark environment baseline (not a quality baseline)

Captured on this development host before any provider key was supplied. No
live model/API benchmark baseline had been run at capture time. A later live
ModelBest API self-review baseline is recorded separately in
`modelbest-api-2026-12-26.{json,md}`; local model/vLLM checks remain unrun.
Real engine **stages** were validated separately with the hub and are recorded
in `real-engines-2026-12-26.json`; no curator model was installed, so the field
reports were facts-only.

- Python: 3.12.3
- CPU: 6 cores, about 15 GB RAM
- GPU: none (no `nvidia-smi`, no GPU)
- vLLM: absent; local vLLM weights not installed
- Local curator GGUF (`MiniCPM5-2B`): not installed; no `llama-server` on PATH
- `PINAX_MODELBEST_API_KEY`: not present
- Real engine checkouts: AUGURY, Phyllomancy (`pest-disease`), OrgStandardsBot present

## What did run

The synthetic scenario corpus was loaded and validated (all 18 scenarios), then
the benchmark runner reported every scenario as `unavailable` because no
candidate model is installed:

`no available model declares role curator; skipped minicpm5-15b-a2-5b (policy), minicpm-v-4-7-35b-a3b / minicpm-v-4-7-1b / minicpm5-2b (not installed)`

That is an honest environment snapshot, not a score.

```bash
# rerun on this host
python3 -m pinax.benchmark --root . --tag environment
```

## Checks not run on this host

- live ModelBest API curation/evaluation baseline (no PINAX_MODELBEST_API_KEY present)
- real local curator/evaluator model run on local MiniCPM5-2B (weights not installed; no llama-server on PATH)
- local MiniCPM-V 4.7 35B-A3B vLLM startup and baseline (no GPU, no vllm, weights not staged); 1B vLLM startup likewise not run
- target-box systemd service validation (needs the target host)
- browser smoke with a real model review / self-review caveat (the no-engine smoke and fake-model benchmark ran; the real stage runs were headless)

## Expected commands on the target box

    python3 -m pinax.benchmark --root /opt/pinax --tag local-high
    PINAX_REMOTE_ROLES=curator,evaluator PINAX_MODELBEST_API_KEY=... python3 -m pinax.benchmark --root /opt/pinax --tag modelbest-api
    curl -s http://127.0.0.1:8100/api/health
    curl -s http://127.0.0.1:8100/api/harness

See `eval/README.md`, `docs/testing.md` and `docs/deployment.md`.
