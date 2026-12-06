"""I8: suggestions for notifications and late phone use, ranked smallest change first.

Only after evidence:
* an I7 finding (notifications from an app or channel were followed by higher stress) climbs a
  ladder, one rung per tried experiment: mute the channel -> batch the app -> a quiet window ->
  uninstall (uninstall only after the earlier rungs were tried). Messaging (people) is never told
  to go silent: at most batch.
* an I6 finding (phone use after the intended bedtime went with worse sleep) suggests a
  do-not-disturb window from the intended bedtime.
* without stress evidence either way: a channel tapped under 5% of the time that wakes the
  screen often can still be worth two weeks off ("noisy").

Every suggestion is a B7 block experiment (on and off by Mon-Thu / Fri-Sun blocks), whose daily
conditions are actions graded like any other (G5 compares followed and not within state).
The wording is fixed templates filled by code. Shadow until COMP_SCREEN_ADVICE is live.
"""

from __future__ import annotations

from datetime import date, timedelta

import psycopg

from healthtracker.components import component_status, is_live
from healthtracker.db import execute, fetch_all, fetch_one, insert, upsert
from healthtracker.screen.categories import load_map, resolve
from healthtracker.stats.designs import assign_blocks

LADDER = ("mute", "batch", "dnd", "uninstall")
MESSAGING = "messaging_people"
NOISY_TAP, NOISY_WAKES, NOISY_MIN = 0.05, 1.0, 30


def _app_label(conn: psycopg.Connection, pkg: str) -> str:
    if pkg == MESSAGING:
        return "messaging apps"
    row = fetch_one(conn, "SELECT label FROM knowledge.app_category WHERE pattern = %s AND kind <> 'domain'", (pkg,))
    return (row or {}).get("label") or pkg


def tried_steps(conn: psycopg.Connection, pkg: str, channel: str) -> set[str]:
    rows = fetch_all(conn, """SELECT protocol->>'step' AS step FROM analytics.experiment
                              WHERE protocol->>'kind' = 'screen' AND protocol->>'package' = %s
                                AND coalesce(protocol->>'channel', '') = %s AND status IN ('running', 'done')""",
                     (pkg, channel))
    return {r["step"] for r in rows}


def next_step(conn: psycopg.Connection, pkg: str, channel: str) -> str | None:
    tried = tried_steps(conn, pkg, channel)
    for step in LADDER:
        if pkg == MESSAGING and step in ("mute", "dnd", "uninstall"):
            continue  # messaging with people: batching is the most it is ever asked for
        if step == "uninstall" and not {"mute", "batch"} <= tried:
            return None
        if step not in tried:
            return step
    return None


def stress_text(app: str, channel: str, step: str, effect: float, confidence: str) -> str:
    lead = f"Notifications from {app} were followed by higher stress ({effect:+.1f} over 15 minutes, {confidence})."
    return lead + {
        "mute": f" Try two weeks with its {channel} channel off?" if channel else " Try two weeks with its notifications off?",
        "batch": f" Try two weeks of checking {app} only at 9:00, 15:00, and 21:00?",
        "dnd": f" Try two weeks of a quiet window for {app} during your working hours?",
        "uninstall": f" Muting and batching are done; try two weeks without {app} on the phone?",
    }[step]


def build_candidates(conn: psycopg.Connection, d: date) -> int:
    rows = []
    # I7: stress after notifications
    effects = fetch_all(conn, """SELECT * FROM analytics.notification_stress_effect WHERE kind = 'notification'
                                 AND status = 'effect' AND estimate > 0
                                 AND computed_on = (SELECT max(computed_on) FROM analytics.notification_stress_effect
                                                    WHERE computed_on <= %s)""", (d,))
    for e in effects:
        step = next_step(conn, e["package"], e["channel_id"])
        if not step:
            continue
        app = _app_label(conn, e["package"])
        rows.append({"id": f"{step}:{e['package']}|{e['channel_id']}", "kind": "stress", "package": e["package"],
                     "channel_id": e["channel_id"], "step": step, "label": app,
                     "text": stress_text(app, e["channel_id"], step, float(e["estimate"]), e["confidence"] or "possibly"),
                     "evidence": f"{e['n_events']} notifications; 80% interval {float(e['lo80']):+.1f} to {float(e['hi80']):+.1f}",
                     "effect": float(e["estimate"])})
    # I6: late phone use and sleep
    late = fetch_one(conn, """SELECT e.* FROM analytics.effect_estimate e JOIN analytics.hypothesis h ON h.id = e.hypothesis_id
                              WHERE h.exposure = 'scr_after_bedtime_min' AND h.outcome = 'sleep_score' AND h.lag_days = 0
                                AND e.computed_on <= %s ORDER BY e.computed_on DESC LIMIT 1""", (d,))
    if late and late["estimate"] is not None and float(late["estimate"]) < 0 and (late["p_direction"] or 0) >= 0.9 \
            and "dnd" not in tried_steps(conn, "phone", "bedtime"):
        from healthtracker.stats.records import confidence_word

        per30 = float(late["estimate"]) * 30
        rows.append({"id": "dnd:phone|bedtime", "kind": "sleep", "package": "phone", "channel_id": "bedtime", "step": "dnd",
                     "label": "the phone",
                     "text": (f"Phone use after your intended bedtime went with lower sleep scores ({per30:+.1f} points "
                              f"per 30 minutes, {confidence_word(float(late['p_direction']))}). Try do not disturb from "
                              "bedtime on some nights and not others, for four weeks?"),
                     "evidence": f"{late['n_days']} nights", "effect": per30})
    # Noisy channels: no stress evidence needed
    mapping = load_map(conn)
    for c in fetch_all(conn, """SELECT package, channel_id, count(*) AS n, avg((removal_reason = 'click')::int) AS tap,
                                       count(*) FILTER (WHERE woke_screen) / 28.0 AS wakes
                                FROM core.notification_event WHERE posted_at >= %s AND posted_at < %s
                                GROUP BY package, channel_id""", (d - timedelta(days=28), d + timedelta(days=1))):
        if resolve(mapping, c["package"]) == MESSAGING or c["n"] < NOISY_MIN:
            continue
        if float(c["tap"]) >= NOISY_TAP or float(c["wakes"]) < NOISY_WAKES:
            continue
        ch = c["channel_id"] or ""
        if any(r["package"] == c["package"] and r["channel_id"] == ch for r in rows) or "mute" in tried_steps(conn, c["package"], ch):
            continue
        app = _app_label(conn, c["package"])
        rows.append({"id": f"mute:{c['package']}|{ch}", "kind": "noisy", "package": c["package"], "channel_id": ch,
                     "step": "mute", "label": app,
                     "text": (f"{app}{f' ({ch})' if ch else ''}: {c['n'] / 28:.1f} notifications a day, tapped "
                              f"{float(c['tap']) * 100:.0f}% of the time, waking the screen {float(c['wakes']):.1f} times a day. "
                              f"Try two weeks with {'that channel' if ch else 'them'} off?"),
                     "evidence": "no stress evidence either way", "effect": None})
    order = {s: i for i, s in enumerate(LADDER)}
    kinds = {"stress": 0, "sleep": 1, "noisy": 2}
    rows.sort(key=lambda r: (order[r["step"]], kinds[r["kind"]], -(r["effect"] or 0)))
    execute(conn, "DELETE FROM analytics.screen_advice WHERE computed_on = %s", (d,))
    return upsert(conn, "analytics.screen_advice", [{"computed_on": d, "rank": i + 1, **r} for i, r in enumerate(rows)],
                  conflict=["computed_on", "id"]) if rows else 0


def visible_candidates(conn: psycopg.Connection) -> list[dict]:
    if not is_live(component_status(conn), "COMP_SCREEN_ADVICE"):
        return []
    rows = fetch_all(conn, """SELECT * FROM analytics.screen_advice
                              WHERE computed_on = (SELECT max(computed_on) FROM analytics.screen_advice) ORDER BY rank""")
    for r in rows:
        exp = fetch_one(conn, """SELECT id FROM analytics.experiment WHERE protocol->>'candidate' = %s
                                 AND status IN ('planned', 'running')""", (r["id"],))
        r["experiment_id"] = exp["id"] if exp else None
    return rows


# ------------------------------------------------------------------ the experiment
def conditions(c: dict) -> tuple[dict, list[list]]:
    pkg, ch = c["package"], c["channel_id"]
    key = f"{pkg}|{ch}"
    if c["step"] == "mute":
        a = {"label": "notifications off", "metric": f"notifications:{key}", "comparator": "<=", "target_value": 0,
             "action_text": f"keep {c['label']} {f'{ch} ' if ch else ''}notifications off today"}
        b = {"label": "as usual", "metric": f"notifications:{key}", "comparator": ">=", "target_value": 0,
             "action_text": f"leave {c['label']} notifications as usual today"}
        outcomes = [["avg_stress", 0], ["mood", 0]]
    elif c["step"] == "batch":
        a = {"label": "batched", "metric": f"app_opens:{pkg}", "comparator": "<=", "target_value": 3,
             "action_text": f"open {c['label']} only at 9:00, 15:00, and 21:00 today"}
        b = {"label": "as usual", "metric": f"app_opens:{pkg}", "comparator": ">=", "target_value": 0,
             "action_text": f"use {c['label']} as usual today"}
        outcomes = [["avg_stress", 0], ["mood", 0]]
    elif c["step"] == "dnd" and pkg == "phone":
        a = {"label": "quiet from bedtime", "metric": "screen_after_bedtime_tonight", "comparator": "<=", "target_value": 10,
             "action_text": "turn on do not disturb at your intended bedtime tonight and put the phone down"}
        b = {"label": "as usual", "metric": "screen_after_bedtime_tonight", "comparator": ">=", "target_value": 0,
             "action_text": "use the phone in the evening as usual"}
        outcomes = [["sleep_score", 1], ["sleep_total_min", 1], ["hrv", 1]]
    elif c["step"] == "dnd":
        a = {"label": "quiet window", "metric": f"notifications:{key}", "comparator": "<=", "target_value": 0,
             "action_text": f"keep {c['label']} silent from 9:00 to 17:00 today"}
        b = {"label": "as usual", "metric": f"notifications:{key}", "comparator": ">=", "target_value": 0,
             "action_text": f"leave {c['label']} notifications as usual today"}
        outcomes = [["avg_stress", 0], ["mood", 0]]
    else:  # uninstall
        a = {"label": "without the app", "metric": f"app_opens:{pkg}", "comparator": "<=", "target_value": 0,
             "action_text": f"don't use {c['label']} today"}
        b = {"label": "as usual", "metric": f"app_opens:{pkg}", "comparator": ">=", "target_value": 0,
             "action_text": f"use {c['label']} as usual today"}
        outcomes = [["avg_stress", 0], ["mood", 0]]
    return {"A": a, "B": b}, outcomes


def start_experiment(conn: psycopg.Connection, candidate_id: str, today: date, seed: int | None = None) -> int:
    c = fetch_one(conn, """SELECT * FROM analytics.screen_advice WHERE id = %s
                           ORDER BY computed_on DESC LIMIT 1""", (candidate_id,))
    if not c:
        raise ValueError("no such suggestion")
    if c["package"] == MESSAGING and c["step"] != "batch":
        raise ValueError("messaging with people is never silenced")
    if fetch_one(conn, """SELECT 1 FROM analytics.experiment WHERE protocol->>'candidate' = %s
                          AND status IN ('planned', 'running')""", (candidate_id,)):
        raise ValueError("that experiment is already running")
    start = today + timedelta(days=(7 - today.weekday()) % 7)  # blocks start on a Monday
    weeks = 4 if c["kind"] == "sleep" else 2
    conds, outcomes = conditions(c)
    assignment = assign_blocks(start, weeks, seed)
    days = sorted(assignment)
    name = {"mute": "Notifications off vs on", "batch": "Batched vs as usual", "dnd": "Quiet window vs as usual",
            "uninstall": "Without the app vs with it"}[c["step"]] + f": {c['label']}"
    protocol = {"kind": "screen", "candidate": candidate_id, "step": c["step"], "package": c["package"],
                "channel": c["channel_id"], "design": f"screen_{c['step']}", "name": name, "summary": c["text"],
                "conditions": conds, "outcomes": outcomes, "outcome": outcomes[0][0], "outcome_lag": outcomes[0][1],
                "block": "Mon-Thu and Fri-Sun"}
    return insert(conn, "analytics.experiment", {
        "hypothesis_id": None, "design_code": f"screen_{c['step']}",
        "design": f"randomized blocks of 3-4 days (Mon-Thu and Fri-Sun), {len(days)} days: {name}",
        "start_date": date.fromisoformat(days[0]), "end_date": date.fromisoformat(days[-1]),
        "assignment": assignment, "protocol": protocol,
        "status": "running" if date.fromisoformat(days[0]) <= today else "planned"})
