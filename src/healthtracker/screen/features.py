"""I5: screen-time features from the raw device events.

Active time only:
* desktop/laptop: window time inside presence spans that are active (input), or kept active by
  media playing in the focused app (counted as video) or gamepad play in a game (counted as
  games). Window time inside idle spans is "unattended".
* phone: screen-on spans, with every stretch of no app change, unlock, or touch longer than
  idle_minutes trimmed from its last event, unless the foreground app was playing media.

A device-day with too little coverage (off, or after its last upload) is missing: every count is
NULL rather than zero. device_id 0 holds all devices together. Night features belong to the night
that ended on the row's date, so they line up with that date's sleep.

Messaging apps are aggregated to their category: `by_app` never names one.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import psycopg
from psycopg.types.json import Jsonb

from healthtracker.db import execute, fetch_all, fetch_one, upsert

log = logging.getLogger(__name__)

Interval = tuple[float, float]  # epoch seconds
WORK = {"work", "email"}
DEFAULTS = {"idle_minutes": 5.0, "intended_bedtime_h": 23.0, "min_coverage": 0.5, "wake_seconds": 10.0}


# ------------------------------------------------------------------ interval arithmetic
def norm(iv) -> list[Interval]:
    out: list[list[float]] = []
    for a, b in sorted((float(a), float(b)) for a, b in iv if b > a):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def intersect(x: list[Interval], y: list[Interval]) -> list[Interval]:
    out, i, j = [], 0, 0
    while i < len(x) and j < len(y):
        a, b = max(x[i][0], y[j][0]), min(x[i][1], y[j][1])
        if b > a:
            out.append((a, b))
        if x[i][1] < y[j][1]:
            i += 1
        else:
            j += 1
    return out


def subtract(x: list[Interval], y: list[Interval]) -> list[Interval]:
    out = []
    for a, b in x:
        cur = a
        for c, d in y:
            if d <= cur or c >= b:
                continue
            if c > cur:
                out.append((cur, c))
            cur = max(cur, d)
            if cur >= b:
                break
        if cur < b:
            out.append((cur, b))
    return out


def total(x: list[Interval]) -> float:
    return sum(b - a for a, b in x)


def bins(x: list[Interval], t0: float, n: int, width: float) -> np.ndarray:
    """Seconds of `x` falling in each of n bins of `width` seconds from t0."""
    out = np.zeros(n)
    for a, b in x:
        a, b = max(a, t0), min(b, t0 + n * width)
        while a < b:
            k = int((a - t0) // width)
            edge = min(b, t0 + (k + 1) * width)
            out[k] += edge - a
            a = edge
    return out


# ------------------------------------------------------------------ one device over a window
@dataclass
class DeviceTime:
    device_id: int
    kind: str
    joined: date | None = None
    active: list[Interval] = field(default_factory=list)
    unattended: list[Interval] = field(default_factory=list)
    by_cat: dict[str, list[Interval]] = field(default_factory=lambda: defaultdict(list))
    by_app: dict[str, list[Interval]] = field(default_factory=lambda: defaultdict(list))
    reason: dict[str, list[Interval]] = field(default_factory=lambda: defaultdict(list))
    switches: list[float] = field(default_factory=list)      # app session starts
    screen_on: list[float] = field(default_factory=list)     # phone pickups
    unlocks: list[float] = field(default_factory=list)
    covered: list[Interval] = field(default_factory=list)
    blocks: list[tuple[float, float, str, str]] = field(default_factory=list)  # active: start, end, app label, category


def _ts(v: datetime) -> float:
    return v.timestamp()


def desktop_time(dev: dict, sessions: list[dict], presence: list[dict]) -> DeviceTime:
    out = DeviceTime(dev["id"], dev["kind"])
    by_reason = defaultdict(list)
    idle = []
    for p in presence:
        iv = (_ts(p["start_utc"]), _ts(p["end_utc"]))
        if p["state"] == "idle":
            idle.append(iv)
        else:
            by_reason[p["active_reason"] or "input"].append(iv)
    inp = norm(by_reason["input"])
    media = subtract(norm(by_reason["media"]), inp)
    pad = subtract(subtract(norm(by_reason["gamepad"]), inp), media)
    active = norm(inp + media + pad)
    unattended = subtract(norm(idle), active)
    out.active, out.unattended = active, unattended
    out.reason = {"input": inp, "media": media, "gamepad": pad}
    for s in sessions:
        iv = [(_ts(s["start_utc"]), _ts(s["end_utc"]))]
        out.switches.append(iv[0][0])
        for part, cat in ((intersect(iv, inp), s["category"]), (intersect(iv, media), "video"),
                          (intersect(iv, pad), "games")):
            if part:
                out.by_cat[cat] += part
                out.by_app[app_label(s, cat)] += part
                out.blocks += [(a, b, app_label(s, cat), cat) for a, b in part]
    return out


def phone_time(dev: dict, sessions: list[dict], presence: list[dict], marks: list[dict], idle_s: float) -> DeviceTime:
    out = DeviceTime(dev["id"], dev["kind"])
    screen = norm((_ts(p["start_utc"]), _ts(p["end_utc"])) for p in presence
                  if p["state"] == "active" and p["active_reason"] is None)
    media = [(p["app"], (_ts(p["start_utc"]), _ts(p["end_utc"]))) for p in presence if p["active_reason"] == "media"]
    # app changes, unlocks, touches, and starting playback (a tap) all show someone is there
    points = sorted([_ts(s["start_utc"]) for s in sessions] + [_ts(m["at_utc"]) for m in marks]
                    + [iv[0] for _, iv in media])
    idle = []
    for a, b in screen:
        inside = [a] + [t for t in points if a < t < b] + [b]
        for p0, p1 in zip(inside, inside[1:], strict=False):
            if p1 - p0 > idle_s:
                idle.append((p0, p1))  # trimmed from the last event, like the desktop's last input
    # media playing in the app that is in front keeps the screen in use
    fg = defaultdict(list)
    for s in sessions:
        fg[s["app"]].append((_ts(s["start_utc"]), _ts(s["end_utc"])))
    kept = norm(iv for app, m in media for iv in intersect([m], norm(fg.get(app, []))))
    idle = subtract(norm(idle), kept)
    out.active = subtract(screen, idle)
    out.unattended = intersect(screen, idle)
    out.reason = {"input": subtract(out.active, kept), "media": intersect(out.active, kept)}
    for s in sessions:
        iv = [(_ts(s["start_utc"]), _ts(s["end_utc"]))]
        out.switches.append(iv[0][0])
        part = intersect(iv, out.active)
        if part:
            out.by_cat[s["category"]] += part
            out.by_app[app_label(s, s["category"])] += part
            out.blocks += [(a, b, app_label(s, s["category"]), s["category"]) for a, b in part]
    out.screen_on = sorted(_ts(m["at_utc"]) for m in marks if m["kind"] == "screen_on")
    out.unlocks = sorted(_ts(m["at_utc"]) for m in marks if m["kind"] == "unlock")
    return out


def app_label(s: dict, cat: str) -> str:
    if cat == "messaging_people" or s["category"] == "messaging_people":
        return "messaging_people"  # never below the category
    return s.get("domain") or s["app"]


# ------------------------------------------------------------------ loading
def params(conn: psycopg.Connection) -> dict[str, float]:
    rows = fetch_all(conn, "SELECT name, value FROM analytics.rule_parameter WHERE rule_id = 'ANALYSIS_SCREENTIME'")
    return {**DEFAULTS, **{r["name"]: float(r["value"]) for r in rows}}


def load(conn: psycopg.Connection, lo: datetime, hi: datetime, p: dict) -> tuple[list[DeviceTime], dict]:
    devices = fetch_all(conn, "SELECT id, kind, joined_on, last_seen FROM core.device WHERE active ORDER BY id")
    out, raw = [], {}
    for dev in devices:
        args = (dev["id"], hi, lo)
        sessions = fetch_all(conn, """SELECT app, domain, category, start_utc, end_utc FROM core.screen_session
                                      WHERE device_id = %s AND start_utc < %s AND end_utc > %s ORDER BY start_utc""", args)
        presence = fetch_all(conn, """SELECT state, active_reason, app, start_utc, end_utc FROM core.presence_span
                                      WHERE device_id = %s AND start_utc < %s AND end_utc > %s""", args)
        marks = fetch_all(conn, """SELECT kind, at_utc FROM core.unlock_event
                                   WHERE device_id = %s AND at_utc < %s AND at_utc >= %s""", args)
        gaps = fetch_all(conn, """SELECT start_utc, end_utc FROM core.device_gap
                                  WHERE device_id = %s AND start_utc < %s AND end_utc > %s""", args)
        last = fetch_one(conn, """SELECT greatest((SELECT max(end_utc) FROM core.screen_session WHERE device_id = %s),
                                                  (SELECT max(end_utc) FROM core.presence_span WHERE device_id = %s),
                                                  (SELECT max(at_utc) FROM core.device_heartbeat WHERE device_id = %s)) AS t""",
                         (dev["id"],) * 3)
        if dev["kind"] == "phone":
            dt = phone_time(dev, sessions, presence, marks, p["idle_minutes"] * 60)
        else:
            dt = desktop_time(dev, sessions, presence)
        dt.joined = dev["joined_on"]
        start = datetime.combine(dev["joined_on"], datetime.min.time(), UTC).timestamp()
        end = _ts(last["t"]) if last and last["t"] else start
        dt.covered = subtract([(max(start, lo.timestamp()), min(end, hi.timestamp()))] if end > start else [],
                              norm((_ts(g["start_utc"]), _ts(g["end_utc"])) for g in gaps))
        out.append(dt)
        raw[dev["id"]] = {"marks": marks, "kind": dev["kind"]}
    return out, raw


def fill_notification_timing(conn: psycopg.Connection, lo: datetime, hi: datetime, wake_s: float) -> int:
    """woke_screen and seconds_to_pickup, from the phone's own screen-on and unlock events."""
    return execute(conn, """
        UPDATE core.notification_event n SET
          woke_screen = CASE WHEN n.screen_on_at_post THEN FALSE ELSE EXISTS (
              SELECT 1 FROM core.unlock_event u WHERE u.device_id = n.device_id AND u.kind = 'screen_on'
                AND u.at_utc >= n.posted_at AND u.at_utc < n.posted_at + make_interval(secs => %s)) END,
          seconds_to_pickup = (SELECT extract(epoch FROM min(u.at_utc) - n.posted_at)::int FROM core.unlock_event u
                               WHERE u.device_id = n.device_id AND u.kind IN ('screen_on', 'unlock')
                                 AND u.at_utc >= n.posted_at AND u.at_utc < n.posted_at + interval '6 hours')
        WHERE n.posted_at >= %s AND n.posted_at < %s""", (wake_s, lo, hi))


# ------------------------------------------------------------------ features for one day
def _min(x: list[Interval]) -> float:
    return round(total(x) / 60, 1)


def _clip(x: list[Interval], a: float, b: float) -> list[Interval]:
    return intersect(x, [(a, b)])


def blocks_of(x: list[Interval], max_break_s: float = 60) -> list[Interval]:
    out: list[list[float]] = []
    for a, b in norm(x):
        if out and a - out[-1][1] <= max_break_s:
            out[-1][1] = b
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def longest_block(x: list[Interval], max_break_s: float = 60) -> float:
    best, cur_a, cur_b = 0.0, None, None
    for a, b in norm(x):
        if cur_b is not None and a - cur_b <= max_break_s:
            cur_b = b
        else:
            cur_a, cur_b = a, b
        best = max(best, cur_b - cur_a)
    return round(best / 60, 1)


def day_rows(conn: psycopg.Connection, d: date, tz: ZoneInfo, devs: list[DeviceTime], raw: dict, p: dict) -> tuple[list, list]:
    t0 = datetime.combine(d, datetime.min.time(), tz).timestamp()
    t1 = datetime.combine(d + timedelta(days=1), datetime.min.time(), tz).timestamp()
    day = [(t0, t1)]
    daily, q15 = [], []
    sleep = fetch_one(conn, "SELECT sleep_start, sleep_end FROM core.sleep WHERE date = %s", (d,))
    steps = fetch_all(conn, """SELECT start_utc, steps FROM core.intraday_steps WHERE start_utc >= %s AND start_utc < %s""",
                      (datetime.fromtimestamp(t0, UTC), datetime.fromtimestamp(t1, UTC)))
    notifs = fetch_all(conn, """SELECT device_id, posted_at, removal_reason, woke_screen FROM core.notification_event
                                WHERE posted_at >= %s AND posted_at < %s""",
                       (datetime.fromtimestamp(t0, UTC), datetime.fromtimestamp(t1, UTC)))
    devs = [x for x in devs if x.joined is None or x.joined <= d]  # a device counts from the day it joined
    phones = [x for x in devs if x.kind == "phone"]
    computers = [x for x in devs if x.kind != "phone"]
    comp_active = norm(iv for x in computers for iv in _clip(x.active, t0, t1))
    phone_active = norm(iv for x in phones for iv in _clip(x.active, t0, t1))
    both = intersect(comp_active, phone_active)
    n = int((t1 - t0) // 900)
    complete_all = True
    for x in devs:
        covered = _clip(x.covered, t0, t1)
        complete = total(covered) >= p["min_coverage"] * (t1 - t0)
        if x.kind == "phone" and not complete:
            complete_all = False
        dn = [r for r in notifs if r["device_id"] == x.device_id]
        row = base_row(d, x.device_id, covered, complete)
        if complete:
            row.update(metrics(x, day, dn))
            if x.kind == "phone":
                row.update(night(x, sleep, p, d, tz))
                row["phone_while_desktop_min"] = _min(both)
        daily.append(row)
        q15 += quarter_rows(x, t0, n, dn)
    if devs:
        row = base_row(d, 0, [(t0, t1)] if complete_all else [], complete_all)
        if complete_all:
            union_active = norm(iv for x in devs for iv in _clip(x.active, t0, t1))
            row.update(all_devices(devs, day, notifs, union_active, comp_active, both, steps, t0))
            for x in phones[:1]:
                row.update(night(x, sleep, p, d, tz))
        daily.append(row)
        q15 += quarter_all(devs, t0, n, notifs, both)
    return daily, q15


def base_row(d: date, device_id: int, covered: list[Interval], complete: bool) -> dict:
    keys = ("active_min", "unattended_min", "by_category", "by_app", "active_reason_min", "pickups", "unlocks",
            "notifications", "notification_taps", "notification_tap_rate", "notification_wakes",
            "app_switches_per_hour", "phone_while_desktop_min", "longest_work_block_min", "gaming_after_22_min",
            "sitting_blocks", "pre_sleep_60_min", "after_bedtime_min", "night_pickups", "first_pickup_after_wake_min",
            "charger_night_share", "work_blocks", "first_hour_phone_min")
    return {"date": d, "device_id": device_id, "covered_min": int(round(total(covered) / 60)), "complete": complete,
            **dict.fromkeys(keys)}


def _cats(x: DeviceTime, day) -> dict[str, float]:
    return {k: _min(intersect(norm(v), day)) for k, v in x.by_cat.items() if total(intersect(norm(v), day)) >= 30}


def metrics(x: DeviceTime, day, notifs: list[dict]) -> dict:
    act = intersect(x.active, day)
    hours = total(act) / 3600
    apps = {k: _min(intersect(norm(v), day)) for k, v in x.by_app.items()}
    top = dict(sorted(((k, v) for k, v in apps.items() if v >= 1), key=lambda kv: -kv[1])[:25])
    out = {"active_min": _min(act), "unattended_min": _min(intersect(x.unattended, day)),
           "by_category": Jsonb(_cats(x, day)), "by_app": Jsonb(top),
           "active_reason_min": Jsonb({k: _min(intersect(v, day)) for k, v in x.reason.items() if v}),
           "app_switches_per_hour": round(sum(1 for t in x.switches if day[0][0] <= t < day[0][1]) / hours, 1)
           if hours >= 0.25 else None}
    if x.kind == "phone":
        taps = sum(1 for r in notifs if r["removal_reason"] == "click")
        out.update({"pickups": sum(1 for t in x.screen_on if day[0][0] <= t < day[0][1]),
                    "unlocks": sum(1 for t in x.unlocks if day[0][0] <= t < day[0][1]),
                    "notifications": len(notifs), "notification_taps": taps,
                    "notification_tap_rate": round(taps / len(notifs), 3) if notifs else None,
                    "notification_wakes": sum(1 for r in notifs if r["woke_screen"])})
    return out


def night(x: DeviceTime, sleep: dict | None, p: dict, d: date, tz: ZoneInfo) -> dict:
    """The night that ended on `d`: use before sleep, after the intended bedtime, pickups in the night."""
    if not sleep or not sleep["sleep_start"] or not sleep["sleep_end"]:
        return {}
    s0, s1 = _ts(sleep["sleep_start"]), _ts(sleep["sleep_end"])
    bed = datetime.combine(d - timedelta(days=1), datetime.min.time(), tz).timestamp() + p["intended_bedtime_h"] * 3600
    first = next((t for t in sorted(x.screen_on + x.unlocks) if t >= s1), None)
    return {"pre_sleep_60_min": _min(_clip(x.active, s0 - 3600, s0)),
            "after_bedtime_min": _min(_clip(x.active, bed, s0)) if s0 > bed else 0.0,
            "night_pickups": sum(1 for t in x.screen_on if s0 <= t < s1),
            "first_pickup_after_wake_min": round((first - s1) / 60, 1) if first and first - s1 < 6 * 3600 else None,
            "first_hour_phone_min": _min(_clip(x.active, s1, s1 + 3600))}


def all_devices(devs, day, notifs, union_active, comp_active, both, steps, t0) -> dict:
    cats: dict[str, float] = defaultdict(float)
    apps: dict[str, float] = defaultdict(float)
    for x in devs:
        for k, v in _cats(x, day).items():
            cats[k] += v
        for k, v in x.by_app.items():
            apps[k] += _min(intersect(norm(v), day))
    work = norm(iv for x in devs if x.kind != "phone" for c in WORK for iv in intersect(norm(x.by_cat.get(c, [])), day))
    games = norm(iv for x in devs for iv in intersect(norm(x.by_cat.get("games", [])), day))
    hours = total(union_active) / 3600
    switches = sum(1 for x in devs for t in x.switches if day[0][0] <= t < day[0][1])
    taps = sum(1 for r in notifs if r["removal_reason"] == "click")
    # sitting: whole hours of computer use whose four 15-minute step buckets are all under 50
    step_q = {int((_ts(s["start_utc"]) - t0) // 900): s["steps"] for s in steps}
    comp_q = bins(comp_active, t0, 96, 900)
    run, blocks = 0, 0
    for k in range(96):
        if comp_q[k] >= 600 and k in step_q and step_q[k] < 50:
            run += 1
            if run == 4:
                blocks, run = blocks + 1, 0
        else:
            run = 0
    evening = (day[0][0] + 22 * 3600, day[0][1])
    return {"active_min": _min(union_active),
            "unattended_min": _min(subtract(norm(iv for x in devs for iv in intersect(x.unattended, day)), union_active)),
            "by_category": Jsonb({k: round(v, 1) for k, v in cats.items()}),
            "by_app": Jsonb(dict(sorted(((k, round(v, 1)) for k, v in apps.items() if v >= 1), key=lambda kv: -kv[1])[:25])),
            "active_reason_min": Jsonb({}),
            "pickups": sum(1 for x in devs if x.kind == "phone" for t in x.screen_on if day[0][0] <= t < day[0][1]),
            "unlocks": sum(1 for x in devs if x.kind == "phone" for t in x.unlocks if day[0][0] <= t < day[0][1]),
            "notifications": len(notifs), "notification_taps": taps,
            "notification_tap_rate": round(taps / len(notifs), 3) if notifs else None,
            "notification_wakes": sum(1 for r in notifs if r["woke_screen"]),
            "app_switches_per_hour": round(switches / hours, 1) if hours >= 0.25 else None,
            "phone_while_desktop_min": _min(both), "longest_work_block_min": longest_block(work),
            "work_blocks": Jsonb([[round((a - t0) / 60), round((b - a) / 60)] for a, b in blocks_of(work) if b - a >= 1500]),
            "gaming_after_22_min": _min(_clip(games, *evening)), "sitting_blocks": blocks}


def quarter_rows(x: DeviceTime, t0: float, n: int, notifs: list[dict]) -> list[dict]:
    act, una = bins(x.active, t0, n, 900), bins(x.unattended, t0, n, 900)
    cats = {k: bins(norm(v), t0, n, 900) for k, v in x.by_cat.items()}
    note = np.zeros(n)
    for r in notifs:
        k = int((_ts(r["posted_at"]) - t0) // 900)
        if 0 <= k < n:
            note[k] += 1
    rows = []
    for k in range(n):
        if act[k] < 1 and una[k] < 1 and not note[k]:
            continue
        bc = {c: round(v[k] / 60, 1) for c, v in cats.items() if v[k] >= 30}
        rows.append({"start_utc": datetime.fromtimestamp(t0 + 900 * k, UTC), "device_id": x.device_id,
                     "active_min": round(act[k] / 60, 1), "unattended_min": round(una[k] / 60, 1),
                     "top_category": max(bc, key=bc.get) if bc else None, "by_category": Jsonb(bc),
                     "notifications": int(note[k]),
                     "pickups": int(sum(1 for t in x.screen_on if t0 + 900 * k <= t < t0 + 900 * (k + 1))),
                     "phone_while_desktop_min": None})
    return rows


def quarter_all(devs, t0: float, n: int, notifs: list[dict], both) -> list[dict]:
    union = norm(iv for x in devs for iv in x.active)
    act, una = bins(union, t0, n, 900), bins(subtract(norm(iv for x in devs for iv in x.unattended), union), t0, n, 900)
    pw = bins(both, t0, n, 900)
    cats: dict[str, np.ndarray] = defaultdict(lambda: np.zeros(n))
    for x in devs:
        for c, v in x.by_cat.items():
            cats[c] += bins(norm(v), t0, n, 900)
    rows = []
    for k in range(n):
        note = sum(1 for r in notifs if 0 <= (_ts(r["posted_at"]) - t0) // 900 == k)
        if act[k] < 1 and una[k] < 1 and not note:
            continue
        bc = {c: round(v[k] / 60, 1) for c, v in cats.items() if v[k] >= 30}
        rows.append({"start_utc": datetime.fromtimestamp(t0 + 900 * k, UTC), "device_id": 0,
                     "active_min": round(min(act[k], 900) / 60, 1), "unattended_min": round(min(una[k], 900) / 60, 1),
                     "top_category": max(bc, key=bc.get) if bc else None, "by_category": Jsonb(bc),
                     "notifications": note,
                     "pickups": int(sum(1 for x in devs for t in x.screen_on if t0 + 900 * k <= t < t0 + 900 * (k + 1))),
                     "phone_while_desktop_min": round(pw[k] / 60, 1)})
    return rows


# ------------------------------------------------------------------ the step
def build_screen_features(conn: psycopg.Connection, start: date, end: date) -> int:
    """Recompute screen_daily and screen_15min for [start, end] (the nightly job passes the last 3 days)."""
    if not fetch_one(conn, "SELECT 1 FROM core.device LIMIT 1"):
        return 0
    from healthtracker.profile import load_profile

    tz = load_profile(conn).tz
    p = params(conn)
    lo = datetime.combine(start - timedelta(days=1), datetime.min.time(), tz)   # the evening before, for nights
    hi = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz)
    fill_notification_timing(conn, lo, hi, p["wake_seconds"])
    devs, raw = load(conn, lo, hi, p)
    n, d = 0, start
    while d <= end:
        daily, q15 = day_rows(conn, d, tz, devs, raw, p)
        t0 = datetime.combine(d, datetime.min.time(), tz)
        execute(conn, "DELETE FROM analytics.screen_15min WHERE start_utc >= %s AND start_utc < %s",
                (t0, t0 + timedelta(days=1)))
        n += upsert(conn, "analytics.screen_daily", daily, conflict=["date", "device_id"])
        if q15:
            n += upsert(conn, "analytics.screen_15min", q15, conflict=["start_utc", "device_id"])
        d += timedelta(days=1)
    return n
