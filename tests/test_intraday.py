"""I2: Garmin intraday stress, Body Battery, and steps."""

from __future__ import annotations

from datetime import UTC, datetime

from healthtracker.transform.intraday import parse_sleep_arrays, parse_steps, parse_stress

T = int(datetime(2026, 6, 1, 15, tzinfo=UTC).timestamp() * 1000)


def test_stress_sentinels_stay_missing():
    stress, bb = parse_stress({"stressValuesArray": [[T, 30], [T + 180_000, -1], [T + 360_000, -2], [T + 540_000, None]],
                               "bodyBatteryValuesArray": [[T, "MEASURED", 62, 2.0], [T + 180_000, 61]]})
    assert [s["stress"] for s in stress] == [30]
    assert [b["level"] for b in bb] == [62, 61]  # both payload shapes


def test_sleep_arrays_and_steps():
    s, b = parse_sleep_arrays({"sleepStress": [{"startGMT": T, "value": 12}, {"startGMT": T, "value": -1}],
                               "sleepBodyBattery": [{"startGMT": T, "value": 80}]})
    assert len(s) == 1 and s[0]["source"] == "sleep" and b[0]["level"] == 80
    steps = parse_steps([{"startGMT": "2026-06-01 15:00:00.0", "endGMT": "2026-06-01 15:15:00.0", "steps": 420,
                          "primaryActivityLevel": "active"}, {"startGMT": None}])
    assert len(steps) == 1 and steps[0]["steps"] == 420


def test_demo_has_marked_intraday_series(tx, seeded):
    from healthtracker.db import fetch_one

    r = fetch_one(tx, """SELECT count(*) n, count(*) FILTER (WHERE in_sleep) sleep,
                                count(*) FILTER (WHERE in_activity) act FROM core.intraday_stress""")
    assert r["n"] > 80 * 300 and r["sleep"] > 0
    assert fetch_one(tx, "SELECT count(*) n FROM core.intraday_steps")["n"] > 80 * 90
    assert fetch_one(tx, "SELECT count(*) n FROM core.intraday_body_battery")["n"] > 0
    # Samples flagged as activity can only come from the sleep arrays: motion samples are never stored
    assert r["act"] == 0 or r["act"] < r["n"] * 0.05
