"""I9: the Screens endpoints answer on the demo, and never name a messaging app or carry text."""

from __future__ import annotations

import json

import pytest


@pytest.fixture()
def client(seeded, db_url):
    from fastapi.testclient import TestClient

    from healthtracker.api.main import app
    from healthtracker.db import use_database

    use_database(db_url)
    return TestClient(app)


def test_screens_pages(client, seeded):
    day = (seeded["end"]).isoformat()
    d = client.get(f"/api/screens/day?day={day}").json()
    assert {"phone", "desktop"} <= {lane["kind"] for lane in d["lanes"]} and d["stress"]
    phone = next(lane for lane in d["lanes"] if lane["name"] == "demo-phone")
    assert phone["blocks"] and phone["notifications"]
    w = client.get(f"/api/screens/week?end={day}").json()
    assert len(w["days"]) == 7 and all(len(h) == 24 for h in w["days"].values())
    a = client.get(f"/api/screens/apps?end={day}").json()
    assert a["apps"] and a["categories"]
    n = client.get(f"/api/screens/notifications?end={day}").json()
    assert any(c["package"] == "messaging_people" and c["channel_id"] is None for c in n["channels"])
    for path in ("/api/screens/sleep", "/api/screens/focus", "/api/screens/coverage", "/api/screens/advice",
                 "/api/screens/experiments"):
        assert client.get(path).status_code == 200, path
    text = json.dumps([d, a, n]).lower()
    assert "com.whatsapp" not in text and "whatsapp" not in text  # messaging only as its category
