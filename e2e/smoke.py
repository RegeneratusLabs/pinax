#!/usr/bin/env python3
"""Optional developer browser smoke for the Pinax shell (desktop + 390 px).

Requires the *development-only* Python Playwright package and a Chromium build:

    python3 -m pip install playwright && python3 -m playwright install chromium
    python3 e2e/smoke.py

It serves a throwaway root (symlinks to this checkout's web/, packs/, agents/,
models/ and a fresh data/ directory), so it never touches the real data store.
No runtime dependency is added to Pinax and nothing is sent off the machine.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from pinax.server import App, Handler, Server  # noqa: E402


def free_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_http(url: str, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.5) as response:
                if response.status == 200:
                    return
        except Exception:
            time.sleep(0.05)
    raise RuntimeError(f"server did not answer at {url}")


def post_json(url: str, payload: dict) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headed", action="store_true", help="show the Chromium window (debugging)")
    parser.add_argument("--keep", action="store_true", help="keep the temporary root and print it")
    args = parser.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover - optional dev tooling
        print("e2e: Python Playwright is not installed (development-only):", exc, file=sys.stderr)
        print("e2e: install with: python3 -m pip install playwright && python3 -m playwright install chromium",
              file=sys.stderr)
        return 2

    tmp = tempfile.TemporaryDirectory(prefix="pinax-e2e-")
    root = Path(tmp.name)
    for name in ("web", "packs", "agents", "models"):
        os.symlink(REPO / name, root / name)
    app = App(root)
    httpd = Server(("127.0.0.1", 0), Handler)
    httpd.app = app
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    console_errors: list[str] = []
    try:
        wait_http(base + "/api/health")
        # A report so a briefing can be generated without any model.
        post_json(base + "/api/agents/augury-narrator/reports", {
            "schema": 1, "kind": "eval", "summary": "eval: 42% top-1",
            "outcome": "ok", "metrics": {"accuracy": 0.42, "n": 50},
        })
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not args.headed)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: console_errors.append(f"pageerror: {exc}"))
            page.goto(base + "/", wait_until="domcontentloaded")
            page.wait_for_selector("#cards .card", timeout=15000)
            assert "Pinax" in page.title() or page.locator(".brand-name").inner_text().strip() == "Pinax"
            print("shelf: ok")

            # Fieldbook: create case -> add note -> run analysis -> facts-only report -> evaluation
            page.click("#railCases")
            page.wait_for_selector("#casesView:not([hidden])", timeout=10000)
            page.click('[data-action="toggle-new-case"]')
            page.fill('#newCaseForm input[name="title"]', "E2E smoke case")
            page.click('#newCaseForm button[type="submit"]')
            page.wait_for_url("**/#/cases/case-*", timeout=10000)
            page.wait_for_selector("#caseTitle", timeout=10000)
            page.click("#addItemPanel summary")
            page.wait_for_selector("#itemKind", state="visible", timeout=10000)
            page.select_option("#itemKind", "note")
            page.fill('#itemKindFields textarea[name="text"]', "Compacted wheel track at the gate.")
            page.click('#itemForm button[type="submit"]')
            page.wait_for_selector("#caseItems .item-card", timeout=10000)
            page.click("#runCaseBtn")
            page.wait_for_function("document.querySelector('#caseReport').textContent.includes('facts-only')",
                                   timeout=20000)
            page.wait_for_selector('#caseEvaluations [data-action="run-evaluation"]', timeout=10000)
            page.click('#caseEvaluations [data-action="run-evaluation"]')
            page.wait_for_selector("#caseEvaluations .eval-card", timeout=20000)
            assert "deterministic-only" in page.locator("#caseEvaluations").inner_text().lower()
            assert "no model review was kept" in page.locator("#caseEvaluations").inner_text().lower()
            print("case + field report + deterministic-only evaluation: ok")

            # Agents: egress policy, both roles, no remote warning with default env
            page.click("#railAgents")
            page.wait_for_selector("#agentsView:not([hidden])", timeout=10000)
            page.wait_for_selector("#harnessStatus .role-panel", timeout=10000)
            harness_text = page.locator("#harnessStatus").inner_text()
            lowered = harness_text.lower()
            assert "PINAX_REMOTE_ROLES" in harness_text
            assert "local-only policy" in lowered
            assert "curator" in lowered and "evaluator" in lowered
            assert "remote egress is active" not in lowered
            print("agents / egress policy panel: ok")

            # Briefings: generate a facts-only briefing, then evaluate it
            page.click("#railBriefings")
            page.wait_for_selector("#briefingsView:not([hidden])", timeout=10000)
            page.click('#briefingForm button[type="submit"]')
            page.wait_for_selector("#briefingList .list-card", timeout=20000)
            page.click("#briefingList .list-card")
            page.wait_for_selector("#briefingDetail .report-status", timeout=15000)
            assert "facts-only" in page.locator("#briefingDetail").inner_text().lower()
            page.wait_for_selector('#briefingEvaluations [data-action="run-evaluation"]', timeout=10000)
            page.click('#briefingEvaluations [data-action="run-evaluation"]')
            page.wait_for_selector("#briefingEvaluations .eval-card", timeout=20000)
            assert "deterministic-only" in page.locator("#briefingEvaluations").inner_text().lower()
            print("briefing + deterministic-only evaluation: ok")

            # Evaluations route: list and detail
            page.click("#railEvaluations")
            page.wait_for_selector("#evaluationsView:not([hidden])", timeout=10000)
            page.wait_for_selector("#evaluationList .list-card", timeout=15000)
            count = page.locator("#evaluationList .list-card").count()
            assert count >= 2, count
            page.click("#evaluationList .list-card")
            page.wait_for_selector("#evaluationDetail .eval-section", timeout=10000)
            detail_text = page.locator("#evaluationDetail").inner_text()
            assert "deterministic metrics" in detail_text.lower()
            assert "no model review was kept" in detail_text.lower()
            print("evaluations list/detail: ok")

            # Mobile viewport: no horizontal overflow at 390 px
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            overflow = page.evaluate(
                "() => ({doc: document.documentElement.scrollWidth, win: window.innerWidth})")
            assert overflow["doc"] <= overflow["win"] + 1, overflow
            print("390 px layout: ok", overflow)
            browser.close()
        if console_errors:
            raise AssertionError("browser console errors: " + " | ".join(console_errors[:5]))
        print("e2e smoke: passed")
        if args.keep:
            print("root:", root)
            return 0
        return 0
    finally:
        httpd.shutdown()
        httpd.server_close()
        app.shutdown()
        if not args.keep:
            tmp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
