"""Capture UI screenshots for the README into docs/screenshots/.

Needs the app running locally (default http://localhost:8765) and the demo accounts from
`python -m gpuproof.cli seed-users` (passwords are read from data/demo_accounts.txt and never printed).
Uses Playwright with the installed Google Chrome:

    pip install playwright        # in any virtualenv; no browser download needed
    python scripts/screenshots.py [base_url]
"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots"
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8765").rstrip("/")
ACCOUNTS = {line.split("\t")[0]: line.split("\t")[2].strip()
            for line in (ROOT / "data" / "demo_accounts.txt").read_text().splitlines() if line.count("\t") >= 2}


def shot(page, name: str, path: str, wait: str | None = None, full: bool = False, after=None) -> None:
    page.goto(BASE + path, wait_until="networkidle")
    if wait:
        page.locator(wait).first.wait_for(state="visible", timeout=15000)
    if after:
        after(page)
    page.wait_for_timeout(900)
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("saved", name)


def login(ctx, user: str):
    page = ctx.new_page()
    page.goto(BASE + "/login", wait_until="networkidle")
    page.fill("input[autocomplete=username]", user)
    page.fill("input[type=password]", ACCOUNTS[user])
    page.click("button.btn.primary")
    page.wait_for_url(lambda u: "/login" not in u, timeout=15000)
    return page


def main(pages: list[tuple]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        for who, items in pages:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2, color_scheme="light")
            page = login(ctx, who) if who else ctx.new_page()
            for it in items:
                shot(page, *it)
            ctx.close()
        browser.close()


def demo_list(page):
    page.get_by_role("button", name="See demo listings").click()
    page.wait_for_timeout(1500)


def advisor_run(page):
    page.fill("textarea", "We run nightly fine-tuning of 7B models and serve a small vLLM endpoint by day. Renters should only "
                          "reach SSH and port 8000 from their own office ranges. One air-cooled rack; the room gets hot in summer.")
    page.get_by_role("button", name="Review my setup").click()
    page.get_by_text("Reviewing").wait_for(state="detached", timeout=60000)
    page.wait_for_timeout(1000)


DEFAULT = [
    (None, [("01-landing", "/", "h1")]),
    ("demo-renter", [("02-market", "/market", ".card-h", False, demo_list),
                     ("03-health-report", "/market?gpu=gpu-00106", ".drawer-s"),
                     ("04-evidence-dropped", "/market?gpu=gpu-00327", ".drawer-s"),
                     ("05-rental", "/rentals/rent-2a9c397764", ".card"),
                     ("06-sla-document", "/sla?id=sla-526b345db9", ".card"),
                     ("07-renter-alert", "/alerts", "h1")]),
    ("demo-owner", [("08-owner-fleet", "/owner", ".tabs"),
                    ("09-owner-network-security", "/owner?gpu=gpu-00067&tab=security", ".tabs"),
                    ("10-ai-advisor", "/advisor", "textarea", False, advisor_run),
                    ("11-cluster", "/clusters/cl10", "h1")]),
    ("admin", [("12-admin-spend", "/admin", "h1")]),
]

if __name__ == "__main__":
    only = set(sys.argv[2].split(",")) if len(sys.argv) > 2 else None
    plan = [(who, [it for it in items if not only or it[0] in only]) for who, items in DEFAULT]
    main([(w, it) for w, it in plan if it])
