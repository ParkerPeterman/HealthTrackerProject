"""I2: Garmin intraday stress, Body Battery, and steps -> core.intraday_* tables.

Sources, newest payload per day: the `stress` endpoint (get_stress_data: stressValuesArray and
bodyBatteryValuesArray), the `steps` endpoint (get_steps_data: 15-minute buckets), and, for
nights only, the sleepStress / sleepBodyBattery arrays inside `sleep` payloads (so history that
predates the stress endpoint still has its nights). Negative stress values are Garmin's "no data"
sentinels and stay missing.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import psycopg

from healthtracker.db import execute, upsert
from healthtracker.ingest.raw import latest_payloads
from healthtracker.transform.garmin import gmt_str_to_ts, ms_to_ts


def _num(v: Any) -> float | None:
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


def parse_stress(payload: dict | None) -> tuple[list[dict], list[dict]]:
    if not isinstance(payload, dict):
        return [], []
    stress, bb = [], []
    for item in payload.get("stressValuesArray") or []:
        if isinstance(item, list | tuple) and len(item) >= 2:
            ts, v = ms_to_ts(item[0]), _num(item[1])
            if ts and v is not None and 0 <= v <= 100:
                stress.append({"ts": ts, "stress": int(v), "source": "stress"})
    for item in payload.get("bodyBatteryValuesArray") or []:
        if not isinstance(item, list | tuple) or len(item) < 2:
            continue
        # [ts, "MEASURED", level, version] in current payloads, [ts, level] in older ones
        level = _num(item[2]) if len(item) >= 3 and _num(item[2]) is not None else _num(item[1])
        ts = ms_to_ts(item[0])
        if ts and level is not None and 0 <= level <= 100:
            bb.append({"ts": ts, "level": int(level)})
    return stress, bb


def parse_sleep_arrays(payload: dict | None) -> tuple[list[dict], list[dict]]:
    if not isinstance(payload, dict):
        return [], []
    stress, bb = [], []
    for item in payload.get("sleepStress") or []:
        ts, v = ms_to_ts((item or {}).get("startGMT")), _num((item or {}).get("value"))
        if ts and v is not None and 0 <= v <= 100:
            stress.append({"ts": ts, "stress": int(v), "source": "sleep"})
    for item in payload.get("sleepBodyBattery") or []:
        ts, v = ms_to_ts((item or {}).get("startGMT")), _num((item or {}).get("value"))
        if ts and v is not None and 0 <= v <= 100:
            bb.append({"ts": ts, "level": int(v)})
    return stress, bb


def parse_steps(payload: Any) -> list[dict]:
    out = []
    for item in payload if isinstance(payload, list) else []:
        if not isinstance(item, dict):
            continue
        start, end = gmt_str_to_ts(item.get("startGMT")), gmt_str_to_ts(item.get("endGMT"))
        steps = _num(item.get("steps"))
        if start and end and steps is not None and steps >= 0:
            out.append({"start_utc": start, "end_utc": end, "steps": int(steps),
                        "activity_level": item.get("primaryActivityLevel")})
    return out


def load_intraday(conn: psycopg.Connection, start: date | None, end: date | None) -> int:
    def dedup(rows: list[dict], key: str) -> list[dict]:
        return list({r[key]: r for r in rows}.values())

    stress, bb, steps = [], [], []
    for r in latest_payloads(conn, "garmin", "sleep", start, end):
        s, b = parse_sleep_arrays(r["payload"])
        stress += s
        bb += b
    for r in latest_payloads(conn, "garmin", "stress", start, end):  # the full-day series wins over the night's
        s, b = parse_stress(r["payload"])
        stress += s
        bb += b
    for r in latest_payloads(conn, "garmin", "steps", start, end):
        steps += parse_steps(r["payload"])
    n = upsert(conn, "core.intraday_stress", dedup(stress, "ts"), conflict=["ts"], update=["stress", "source"])
    n += upsert(conn, "core.intraday_body_battery", dedup(bb, "ts"), conflict=["ts"])
    n += upsert(conn, "core.intraday_steps", dedup(steps, "start_utc"), conflict=["start_utc"])
    mark_windows(conn, start, end)
    return n


def mark_windows(conn: psycopg.Connection, start: date | None, end: date | None) -> int:
    """Flag stress samples inside a sleep window or a recorded activity."""
    lo = (start - timedelta(days=1)) if start else date(1970, 1, 1)
    hi = (end + timedelta(days=2)) if end else date(9999, 1, 1)
    return execute(conn, """
        UPDATE core.intraday_stress s SET
            in_sleep = EXISTS (SELECT 1 FROM core.sleep sl WHERE s.ts >= sl.sleep_start AND s.ts < sl.sleep_end),
            in_activity = EXISTS (SELECT 1 FROM core.v_workout w WHERE w.superseded_by IS NULL
                                  AND s.ts >= w.start_ts AND s.ts < w.start_ts + make_interval(secs => w.duration_s))
        WHERE s.ts >= %s AND s.ts < %s""", (lo, hi))
