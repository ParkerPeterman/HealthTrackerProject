"""I9: the Screens pages. Every number comes from the I5 features or the raw device events;
messaging apps appear only as their category, and nothing here names a notification's text."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from healthtracker.api.deps import get_conn, local_date
from healthtracker.db import fetch_all, fetch_one
from healthtracker.jsonutil import to_jsonable
from healthtracker.profile import load_profile
from healthtracker.screen.categories import load_map, resolve
from healthtracker.screen.features import intersect, load, norm, params, subtract

router = APIRouter(prefix="/api/screens", tags=["screens"])
MESSAGING = "messaging_people"


def _ms(t: float | datetime) -> int:
    return int((t.timestamp() if isinstance(t, datetime) else t) * 1000)


def labels(conn: psycopg.Connection) -> dict[str, str]:
    """Friendly names for apps and window classes. Websites keep their domain, so the phone's
    YouTube app and youtube.com on the desktop stay two rows."""
    return {r["pattern"]: r["label"] for r in fetch_all(conn, """SELECT pattern, label FROM knowledge.app_category
                                                                 WHERE kind <> 'domain'""") if r["label"]}


def _merge(blocks: list[tuple[float, float, str, str]], gap: float = 30) -> list[list]:
    out: list[list] = []
    for a, b, app, cat in sorted(blocks):
        if out and out[-1][2] == app and a - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b, app, cat])
    return out


@router.get("/day")
def day(day: date | None = None, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Today timeline: a lane per device (app blocks by category, unattended time, gaps, notification
    ticks), Garmin stress on top, sleep and activity shading."""
    d = day or local_date(conn)
    tz = load_profile(conn).tz
    t0 = datetime.combine(d, datetime.min.time(), tz)
    t1 = t0 + timedelta(days=1)
    devs, _ = load(conn, t0 - timedelta(hours=3), t1, params(conn))
    names = {r["id"]: r["name"] for r in fetch_all(conn, "SELECT id, name FROM core.device")}
    lab = labels(conn)
    mapping = load_map(conn)
    win = [(t0.timestamp(), t1.timestamp())]
    lanes = []
    for x in devs:
        blocks = [[a, b, app, cat] for a, b, app, cat in _merge(x.blocks) if b > win[0][0] and a < win[0][1]]
        gaps = subtract(win, x.covered)
        notes = []
        if x.kind == "phone":
            for n in fetch_all(conn, """SELECT package, channel_id, posted_at, removal_reason, woke_screen
                                        FROM core.notification_event WHERE device_id = %s
                                        AND posted_at >= %s AND posted_at < %s ORDER BY posted_at""",
                               (x.device_id, t0, t1)):
                cat = resolve(mapping, n["package"])
                notes.append({"t": _ms(n["posted_at"]), "category": cat,
                              "app": None if cat == MESSAGING else lab.get(n["package"], n["package"]),
                              "tapped": n["removal_reason"] == "click", "woke": bool(n["woke_screen"])})
        lanes.append({
            "device_id": x.device_id, "name": names.get(x.device_id), "kind": x.kind,
            "blocks": [{"s": _ms(max(a, win[0][0])), "e": _ms(min(b, win[0][1])), "category": cat,
                        "app": "Messaging" if app == MESSAGING else lab.get(app, app)} for a, b, app, cat in blocks],
            "unattended": [[_ms(a), _ms(b)] for a, b in intersect(norm(x.unattended), win)],
            "gaps": [[_ms(a), _ms(b)] for a, b in gaps if b - a >= 600],
            "notifications": notes,
        })
    stress = fetch_all(conn, """SELECT ts, stress FROM core.intraday_stress WHERE ts >= %s AND ts < %s
                                AND NOT in_sleep ORDER BY ts""", (t0, t1))
    sleep = fetch_all(conn, """SELECT sleep_start, sleep_end FROM core.sleep WHERE sleep_end > %s AND sleep_start < %s""",
                      (t0, t1))
    acts = fetch_all(conn, """SELECT sport, is_game, start_ts, duration_s FROM core.v_workout
                              WHERE superseded_by IS NULL AND start_ts >= %s AND start_ts < %s""", (t0, t1))
    totals = {r["device_id"]: r for r in fetch_all(conn, """SELECT device_id, complete, active_min, unattended_min, pickups,
                                                                  notifications FROM analytics.screen_daily
                                                           WHERE date = %s""", (d,))}
    return to_jsonable({
        "date": d, "start": _ms(t0), "end": _ms(t1), "lanes": lanes,
        "stress": [[_ms(r["ts"]), r["stress"]] for r in stress],
        "sleep": [[_ms(r["sleep_start"]), _ms(r["sleep_end"])] for r in sleep],
        "activities": [[_ms(a["start_ts"]), _ms(a["start_ts"] + timedelta(seconds=float(a["duration_s"] or 0))),
                        "game" if a["is_game"] else a["sport"]] for a in acts],
        "totals": totals,
    })


@router.get("/week")
def week(end: date | None = None, device_id: int = 0, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Hour x day heatmap: active minutes and the main category in each hour."""
    e = end or local_date(conn)
    s = e - timedelta(days=6)
    tz = load_profile(conn).tz
    rows = fetch_all(conn, """SELECT start_utc, active_min, by_category FROM analytics.screen_15min
                              WHERE device_id = %s AND start_utc >= %s AND start_utc < %s""",
                     (device_id, datetime.combine(s, datetime.min.time(), tz),
                      datetime.combine(e + timedelta(days=1), datetime.min.time(), tz)))
    grid = {(s + timedelta(days=i)).isoformat(): [{"min": 0.0, "cats": defaultdict(float)} for _ in range(24)]
            for i in range(7)}
    for r in rows:
        t = r["start_utc"].astimezone(tz)
        cell = grid.get(t.date().isoformat())
        if cell is None:
            continue
        c = cell[t.hour]
        c["min"] += float(r["active_min"])
        for k, v in (r["by_category"] or {}).items():
            c["cats"][k] += float(v)
    out = {day: [{"min": round(c["min"], 1), "top": max(c["cats"], key=c["cats"].get) if c["cats"] else None}
                 for c in hours] for day, hours in grid.items()}
    complete = {r["date"].isoformat(): r["complete"] for r in fetch_all(
        conn, "SELECT date, complete FROM analytics.screen_daily WHERE device_id = %s AND date BETWEEN %s AND %s",
        (device_id, s, e))}
    devices = fetch_all(conn, "SELECT id, name, kind FROM core.device WHERE active ORDER BY id")
    return to_jsonable({"start": s, "end": e, "device_id": device_id, "days": out, "complete": complete,
                        "devices": devices})


@router.get("/apps")
def apps(days: int = 28, device_id: int = 0, end: date | None = None,
         conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Leaderboard by category and app: minutes a day, a sparkline, peak hour, minutes per launch."""
    e = end or local_date(conn) - timedelta(days=1)
    s = e - timedelta(days=days - 1)
    rows = fetch_all(conn, """SELECT date, by_category, by_app FROM analytics.screen_daily
                              WHERE device_id = %s AND complete AND date BETWEEN %s AND %s ORDER BY date""",
                     (device_id, s, e))
    n = len(rows) or 1
    dates = [r["date"] for r in rows]
    cat_series: dict[str, list[float]] = defaultdict(lambda: [0.0] * len(rows))
    app_series: dict[str, list[float]] = defaultdict(lambda: [0.0] * len(rows))
    for i, r in enumerate(rows):
        for k, v in (r["by_category"] or {}).items():
            cat_series[k][i] = float(v)
        for k, v in (r["by_app"] or {}).items():
            app_series[k][i] = float(v)
    tz = load_profile(conn).tz
    dev_clause = "" if device_id == 0 else "AND device_id = %(dev)s"
    sessions = fetch_all(conn, f"""SELECT app, domain, category, count(*) AS launches,
                                         array_agg(extract(hour FROM start_utc AT TIME ZONE %(tz)s)::int) AS hours
                                  FROM core.screen_session WHERE start_utc >= %(s)s AND start_utc < %(e)s {dev_clause}
                                  GROUP BY app, domain, category""",
                         {"tz": str(tz), "s": datetime.combine(s, datetime.min.time(), tz),
                          "e": datetime.combine(e + timedelta(days=1), datetime.min.time(), tz), "dev": device_id})
    launches: dict[str, int] = defaultdict(int)
    hours: dict[str, list[int]] = defaultdict(list)
    cat_of: dict[str, str] = {}
    for r in sessions:
        key = MESSAGING if r["category"] == MESSAGING else (r["domain"] or r["app"])
        launches[key] += r["launches"]
        hours[key] += r["hours"]
        cat_of[key] = r["category"]
    lab = labels(conn)
    app_rows = []
    for k, series in app_series.items():
        total = sum(series)
        if total < 5:
            continue
        hs = hours.get(k) or []
        app_rows.append({"key": k, "label": "Messaging (people)" if k == MESSAGING else lab.get(k, k),
                         "category": MESSAGING if k == MESSAGING else cat_of.get(k, "other"),
                         "min_per_day": round(total / n, 1), "spark": [round(v, 1) for v in series],
                         "peak_hour": max(set(hs), key=hs.count) if hs else None,
                         "min_per_launch": round(total / launches[k], 1) if launches.get(k) else None})
    app_rows.sort(key=lambda r: -r["min_per_day"])
    cats = sorted(({"category": k, "min_per_day": round(sum(v) / n, 1), "spark": [round(x, 1) for x in v]}
                   for k, v in cat_series.items()), key=lambda r: -r["min_per_day"])
    return to_jsonable({"days": len(rows), "dates": dates, "categories": cats, "apps": app_rows[:30]})


@router.get("/notifications")
def notifications(days: int = 28, end: date | None = None, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Per app and channel: volume, tap rate, screen wakes, and the stress effect (I7) or "too early".
    Messaging apps are one row, their category, with no app or channel."""
    e = end or local_date(conn)
    s = e - timedelta(days=days)
    rows = fetch_all(conn, """SELECT package, channel_id, count(*) AS n,
                                     count(*) FILTER (WHERE removal_reason = 'click') AS taps,
                                     count(*) FILTER (WHERE woke_screen) AS wakes
                              FROM core.notification_event WHERE posted_at >= %s AND posted_at < %s
                              GROUP BY package, channel_id""", (datetime.combine(s, datetime.min.time(), UTC),
                                                                 datetime.combine(e + timedelta(days=1), datetime.min.time(), UTC)))
    mapping, lab = load_map(conn), labels(conn)
    from healthtracker.components import component_status, is_live

    live = is_live(component_status(conn), "COMP_SCREEN_EFFECTS")
    effects = {}
    if live:  # I7 findings are shown only once the switch is on
        effects = {(r["package"], r["channel_id"] or None): r for r in fetch_all(conn, """
            SELECT DISTINCT ON (package, channel_id) * FROM analytics.notification_stress_effect
            WHERE kind = 'notification' ORDER BY package, channel_id, computed_on DESC""")}
    merged: dict[tuple, dict] = {}
    for r in rows:
        cat = resolve(mapping, r["package"])
        key = (MESSAGING, None) if cat == MESSAGING else (r["package"], r["channel_id"])
        m = merged.setdefault(key, {"package": key[0], "channel_id": key[1], "category": cat, "n": 0, "taps": 0, "wakes": 0})
        for k in ("n", "taps", "wakes"):
            m[k] += r[k]
    out = []
    for (pkg, ch), m in merged.items():
        eff = effects.get((pkg, ch))
        out.append({**m, "label": "Messaging (people)" if pkg == MESSAGING else lab.get(pkg, pkg),
                    "per_day": round(m["n"] / days, 1), "tap_rate": round(m["taps"] / m["n"], 3) if m["n"] else None,
                    "wakes_per_day": round(m["wakes"] / days, 1),
                    "effect": None if not eff else {k: eff.get(k) for k in (
                        "status", "estimate", "lo80", "hi80", "n_events", "confidence", "text")}})
    out.sort(key=lambda r: (not (r["effect"] and r["effect"]["status"] == "effect"), -r["n"]))  # findings first
    return to_jsonable({"days": days, "channels": out, "effects_live": live})


@router.get("/sleep")
def sleep_boundary(days: int = 14, end: date | None = None, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """The last hour before sleep and the first after waking, night over night."""
    e = end or local_date(conn)
    rows = fetch_all(conn, """SELECT s.date, s.pre_sleep_60_min, s.after_bedtime_min, s.night_pickups,
                                     s.first_pickup_after_wake_min, s.first_hour_phone_min, f.sleep_score,
                                     f.sleep_total_min, f.bedtime_hour
                              FROM analytics.screen_daily s LEFT JOIN analytics.daily_features f USING (date)
                              WHERE s.device_id = 0 AND s.complete AND s.date BETWEEN %s AND %s ORDER BY s.date""",
                     (e - timedelta(days=days - 1), e))
    p = params(conn)
    return to_jsonable({"intended_bedtime_h": p["intended_bedtime_h"], "nights": rows})


class BedtimeIn(BaseModel):
    hour: float = Field(ge=20, le=27)  # local hour; 24.5 = 00:30


@router.put("/bedtime")
def set_bedtime(body: BedtimeIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """The intended bedtime behind "phone use after bedtime" (logged in the parameter history)."""
    from healthtracker.stats.tuning import set_parameter

    set_parameter(conn, "ANALYSIS_SCREENTIME", "intended_bedtime_h", round(body.hour * 4) / 4, "set in the app")
    return {"intended_bedtime_h": round(body.hour * 4) / 4}


@router.get("/focus")
def focus(days: int = 28, end: date | None = None, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Deep-work blocks by day, fragmentation (app switches an hour), and focus beside readiness."""
    e = end or local_date(conn) - timedelta(days=1)
    rows = fetch_all(conn, """SELECT s.date, s.work_blocks, s.longest_work_block_min, s.app_switches_per_hour,
                                     s.phone_while_desktop_min, r.score AS readiness
                              FROM analytics.screen_daily s LEFT JOIN analytics.readiness_daily r USING (date)
                              WHERE s.device_id = 0 AND s.complete AND s.date BETWEEN %s AND %s ORDER BY s.date""",
                     (e - timedelta(days=days - 1), e))
    return to_jsonable({"days": rows})


@router.get("/coverage")
def coverage(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Each device: last sync, its latest heartbeat, coverage over two weeks, recent gaps, and the
    phone-silent alert (nothing for hours while the watch shows me awake)."""
    from healthtracker.screen.health import silent_phones

    e = local_date(conn)
    devices = fetch_all(conn, """SELECT id, name, kind, joined_on, last_seen, last_seq, app_version, active
                                 FROM core.device ORDER BY id""")
    for dv in devices:
        dv["heartbeat"] = fetch_one(conn, """SELECT at_utc, queue_events, oldest_unsent_h, battery_pct, charging
                                             FROM core.device_heartbeat WHERE device_id = %s
                                             ORDER BY at_utc DESC LIMIT 1""", (dv["id"],))
        dv["days"] = fetch_all(conn, """SELECT date, covered_min, complete FROM analytics.screen_daily
                                        WHERE device_id = %s AND date BETWEEN %s AND %s ORDER BY date""",
                               (dv["id"], e - timedelta(days=13), e))
        dv["gaps"] = fetch_all(conn, """SELECT start_utc, end_utc, reason FROM core.device_gap WHERE device_id = %s
                                        AND end_utc > now() - interval '7 days' ORDER BY start_utc DESC LIMIT 10""",
                               (dv["id"],))
    return to_jsonable({"devices": devices, "alerts": silent_phones(conn)})


# ------------------------------------------------------------------ I8 suggestions and experiments
@router.get("/advice")
def advice(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Ranked notification suggestions (I8, shadow until COMP_SCREEN_ADVICE is live)."""
    try:
        from healthtracker.screen.advice import visible_candidates
    except ImportError:  # before I8
        return {"candidates": []}
    return to_jsonable({"candidates": visible_candidates(conn)})


@router.post("/advice/{candidate_id}/start")
def start_advice(candidate_id: str, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Start a suggestion's block experiment (only once COMP_SCREEN_ADVICE is live)."""
    from fastapi import HTTPException

    from healthtracker.components import component_status, is_live
    from healthtracker.screen.advice import start_experiment

    if not is_live(component_status(conn), "COMP_SCREEN_ADVICE"):
        raise HTTPException(409, "screen suggestions are still in testing (COMP_SCREEN_ADVICE)")
    try:
        exp_id = start_experiment(conn, candidate_id, local_date(conn))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"experiment_id": exp_id}


@router.get("/experiments")
def screen_experiments(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    rows = fetch_all(conn, """SELECT id, coalesce(protocol->>'name', design) AS name, status, start_date, end_date,
                                     protocol->>'summary' AS summary, result
                              FROM analytics.experiment WHERE protocol->>'kind' = 'screen'
                              ORDER BY start_date DESC""")
    return to_jsonable({"experiments": rows})
