"""J2-J6 on the server: CORS and the device token for the app's origin, the update gate,
pending notifications, APK downloads, and offline replays that never double an entry."""

from __future__ import annotations

import json
import uuid

import pytest

ORIGIN = "https://localhost"


@pytest.fixture()
def client(db_url):
    from fastapi.testclient import TestClient

    from healthtracker.api.main import app
    from healthtracker.db import use_database

    use_database(db_url)
    return TestClient(app)


@pytest.fixture()
def token(db_url):
    from healthtracker.db import connect, use_database
    from healthtracker.screen.devices import add_device

    use_database(db_url)
    with connect() as conn:
        return add_device(conn, f"phone-{uuid.uuid4().hex[:8]}", "phone")[1]


def test_preflight_and_cors_headers(client, token):
    pre = client.options("/api/today", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "GET",
                                                "Access-Control-Request-Headers": "authorization,x-app-version"})
    assert pre.status_code == 200 and pre.headers["access-control-allow-origin"] == ORIGIN
    r = client.get("/api/profile", headers={"Origin": ORIGIN, "Authorization": f"Bearer {token}", "X-App-Version": "5"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == ORIGIN
    assert r.headers["x-api-version"]
    other = client.get("/api/profile", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in other.headers


def test_the_app_origin_needs_a_device_token(client):
    r = client.get("/api/profile", headers={"Origin": ORIGIN})
    assert r.status_code == 401 and "device token" in r.json()["detail"]
    assert r.headers["access-control-allow-origin"] == ORIGIN  # the app can read why
    assert client.get("/api/version", headers={"Origin": ORIGIN}).status_code == 200
    assert client.get("/api/profile").status_code == 200  # the browser on the tailnet, same origin, as before


def test_an_old_app_is_told_to_update(client, token):
    from healthtracker.db import connect, execute

    with connect() as conn:
        execute(conn, """UPDATE analytics.rule_parameter SET value = 50
                         WHERE rule_id = 'ANALYSIS_SCREENTIME' AND name = 'min_app_version'""")
    try:
        h = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}
        old = client.get("/api/profile", headers={**h, "X-App-Version": "49"})
        assert old.status_code == 426 and old.headers["x-min-app-version"] == "50"
        assert client.get("/api/profile", headers={**h, "X-App-Version": "50"}).status_code == 200
        assert client.get("/api/version", headers={**h, "X-App-Version": "1"}).json()["min_app_version"] == 50
    finally:
        with connect() as conn:
            execute(conn, """UPDATE analytics.rule_parameter SET value = 1
                             WHERE rule_id = 'ANALYSIS_SCREENTIME' AND name = 'min_app_version'""")


def test_pending_notifications_use_code_made_text(client, seeded):
    out = client.get(f"/api/notifications/pending?day={seeded['end']}").json()
    ids = [n["id"] for n in out["notifications"]]
    assert f"briefing:{seeded['end']}" in ids
    for n in out["notifications"]:
        assert n["channel"] in ("briefing", "medication", "experiments")
        if n["channel"] == "medication":
            assert n["sensitive"] and n["title"] == "Check-in"  # the title never names anything


def test_downloads_serve_the_published_apk(client, tmp_path, monkeypatch):
    from healthtracker.api.routes import app_support

    monkeypatch.setattr(app_support, "apk_dir", lambda: tmp_path)
    assert client.get("/downloads/").status_code == 404
    (tmp_path / "training-log-0.2.0.91.apk").write_bytes(b"PK fake apk")
    (tmp_path / "version.json").write_text(json.dumps({"file": "training-log-0.2.0.91.apk", "version_name": "0.2.0.91",
                                                       "version_code": 91}))
    page = client.get("/downloads/").text
    assert 'href="/downloads/training-log-0.2.0.91.apk"' in page  # what Obtainium's HTML source looks for
    apk = client.get("/downloads/training-log-0.2.0.91.apk")
    assert apk.status_code == 200 and apk.headers["content-type"] == "application/vnd.android.package-archive"
    assert client.get("/downloads/other.apk").status_code == 404     # only the file version.json names
    assert "root:" not in client.get("/downloads/%2e%2e%2fversion.json").text
    assert client.get("/api/version").json()["latest_app"]["version_code"] == 91


def test_offline_replays_never_double_an_entry(client):
    cid = str(uuid.uuid4())
    body = {"ml": 330, "ts": "2031-05-05T15:00:00+00:00", "client_uuid": cid}
    a = client.post("/api/water", json=body).json()
    b = client.post("/api/water", json=body).json()
    assert a["id"] == b["id"] and b.get("replayed")
    assert len([e for e in client.get("/api/water/2031-05-05").json()["entries"] if e["id"] == a["id"]]) == 1
