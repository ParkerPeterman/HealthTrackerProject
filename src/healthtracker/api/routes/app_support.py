"""J3, J4, J6: what the native app needs from the server.

* Versioning: every /api response carries X-API-Version and X-Min-App-Version. The app sends
  X-App-Version (its version code); an older app gets 426 and shows "update the app".
* CORS for the Capacitor origin (https://localhost). A cross-origin request must carry a valid
  device token: CORS opens the API to another origin, so the token is what admits the app.
* GET /api/notifications/pending: what the phone's WorkManager job may notify about, every text
  made by code (medication lines only from the approved templates, already filled).
* GET /downloads/: the latest signed APK and version.json, for Obtainium and the in-app banner.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import psycopg
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from healthtracker.api.deps import get_conn, local_date
from healthtracker.components import component_status, is_live
from healthtracker.config import get_settings
from healthtracker.db import connect, fetch_all, fetch_one

API_VERSION = 2          # bump when an app-visible contract changes
APP_ORIGINS = ("https://localhost", "http://localhost", "capacitor://localhost")
router = APIRouter(tags=["app"])


def min_app_version(conn: psycopg.Connection) -> int:
    row = fetch_one(conn, """SELECT value FROM analytics.rule_parameter
                             WHERE rule_id = 'ANALYSIS_SCREENTIME' AND name = 'min_app_version'""")
    return int(row["value"]) if row else 1


class AppGate(BaseHTTPMiddleware):
    """Version headers, the update gate, and the device-token check for the app's origin."""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        origin = request.headers.get("origin")
        app_version = request.headers.get("x-app-version")
        if (origin in APP_ORIGINS or app_version) and request.method != "OPTIONS":
            from healthtracker.api.routes.devices import bearer
            from healthtracker.screen.devices import device_for_token

            with connect() as conn:
                need = min_app_version(conn)
                ok = path in ("/api/version", "/api/health") or device_for_token(conn, bearer(request)) is not None
            if not ok:
                return JSONResponse({"detail": "this app needs a device token (Settings > This device)"},
                                    status_code=401)
            try:
                too_old = app_version is not None and int(app_version) < need
            except ValueError:
                too_old = True
            if too_old and path != "/api/version":
                resp = JSONResponse({"detail": "update the app", "min_app_version": need}, status_code=426)
                resp.headers["X-API-Version"], resp.headers["X-Min-App-Version"] = str(API_VERSION), str(need)
                return resp
        response = await call_next(request)
        response.headers["X-API-Version"] = str(API_VERSION)
        return response


@router.get("/api/version")
def version(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    latest = latest_apk()
    return {"api_version": API_VERSION, "min_app_version": min_app_version(conn),
            "latest_app": {k: latest[k] for k in ("version_code", "version_name")} if latest else None}


# ------------------------------------------------------------------ J4: local notifications
@router.get("/api/notifications/pending")
def pending_notifications(day: date | None = None, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    d = day or local_date(conn)
    out = []
    rec = fetch_one(conn, """SELECT id, created_at FROM analytics.recommendation
                             WHERE date = %s AND kind = 'daily' AND rendered_text IS NOT NULL""", (d,))
    if rec:
        out.append({"id": f"briefing:{d}", "channel": "briefing", "title": "Morning briefing",
                    "text": "Today's briefing is ready.", "sensitive": False})
    if is_live(component_status(conn), "COMP_MED_DISPLAY"):
        for m in fetch_all(conn, """SELECT medication_id, template, text FROM analytics.medication_message
                                    WHERE date = %s AND visible ORDER BY medication_id, template""", (d,)):
            out.append({"id": f"med:{d}:{m['medication_id']}:{m['template']}", "channel": "medication",
                        "title": "Check-in", "text": m["text"], "sensitive": True})  # an approved template, filled
    for a in fetch_all(conn, """SELECT a.id, a.action_text FROM analytics.recommendation_action a
                                JOIN analytics.recommendation r ON r.id = a.recommendation_id
                                WHERE r.date = %s AND a.rule_id = 'EXPERIMENT_PROTOCOL' AND a.visible""", (d,)):
        out.append({"id": f"exp:{d}:{a['id']}", "channel": "experiments", "title": "Experiment day",
                    "text": a["action_text"], "sensitive": True})
    return {"date": d, "notifications": out}


# ------------------------------------------------------------------ J6: the APK for Obtainium
def apk_dir() -> Path:
    return get_settings().apk_dir


def latest_apk() -> dict | None:
    f = apk_dir() / "version.json"
    try:
        info = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    return info if (apk_dir() / info.get("file", "")).is_file() else None


@router.get("/downloads/", include_in_schema=False)
def downloads() -> HTMLResponse:
    """A plain page with one link: Obtainium's HTML source finds the APK and reads the version
    from its file name (training-log-<version>.apk)."""
    info = latest_apk()
    if not info:
        return HTMLResponse("<p>No app build published yet.</p>", status_code=404)
    name = info["file"]
    return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><title>Training Log app</title>
<h1>Training Log {info['version_name']}</h1><p><a href="/downloads/{name}">{name}</a></p>
<p><a href="/downloads/version.json">version.json</a></p>""")


@router.get("/downloads/version.json", include_in_schema=False)
def downloads_version():
    info = latest_apk()
    return info if info else JSONResponse({"detail": "no build"}, status_code=404)


@router.get("/downloads/{name}", include_in_schema=False)
def downloads_file(name: str):
    info = latest_apk()
    if not info or name != info["file"]:
        return JSONResponse({"detail": "not found"}, status_code=404)
    return FileResponse(apk_dir() / name, media_type="application/vnd.android.package-archive",
                        headers={"Cache-Control": "no-cache"})

