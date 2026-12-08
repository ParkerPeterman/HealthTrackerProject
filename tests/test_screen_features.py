"""I5: active time, the idle rule and its exceptions, missing days, and the demo's features."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from healthtracker.screen.features import (
    desktop_time,
    intersect,
    longest_block,
    norm,
    phone_time,
    subtract,
    total,
)

T0 = datetime(2026, 6, 1, 14, tzinfo=UTC)


def at(m: float) -> datetime:
    return T0 + timedelta(minutes=m)


def test_interval_arithmetic():
    assert norm([(5, 7), (0, 3), (2, 4)]) == [(0, 4), (5, 7)]
    assert intersect([(0, 10)], [(2, 3), (8, 12)]) == [(2, 3), (8, 10)]
    assert subtract([(0, 10)], [(2, 3), (8, 12)]) == [(0, 2), (3, 8)]
    assert total([(0, 2), (5, 6)]) == 3
    assert longest_block([(0, 600), (630, 1200), (2000, 2100)]) == 20.0  # a 30 s break doesn't end a block


def sess(app, a, b, cat="social", domain=None):
    return {"app": app, "domain": domain, "category": cat, "start_utc": at(a), "end_utc": at(b)}


def pres(state, reason, a, b, app=None):
    return {"state": state, "active_reason": reason, "app": app, "start_utc": at(a), "end_utc": at(b)}


def test_desktop_idle_and_its_exceptions():
    dev = {"id": 2, "kind": "desktop"}
    sessions = [sess("code", 0, 30, "work"), sess("firefox", 30, 90, "browser", "example.org"),
                sess("steam_app_1", 90, 150, "games")]
    presence = [pres("active", "input", 0, 20), pres("idle", None, 20, 40),          # walked away at minute 20
                pres("active", "input", 40, 45), pres("idle", None, 45, 90),
                pres("active", "media", 50, 90),                                     # a film kept it in use
                pres("active", "input", 90, 92), pres("idle", None, 92, 150),
                pres("active", "gamepad", 92, 150)]
    x = desktop_time(dev, sessions, presence)
    mins = {k: round(total(norm(v)) / 60) for k, v in x.by_cat.items()}
    assert mins == {"work": 20, "browser": 5, "video": 40, "games": 60}
    assert round(total(x.unattended) / 60) == 25          # 20-40 and 45-50: on, nobody there
    assert round(total(x.reason["media"]) / 60) == 40 and round(total(x.reason["gamepad"]) / 60) == 58


def test_phone_trims_untouched_screen_time_unless_media_plays():
    dev = {"id": 1, "kind": "phone"}
    sessions = [sess("com.reddit.frontpage", 0, 20), sess("com.google.android.youtube", 30, 60, "video")]
    marks = [{"kind": "screen_on", "at_utc": at(0)}, {"kind": "unlock", "at_utc": at(0.1)},
             {"kind": "interaction", "at_utc": at(3)}, {"kind": "interaction", "at_utc": at(4)},
             {"kind": "screen_on", "at_utc": at(30)}]
    presence = [pres("active", None, 0, 20), pres("active", None, 30, 60),
                pres("active", "media", 31, 60, app="com.google.android.youtube")]
    x = phone_time(dev, sessions, presence, marks, idle_s=300)
    # 0-4 touched; 4-20 untouched for 16 min: idle from the last touch. 30-60: video playing in front
    assert round(total(x.active) / 60) == 4 + 30
    assert round(total(x.unattended) / 60) == 16
    assert set(x.by_app) == {"com.reddit.frontpage", "com.google.android.youtube"}


def test_messaging_apps_are_never_named():
    dev = {"id": 1, "kind": "phone"}
    x = phone_time(dev, [sess("com.whatsapp", 0, 3, "messaging_people")], [pres("active", None, 0, 3)],
                   [{"kind": "screen_on", "at_utc": at(0)}], idle_s=300)
    assert list(x.by_app) == ["messaging_people"]


def test_demo_features(tx, seeded):
    from healthtracker.db import fetch_all, fetch_one

    rows = fetch_all(tx, "SELECT * FROM analytics.screen_daily WHERE device_id = 0 AND complete ORDER BY date")
    assert len(rows) > 80
    r = rows[-1]
    assert r["active_min"] > 60 and r["pickups"] > 10 and r["notifications"] > 10
    assert "com.whatsapp" not in r["by_app"] and "messaging_people" in r["by_category"]
    desk = fetch_one(tx, """SELECT min(date) AS d FROM analytics.screen_daily s JOIN core.device v ON v.id = s.device_id
                            WHERE v.kind = 'desktop' AND s.complete""")
    joined = fetch_one(tx, "SELECT joined_on FROM core.device WHERE kind = 'desktop'")["joined_on"]
    before = fetch_all(tx, """SELECT active_min FROM analytics.screen_daily s JOIN core.device v ON v.id = s.device_id
                              WHERE v.kind = 'desktop' AND s.date < %s""", (joined,))
    assert desk["d"] >= joined and all(b["active_min"] is None for b in before)  # missing, never zero
    late = fetch_one(tx, """SELECT count(*) FILTER (WHERE after_bedtime_min >= 20) AS n, count(*) AS total
                            FROM analytics.screen_daily WHERE device_id = 0 AND complete""")
    assert 0.15 < late["n"] / late["total"] < 0.5
    q = fetch_one(tx, "SELECT count(*) AS n, max(active_min) AS mx FROM analytics.screen_15min WHERE device_id = 0")
    assert q["n"] > 1000 and q["mx"] <= 15
    timed = fetch_one(tx, """SELECT count(*) FILTER (WHERE seconds_to_pickup IS NOT NULL) AS picked,
                                    count(*) FILTER (WHERE woke_screen) AS woke FROM core.notification_event""")
    assert timed["picked"] > 0 and timed["woke"] > 0
