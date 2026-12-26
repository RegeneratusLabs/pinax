# Contributing to Pinax

Pinax is a local-first fieldbook, capability shelf, and model harness for
regenerative agriculture. Contributions are welcome: bug fixes, documentation,
new capability pack manifests, model-format support, tests, and evaluation
scenarios.

By participating, you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
Contributions are licensed under the project's [Apache License 2.0](LICENSE)
unless explicitly stated otherwise.

## Ground rules

- **Local is the default.** Production selection must stay local unless an
  operator explicitly enables a role in `PINAX_REMOTE_ROLES` *and* supplies
  the provider's API-key environment variable. Do not bypass that gate.
- **One model slot.** Case stages, evaluations, briefings, and interactive
  readers share the single-model slot. Changes must preserve that ordering and
  stop owned processes they start.
- **No secrets or private data in the repo.** Never commit API keys, `.env`
  files with real values, local case data, uploaded photos, weights, or
  `eval/private/`. Benchmark outputs belong in `eval/results/` unless they are
  intentionally sanitized baselines under `eval/baselines/`.
- **Tests must not require live engines, weights, or provider APIs.** Use the
  standard-library fake servers and temporary roots in `tests/`. Live checks
  are documented in [docs/testing.md](docs/testing.md) and are manual.
- **No background model downloads.** Model installs are explicit, verified
  requests; managed prestaged weights are staged by an operator.
- **Runtime stays stdlib Python plus the no-build web shell.** Browser tooling
  and Playwright are development-only.

## Development

Requirements: Python 3.10+ (CI runs 3.10 and 3.12), Node.js 20+ for the web
syntax check, and git.

```bash
cp deploy/pinax.env.local.example deploy/pinax.env.local   # optional local config; never commit
./scripts/check
```

`scripts/check` runs the unit/fake-provider suite, `compileall`, `node --check
web/app.js`, and `git diff --check`. The optional browser smoke needs
development-only Playwright:

```bash
python3 e2e/smoke.py
```

Run the app from the checkout:

```bash
python3 -m pinax.server --root . --host 127.0.0.1 --port 8100
```

To exercise live engines or a provider API, use a throwaway root and read
[docs/testing.md](docs/testing.md) first. Never paste a key into a command
saved to shell history on a shared host; use a `0600` env file outside the
repository.

## Where things live

| Path | Purpose |
| --- | --- |
| `pinax/` | HTTP app, scheduler/supervisor, grounding validators, fieldbook, reports, evaluations, benchmark |
| `packs/`, `agents/`, `models/` | Declarative manifests; see [docs/harness.md](docs/harness.md) |
| `web/` | No-build shell; self-hosted theme and fonts |
| `eval/` | Synthetic scenarios, sanitized baselines, benchmark runner docs |
| `docs/` | Harness guide, deployment runbook, testing/live-check notes |
| `tests/` | Unit and fake-provider tests; the suite runs offline |

## Pull requests

- Keep changes focused and explain the user-visible reason.
- Add or update tests for behaviour changes. Fixes for a grounding or security
  bug should include a regression test.
- Update the relevant docs and, if appropriate, `CHANGELOG.md`.
- Fill out the pull-request checklist, especially the data/secret and egress
  questions.
- Do not include generated benchmark output, screenshots of private data, or
  model weights.

## Reporting bugs and requesting features

Use the GitHub issue templates. For a vulnerability, follow
[SECURITY.md](SECURITY.md) instead of opening a public issue.

## Adding a capability, model, or agent

Start with [docs/harness.md](docs/harness.md) and [docs/deployment.md](docs/deployment.md).
New manifests should validate with the shipped loaders and tests; examples of
managed/prestaged models, remote providers, pack stages, and agents are in
those documents. Capability engines and model weights remain separate projects
with their own repositories and licences.
