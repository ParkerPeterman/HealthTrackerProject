#!/usr/bin/env python3
"""Regenerate the README and docs screenshots from the demo database (never the real one).

    .venv/bin/healthtracker demo --days 120 --llm-days 1     # rebuild the synthetic athlete first
    .venv/bin/python scripts/screenshots.py [--build] [--no-dashboard] [--out docs/screenshots]

Starts the API (serving the built app) and the Streamlit dashboard on the demo database, then
captures every page with Playwright at a phone width (412 px) and a desktop width (1280 px). The
app has one (dark) theme, so there is one set. Medication is never in a picture: its endpoints
are answered empty for the browser. The Notifications page is shown as it looks once
COMP_SCREEN_EFFECTS and COMP_SCREEN_ADVICE are live, so the script switches those two on in the
demo database (and only there).

Check every image for anything personal before committing (names, medication, a real app list):
the demo is synthetic, but look anyway.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API_PORT, DASH_PORT = 8765, 8766
PHONE = {"viewport": {"width": 412, "height": 915}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True}
DESKTOP = {"viewport": {"width": 1280, "height": 800}, "device_scale_factor": 1}

# name, path, what to do before the picture, full page?
APP_PAGES = [
    ("app-today", "/", None, False),
    ("app-briefing", "/", "briefing", False),
    ("app-food", "/food", None, False),
    ("app-train", "/train", None, False),
    ("app-coach", "/more/coach", None, False),
    ("app-screens-today", "/more/screens", "tab:Today", True),
    ("app-screens-week", "/more/screens", "tab:Week", True),
    ("app-screens-apps", "/more/screens", "tab:Apps", False),
    ("app-screens-notifications", "/more/screens", "tab:Notifications", False),
    ("app-screens-sleep", "/more/screens", "tab:Sleep", False),
    ("app-screens-focus", "/more/screens", "tab:Focus", False),
    ("app-screens-coverage", "/more/screens", "tab:Coverage", True),
]
DASHBOARD_PAGES = [("dashboard-today", "/"), ("dashboard-trends", "/Trends"), ("dashboard-training", "/Training"),
                   ("dashboard-insights", "/Insights"), ("dashboard-coach-history", "/Coach_history")]


def demo_url() -> str:
    sys.path.insert(0, str(ROOT / "src"))
    from healthtracker.config import get_settings

    s = get_settings()
    if not s.demo_database_url or s.demo_database_url == s.database_url:
        sys.exit("DEMO_DATABASE_URL must be set and differ from DATABASE_URL")
    return s.demo_database_url


def wait(url: str, timeout: float = 60) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=2)
            return
        except OSError:
            time.sleep(0.5)
    sys.exit(f"{url} did not come up")


@contextmanager
def servers(db: str, dashboard: bool):
    env = {**os.environ, "HT_DATABASE_URL": db, "LLM_ENABLED": "false"}
    procs = [subprocess.Popen([sys.executable, "-m", "uvicorn", "healthtracker.api.main:app", "--host", "127.0.0.1",
                               "--port", str(API_PORT), "--log-level", "warning"], env=env, cwd=ROOT)]
    if dashboard:
        procs.append(subprocess.Popen([sys.executable, "-m", "streamlit", "run", "src/healthtracker/dashboard/Today.py",
                                       "--server.port", str(DASH_PORT), "--server.headless", "true",
                                       "--browser.gatherUsageStats", "false"], env=env, cwd=ROOT,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    try:
        wait(f"http://127.0.0.1:{API_PORT}/api/health")
        health = json.load(urllib.request.urlopen(f"http://127.0.0.1:{API_PORT}/api/health"))
        if health["database"] != db.rsplit("/", 1)[-1]:
            sys.exit(f"the API is on {health['database']}, not the demo database")
        if dashboard:
            wait(f"http://127.0.0.1:{DASH_PORT}/")
        yield
    finally:
        for p in procs:
            p.terminate()
            p.wait(timeout=10)


def show_live_screen_parts(db: str) -> None:
    import psycopg

    with psycopg.connect(db) as conn:
        conn.execute("""UPDATE analytics.rule SET status = 'active'
                        WHERE rule_id IN ('COMP_SCREEN_EFFECTS', 'COMP_SCREEN_ADVICE')""")


def hide_medication(page) -> None:
    today = time.strftime("%Y-%m-%d")
    page.route("**/api/medication/**", lambda r: r.fulfill(json={"date": today, "medications": []}))
    page.route("**/api/medications**", lambda r: r.fulfill(json=[]))


def prepare(page, action: str | None) -> None:
    page.wait_for_load_state("networkidle")
    if action == "briefing":
        page.locator(".briefing").scroll_into_view_if_needed()
        page.locator(".briefing .sentence").nth(1).click()
        page.locator(".briefing").evaluate("el => el.closest('section').scrollIntoView({block: 'start'})")
    elif action and action.startswith("tab:"):
        page.get_by_role("radio", name=action[4:], exact=True).click()
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(600)


def capture(out: Path, dashboard: bool) -> list[Path]:
    from playwright.sync_api import sync_playwright

    written = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for suffix, ctx_args in (("", PHONE), ("-desktop", DESKTOP)):
            ctx = browser.new_context(**ctx_args, color_scheme="dark")
            page = ctx.new_page()
            hide_medication(page)
            for name, path, action, full in APP_PAGES:
                page.goto(f"http://127.0.0.1:{API_PORT}{path}")
                prepare(page, action)
                f = out / f"{name}{suffix}.png"
                page.screenshot(path=str(f), full_page=full)
                written.append(f)
            ctx.close()
        if dashboard:
            ctx = browser.new_context(viewport={"width": 1300, "height": 900})
            page = ctx.new_page()
            for name, path in DASHBOARD_PAGES:
                page.goto(f"http://127.0.0.1:{DASH_PORT}{path}")
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(3000)  # Streamlit renders after the socket connects
                f = out / f"{name}.png"
                page.screenshot(path=str(f))
                written.append(f)
            ctx.close()
        browser.close()
    return written


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "screenshots")
    ap.add_argument("--build", action="store_true", help="npm run build first (the API serves web/dist)")
    ap.add_argument("--no-dashboard", action="store_true")
    a = ap.parse_args()
    db = demo_url()
    if a.build or not (ROOT / "web" / "dist" / "index.html").exists():
        subprocess.run(["npm", "run", "build"], cwd=ROOT / "web", check=True)
    a.out.mkdir(parents=True, exist_ok=True)
    show_live_screen_parts(db)
    with servers(db, not a.no_dashboard):
        for f in capture(a.out, not a.no_dashboard):
            print(f.relative_to(ROOT) if f.is_relative_to(ROOT) else f)


if __name__ == "__main__":
    main()
