"""Demo: Garmin-shaped intraday stress, Body Battery, and steps payloads (I2).

A post-pass over a generated history, on its own random stream (seed + 505) so nothing planted
earlier moves. It reads the sleep windows and sessions already written (raw sleep and activity
payloads, manual workouts) and writes `stress` and `steps` payloads the way get_stress_data and
get_steps_data return them. `bumps` adds short stress rises after given moments; the device demo
(sample/devices.py) uses it to plant the notification effect (I10).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import psycopg

from healthtracker.db import fetch_all
from healthtracker.ingest.raw import store_raw
from healthtracker.sample.generator import TZ, gmt_str, local, ms

STEP_MIN = 3


def windows(conn: psycopg.Connection, start: date, end: date) -> tuple[list, list]:
    sleeps = []
    for r in fetch_all(conn, """SELECT DISTINCT ON (for_date) payload FROM raw.ingest
                                WHERE source = 'garmin' AND endpoint = 'sleep' AND for_date BETWEEN %s AND %s
                                ORDER BY for_date, fetched_at DESC""", (start, end + timedelta(days=1))):
        dto = r["payload"].get("dailySleepDTO") or {}
        if dto.get("sleepStartTimestampGMT") and dto.get("sleepEndTimestampGMT"):
            sleeps.append((datetime.fromtimestamp(dto["sleepStartTimestampGMT"] / 1000, UTC),
                           datetime.fromtimestamp(dto["sleepEndTimestampGMT"] / 1000, UTC)))
    acts = []
    for r in fetch_all(conn, """SELECT payload FROM raw.ingest WHERE source = 'garmin' AND endpoint = 'activity'
                                AND for_date BETWEEN %s AND %s""", (start, end)):
        p = r["payload"]
        if p.get("startTimeGMT") and p.get("duration"):
            s = datetime.strptime(p["startTimeGMT"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
            acts.append((s, s + timedelta(seconds=float(p["duration"]))))
    for r in fetch_all(conn, """SELECT start_ts, duration_s FROM core.workout WHERE source = 'manual'
                                AND start_ts >= %s AND start_ts < %s""",
                       (local(start, 0), local(end + timedelta(days=1), 0))):
        if r["duration_s"]:
            acts.append((r["start_ts"], r["start_ts"] + timedelta(seconds=float(r["duration_s"]))))
    return sleeps, acts


def _inside(t: datetime, spans: list) -> bool:
    return any(a <= t < b for a, b in spans)


def stress_day(d: date, sleeps: list, acts: list, rng: np.random.Generator,
               bumps: list[tuple[datetime, float, int]] | None = None, level: float = 0.0) -> dict:
    """One day's stress payload. `bumps`: (moment, size, minutes) rises added on top."""
    base = local(d, 0)
    n = 24 * 60 // STEP_MIN
    noise = 0.0
    charge = base + timedelta(hours=float(rng.uniform(8, 21)))
    after_act: datetime | None = None
    stress_vals, bb_vals = [], []
    bb = float(rng.uniform(70, 95))
    for k in range(n):
        t = base + timedelta(minutes=STEP_MIN * k)
        noise = 0.8 * noise + rng.normal(0, 5)
        if charge <= t < charge + timedelta(minutes=40):
            v = -1  # off the wrist, charging
        elif _inside(t, acts):
            v = -2  # too much motion
            after_act = t
        elif _inside(t, sleeps):
            v = int(np.clip(14 + 0.4 * noise, 0, 40))
        else:
            hour = (t - base).total_seconds() / 3600
            v = 26 + level + 6 * np.sin((hour - 9) / 24 * 2 * np.pi) + noise
            if after_act is not None and t - after_act < timedelta(minutes=45):
                v += 18 * (1 - (t - after_act).total_seconds() / 2700)
            for at, size, mins in bumps or ():
                if at <= t < at + timedelta(minutes=mins):
                    v += size
            v = int(np.clip(round(v), 0, 100))
        stress_vals.append([ms(t), v])
        if _inside(t, sleeps):
            bb = min(100.0, bb + 0.55)
        elif v >= 0:
            bb = max(5.0, bb - 0.05 - max(v - 25, 0) * 0.012)
        else:
            bb = max(5.0, bb - (0.4 if v == -2 else 0.05))
        if k % 5 == 0:
            bb_vals.append([ms(t), "MEASURED", int(round(bb)), 2.0])
    return {"calendarDate": d.isoformat(), "stressValuesArray": stress_vals, "bodyBatteryValuesArray": bb_vals,
            "maxStressLevel": max(v for _, v in stress_vals),
            "avgStressLevel": int(np.mean([v for _, v in stress_vals if v >= 0] or [0]))}


def steps_day(d: date, sleeps: list, acts: list, rng: np.random.Generator) -> list[dict]:
    base = local(d, 0)
    out = []
    for k in range(96):
        s = base + timedelta(minutes=15 * k)
        e = s + timedelta(minutes=15)
        if _inside(s, sleeps):
            steps, lvl = 0, "sleeping"
        elif _inside(s, acts):
            steps, lvl = int(rng.normal(1900, 250)), "highlyActive"
        else:
            hour = k / 4
            mean = 160 if 8 <= hour < 21 else 30
            steps = int(max(0, rng.poisson(mean) if rng.random() > 0.35 else rng.poisson(8)))
            lvl = "active" if steps > 300 else "sedentary"
        out.append({"startGMT": gmt_str(s), "endGMT": gmt_str(e), "steps": max(0, steps),
                    "primaryActivityLevel": lvl, "activityLevelConstant": True})
    return out


def generate_intraday(conn: psycopg.Connection, start: date, end: date, seed: int,
                      bumps: dict[date, list] | None = None) -> int:
    rng = np.random.default_rng(seed + 505)
    sleeps, acts = windows(conn, start, end)
    n, d = 0, start
    while d <= end:
        level = float(rng.normal(0, 3))
        n += store_raw(conn, "garmin", "stress", d, stress_day(d, sleeps, acts, rng, (bumps or {}).get(d), level))
        n += store_raw(conn, "garmin", "steps", d, steps_day(d, sleeps, acts, rng))
        d += timedelta(days=1)
    return n


__all__ = ["TZ", "generate_intraday", "stress_day", "steps_day"]
