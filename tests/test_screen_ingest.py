"""I1: device tokens, the screen ingest endpoint, privacy on the way in, and categories."""

from __future__ import annotations

import gzip
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from healthtracker.screen import SCREEN_TABLES
from healthtracker.screen.categories import clean_domain, resolve

T0 = datetime(2026, 6, 1, 14, tzinfo=UTC)


def iso(dt: datetime) -> str:
    return dt.isoformat()


def test_domains_are_reduced_to_the_host():
    assert clean_domain("https://www.YouTube.com/watch?v=abc&t=3") == "youtube.com"
    assert clean_domain("mail.google.com/mail/u/0/#inbox") == "mail.google.com"
    assert clean_domain("user:pw@example.org:8080/x") == "example.org"
    assert clean_domain("localhost") is None and clean_domain("") is None


def test_category_resolution():
    m = {("package", "com.whatsapp"): "messaging_people", ("window_class", "firefox"): "browser",
         ("domain", "youtube.com"): "video", ("domain", "google.com"): "work"}
    assert resolve(m, "com.whatsapp") == "messaging_people"
    assert resolve(m, "firefox", "youtube.com", device_kind="desktop") == "video"
    assert resolve(m, "firefox", "mail.google.com", device_kind="desktop") == "work"  # parent domain
    assert resolve(m, "firefox", "unknown.net", device_kind="desktop") == "browser"
    assert resolve(m, "com.some.game", hint="game") == "games"                     # Android's own category
    assert resolve(m, "com.unknown") == "other"


@pytest.fixture()
def client(db_url):
    from fastapi.testclient import TestClient

    from healthtracker.api.main import app
    from healthtracker.db import use_database

    use_database(db_url)
    return TestClient(app)


@pytest.fixture()
def device(db_url):
    from healthtracker.db import connect, use_database
    from healthtracker.screen.devices import add_device

    use_database(db_url)
    with connect() as conn:
        dev_id, token = add_device(conn, f"test-{uuid.uuid4().hex[:8]}", "phone")
    return {"id": dev_id, "token": token}


def post(client, token, batch, gz=False):
    body = json.dumps(batch).encode()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if gz:
        body, headers["Content-Encoding"] = gzip.compress(body), "gzip"
    return client.post("/api/ingest/screen", content=body, headers=headers)


def events():
    s1, n1 = str(uuid.uuid4()), str(uuid.uuid4())
    return [
        {"seq": 1, "uuid": s1, "type": "screen_session", "app": "com.whatsapp", "start_utc": iso(T0),
         "end_utc": iso(T0 + timedelta(minutes=3)), "tz_offset_min": -300, "title": "Chat with someone"},
        {"seq": 2, "uuid": n1, "type": "notification", "package": "com.whatsapp", "channel_id": "individual",
         "category": "msg", "posted_at": iso(T0), "removed_at": iso(T0 + timedelta(seconds=40)),
         "removal_reason": "click", "woke_screen": True, "seconds_to_pickup": 12,
         "text": "secret message", "extras": {"android.title": "Someone"}},
        {"seq": 3, "uuid": str(uuid.uuid4()), "type": "unlock", "at_utc": iso(T0)},
        {"seq": 4, "uuid": str(uuid.uuid4()), "type": "heartbeat", "at_utc": iso(T0), "app_version": "0.1.0",
         "queue_events": 4, "battery_pct": 81},
        {"seq": 5, "uuid": str(uuid.uuid4()), "type": "screen_session", "app": "com.android.chrome",
         "domain": "https://www.youtube.com/watch?v=xyz", "start_utc": iso(T0 + timedelta(minutes=5)),
         "end_utc": iso(T0 + timedelta(minutes=9))},
    ], s1


def test_ingest_stores_whitelisted_fields_only(client, device, db_url):
    from healthtracker.db import connect, fetch_all, fetch_one

    batch, s1 = events()
    r = post(client, device["token"], {"app_version": "0.1.0", "events": batch}, gz=True)
    assert r.status_code == 200, r.text
    assert r.json()["acked_seq"] == 5 and r.json()["n_rejected"] == 0
    with connect() as conn:
        s = fetch_all(conn, "SELECT app, domain, category FROM core.screen_session WHERE device_id = %s ORDER BY start_utc",
                      (device["id"],))
        assert [(x["app"], x["domain"], x["category"]) for x in s] == [
            ("com.whatsapp", None, "messaging_people"), ("com.android.chrome", "youtube.com", "video")]
        raw = fetch_one(conn, """SELECT payload FROM raw.ingest WHERE source = 'device'
                                 AND payload->>'device_id' = %s ORDER BY id DESC LIMIT 1""", (str(device["id"]),))
        text = json.dumps(raw["payload"])
        assert "secret" not in text and "Someone" not in text and "Chat with" not in text and "watch?v" not in text
        dev = fetch_one(conn, "SELECT last_seq, app_version, last_seen FROM core.device WHERE id = %s", (device["id"],))
        assert dev["last_seq"] == 5 and dev["app_version"] == "0.1.0" and dev["last_seen"]


def test_resend_upserts_and_extends(client, device, db_url):
    from healthtracker.db import connect, fetch_all

    batch, s1 = events()
    post(client, device["token"], {"events": batch})
    longer = dict(batch[0], seq=6, end_utc=iso(T0 + timedelta(minutes=8)))   # the span grew on the device
    r = post(client, device["token"], {"events": [longer]})
    assert r.json()["acked_seq"] == 6
    with connect() as conn:
        rows = fetch_all(conn, "SELECT end_utc FROM core.screen_session WHERE device_id = %s AND uuid = %s",
                         (device["id"], s1))
    assert len(rows) == 1 and rows[0]["end_utc"] == T0 + timedelta(minutes=8)


def test_bad_events_are_reported_and_acknowledged(client, device):
    bad = [{"seq": 9, "uuid": "not-a-uuid", "type": "unlock", "at_utc": iso(T0)},
           {"seq": 10, "uuid": str(uuid.uuid4()), "type": "screen_session", "app": "x",
            "start_utc": iso(T0), "end_utc": iso(T0 - timedelta(minutes=1))},
           {"seq": 11, "uuid": str(uuid.uuid4()), "type": "keystrokes", "keys": "hunter2"}]
    out = post(client, device["token"], {"events": bad}).json()
    assert out["acked_seq"] == 11 and out["n_rejected"] == 3 and out["stored"] == 0


def test_auth(client, device):
    assert post(client, "htd_wrong", {"events": []}).status_code == 401
    assert client.post("/api/ingest/screen", json={"events": []}).status_code == 401
    assert post(client, device["token"], {"events": "nope"}).status_code == 400


def test_screen_tables_are_marked(conn):
    from healthtracker.db import fetch_all

    rows = fetch_all(conn, """SELECT n.nspname || '.' || c.relname AS name FROM pg_class c
                              JOIN pg_namespace n ON n.oid = c.relnamespace
                              WHERE obj_description(c.oid, 'pg_class') = 'screen'""")
    marked = {r["name"] for r in rows}
    assert marked <= set(SCREEN_TABLES)
    assert {"core.screen_session", "core.notification_event", "core.device"} <= marked
