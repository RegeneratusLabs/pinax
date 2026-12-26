# Optional browser smoke

`e2e/smoke.py` is a development-only Playwright script (Python Playwright, not
a runtime dependency). It serves a throwaway root with symlinks to this
checkout's `web/`, `packs/`, `agents/` and `models/`, plus a fresh `data/`, so
it never touches the real store or real model weights.

```bash
python3 -m pip install playwright      # development tooling only
python3 -m playwright install chromium
python3 e2e/smoke.py                   # headless by default; --headed to watch
```

It verifies the shelf, creating a case, adding a note, running the analysis
(facts-only with no curator model installed), Agents egress-policy panels,
generating a facts-only briefing, running deterministic-only evaluations from
both the case report and the briefing, the Evaluations list/detail routes, and
no horizontal overflow at 390 px. If Playwright is not installed, or you only
have the shell/Node tooling, follow the manual steps in
[docs/testing.md](../docs/testing.md#real-engines--browser-smoke--target-service).

This script was run successfully on this dev host in headless Chromium
(1440 px + 390 px); it is not part of `./scripts/check` and CI does not run a
browser.
