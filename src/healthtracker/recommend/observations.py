"""K1: the day's descriptive observations, the material for the detailed briefing.

Every observation is a fact code already knows, with an id, a section, its numbers in display
units, and a plain sentence that describes it (the template fallback). Nothing here advises:
advice only comes from rule actions. The LLM may reword and combine these sentences, citing their
ids, and may use no number that isn't in what it cites (llm/guard.py).

Sections (one LLM call each): recovery, training, nutrition, outlook. Groups within them:
recovery, near_miss, training, nutrition, outlook, learning, and screens (Section I aggregates).

Each source is read on its own and fails soft: one broken source drops its observations, never
the briefing. Medication stays apart: nothing here reads the medication tables (a test checks
every query), and readiness drivers derived from medication are dropped.
"""

from __future__ import annotations

import logging
import math
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

import psycopg

from healthtracker.components import component_status, is_live
from healthtracker.db import fetch_all, fetch_one
from healthtracker.medication import is_sensitive
from healthtracker.rules.base import near_miss
from healthtracker.units import Display, fmt_hour

log = logging.getLogger(__name__)

SECTIONS = ("recovery", "training", "nutrition", "outlook")
SECTION_TITLES = {"recovery": "Recovery", "training": "Training", "nutrition": "Nutrition", "outlook": "Outlook"}
# Which section a rule's near miss (and its actions) belong to, by rule domain.
DOMAIN_SECTION = {"recovery": "recovery", "sleep": "recovery", "training": "training", "injury": "training",
                  "experiment": "training", "nutrition": "nutrition", "body": "nutrition"}
DEFAULTS = {"detailed": 1.0, "near_frac": 0.2, "usual_days": 14.0}
GROUP_ORDER = {"recovery": 0, "training": 0, "nutrition": 0, "screens": 1, "near_miss": 2, "outlook": 3, "learning": 4}


@dataclass
class Observation:
    id: str
    section: str
    group: str
    text: str
    values: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


def briefing_params(conn: psycopg.Connection) -> dict[str, float]:
    rows = fetch_all(conn, "SELECT name, value FROM analytics.rule_parameter WHERE rule_id = 'ANALYSIS_BRIEFING'")
    return {**DEFAULTS, **{r["name"]: float(r["value"]) for r in rows}}


# ------------------------------------------------------------------ formatting
def _n(v, nd: int = 0):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return int(round(float(v))) if nd == 0 else round(float(v), nd)


def hm(minutes) -> str | None:
    if minutes is None:
        return None
    h, m = divmod(int(round(float(minutes))), 60)
    return f"{h}h{m:02d}"


def signed(v: float, nd: int = 1) -> str:
    return f"{abs(v):.{nd}f} SD {'above' if v >= 0 else 'below'}"


def fmt_margin_value(v: float, unit: str) -> str:
    if unit == "min":
        return hm(v) or ""
    if unit == "clock":
        return fmt_hour(v) or ""
    if unit == "%":
        return f"{_n(v)}%"
    if unit in ("SD", "g/kg"):
        return f"{v:.1f} {unit}"
    return f"{_n(v)}{' ' + unit if unit else ''}"


CMP_WORDS = {"<": "under", "<=": "at or under", ">": "over", ">=": "at or over"}


# ------------------------------------------------------------------ recovery
def recovery(conn, d: date, today: dict, comps: dict, params: dict, history: int) -> list[Observation]:
    out = []
    hrv, z = _n(today.get("hrv")), _n(today.get("hrv_z_30d"), 1)
    if hrv is not None:
        text = f"HRV last night was {hrv} ms"
        vals = {"hrv_ms": hrv}
        if z is not None:
            text += f", {signed(z)} your 30-day baseline"
            vals["hrv_vs_baseline_sd"] = z
        out.append(Observation("rec.hrv", "recovery", "recovery", text + ".", vals))
    rhr, rz = _n(today.get("resting_hr")), _n(today.get("rhr_z_30d"), 1)
    if rhr is not None:
        text = f"Resting HR was {rhr} bpm"
        vals = {"resting_hr_bpm": rhr}
        if rz is not None:
            text += f", {signed(rz)} baseline"
            vals["resting_hr_vs_baseline_sd"] = rz
        out.append(Observation("rec.rhr", "recovery", "recovery", text + ".", vals))
    if is_live(comps, "COMP_HRV_BANDS", history):
        for metric, label, unit, conv in (("ln_hrv", "7-day HRV", "ms", math.exp), ("resting_hr", "7-day resting HR", "bpm", float)):
            s = fetch_one(conn, """SELECT acute, band_lo, band_hi, status FROM analytics.metric_status
                                   WHERE date = %s AND metric = %s""", (d, metric))
            if s and s["status"] and s["acute"] is not None and s["band_lo"] is not None:
                v, lo, hi = (_n(conv(float(s[k]))) for k in ("acute", "band_lo", "band_hi"))
                where = {"below": "below", "above": "above", "within": "within"}.get(s["status"], s["status"])
                out.append(Observation(f"rec.band_{metric}", "recovery", "recovery",
                                       f"{label} is {v} {unit}, {where} its normal band of {lo}-{hi} {unit}.",
                                       {"value": v, "band_lo": lo, "band_hi": hi, "status": s["status"]}))
    sleep = today.get("sleep_total_min")
    if sleep is not None:
        n = int(params["usual_days"])
        mean = fetch_one(conn, """SELECT avg(sleep_total_min) AS m, count(sleep_total_min) AS n
                                  FROM analytics.daily_features WHERE date BETWEEN %s AND %s""",
                         (d - timedelta(days=n), d - timedelta(days=1)))
        text, vals = f"Sleep last night was {hm(sleep)}", {"sleep": hm(sleep)}
        if today.get("sleep_score") is not None:
            text += f" (score {_n(today['sleep_score'])})"
            vals["sleep_score"] = _n(today["sleep_score"])
        if mean and mean["m"] is not None and mean["n"] >= n // 2:
            diff = float(sleep) - float(mean["m"])
            text += (f", {abs(_n(diff))} min {'more' if diff >= 0 else 'less'} than the {n}-day mean of "
                     f"{hm(mean['m'])}")
            vals.update({"vs_mean_min": _n(diff), f"mean_{n}d": hm(mean["m"])})
        out.append(Observation("rec.sleep", "recovery", "recovery", text + ".", vals))
    bed = today.get("bedtime_hour")
    if bed is not None:
        n = int(params["usual_days"])
        rows = fetch_all(conn, """SELECT bedtime_hour FROM analytics.daily_features WHERE date BETWEEN %s AND %s
                                  AND bedtime_hour IS NOT NULL ORDER BY bedtime_hour""",
                         (d - timedelta(days=n), d - timedelta(days=1)))
        if len(rows) >= n // 2:
            vals_sorted = [float(r["bedtime_hour"]) for r in rows]
            usual = vals_sorted[len(vals_sorted) // 2]
            diff = round((float(bed) - usual) * 60)
            when = "about the usual time" if abs(diff) < 15 else f"{abs(diff)} min {'later' if diff > 0 else 'earlier'} than usual"
            out.append(Observation("rec.bedtime", "recovery", "recovery",
                                   f"Bedtime was {fmt_hour(bed)}, {when} ({fmt_hour(usual)}).",
                                   {"bedtime": fmt_hour(bed), "usual": fmt_hour(usual), "diff_min": diff}))
    if is_live(comps, "COMP_SLEEP_REGULARITY", history):
        sri = today.get("sri_28d") if today.get("sri_28d") is not None else today.get("sri_7d")
        if sri is not None:
            days = 28 if today.get("sri_28d") is not None else 7
            out.append(Observation("rec.sri", "recovery", "recovery",
                                   f"Sleep regularity (SRI, {days} days) is {_n(sri)} out of 100.",
                                   {"sri": _n(sri), "days": days}))
    out += readiness(conn, d, comps, history)
    return out


def readiness(conn, d: date, comps: dict, history: int) -> list[Observation]:
    """Readiness v1 or v2, whichever is in use, once its switch is live. Drivers derived from
    medication (the H4 flag) are never named."""
    if not (is_live(comps, "COMP_READINESS_V1", history) or is_live(comps, "COMP_READINESS_V2", history)):
        return []
    r = fetch_one(conn, "SELECT score, version, drivers, v2 FROM analytics.readiness_daily WHERE date = %s", (d,))
    if not r or r["score"] is None:
        return []
    score, version, drivers = r["score"], r["version"], r["drivers"] or []
    if not is_live(comps, "COMP_READINESS_V2", history) and r.get("v2") and version == "v2":
        version = "v1"  # v2 adopted by its backtest but not switched on: v1's score is the one shown
    drivers = [x for x in drivers if x.get("component") != "flag" and not is_sensitive(x.get("component", ""))]
    text = f"Readiness is {_n(score)} out of 100 (50 is a typical day)"
    if drivers:
        text += ": " + ", ".join(x["label"] for x in drivers[:3])
    return [Observation("rec.readiness", "recovery", "recovery", text + ".",
                        {"score": _n(score), "version": version, "drivers": [x["label"] for x in drivers[:3]]})]


# ------------------------------------------------------------------ near misses
def near_misses(conn, d: date, params: dict) -> list[Observation]:
    """Visible rules that didn't fire today but came within a margin of it."""
    rows = fetch_all(conn, """SELECT f.rule_id, f.details, r.domain, r.description FROM analytics.daily_flag f
                              JOIN analytics.rule r USING (rule_id)
                              WHERE f.date = %s AND NOT f.fired AND r.status = 'active'
                                AND f.details ? 'margins' AND NOT f.details ? 'suppressed'
                              ORDER BY f.rule_id""", (d,))
    out = []
    for r in rows:
        margins = r["details"].get("margins") or []
        if r["details"].get("eval_status") != "evaluated" or not near_miss(margins, params["near_frac"]):
            continue
        parts = []
        for m in margins:
            now, at = fmt_margin_value(m["value"], m["unit"]), fmt_margin_value(m["threshold"], m["unit"])
            parts.append(f"{m['label']} {now} (flags {CMP_WORDS[m['fires']]} {at})" if not m["met"]
                         else f"{m['label']} {now} (met)")
        section = DOMAIN_SECTION.get(r["domain"], "training")
        out.append(Observation(f"near.{r['rule_id'].lower()}", section, "near_miss",
                               f"Close to a flag ({r['description'].rstrip('.')}), not raised: " + "; ".join(parts) + ".",
                               {"rule": r["rule_id"], "conditions": [
                                   {"label": m["label"], "value": fmt_margin_value(m["value"], m["unit"]),
                                    "flags_at": fmt_margin_value(m["threshold"], m["unit"]), "met": m["met"]}
                                   for m in margins]}))
    return out


# ------------------------------------------------------------------ training
def _tz(conn) -> str:
    row = fetch_one(conn, "SELECT timezone FROM core.profile WHERE id = 1")
    return (row or {}).get("timezone") or "UTC"


def training(conn, d: date, today: dict, display: Display) -> list[Observation]:
    from healthtracker.planning.progression import deload_on, phase_week
    from healthtracker.planning.season import phase_on, phases

    out = []
    y = d - timedelta(days=1)
    tz = _tz(conn)
    done = fetch_all(conn, """SELECT w.id, w.sport, w.is_game, round(w.duration_s / 60.0) AS minutes, w.rpe,
                                     sf.internal_load, sf.pace_at_ref_hr_s_km, sf.decoupling_pct, sf.session_type,
                                     p.notes AS planned_name, p.planned_rpe, p.planned_internal_load
                              FROM core.v_workout w
                              LEFT JOIN analytics.session_features sf ON sf.workout_id = w.id
                              LEFT JOIN core.planned_session p ON p.linked_workout_id = w.id
                              WHERE w.superseded_by IS NULL AND (w.start_ts AT TIME ZONE %s)::date = %s
                              ORDER BY w.start_ts""", (tz, y))
    trend = fetch_one(conn, """SELECT level FROM analytics.fitness_trend WHERE metric = 'aerobic_pace'
                               AND date <= %s AND level IS NOT NULL ORDER BY date DESC LIMIT 1""", (y,))
    for i, w in enumerate(done):
        name = w["planned_name"] or ("game" if w["is_game"] else f"{w['sport']} session")
        text, vals = f"Yesterday: {name}, {_n(w['minutes'])} min", {"minutes": _n(w["minutes"])}
        if w["rpe"] is not None:
            text += f" at RPE {_n(w['rpe'])}"
            vals["rpe"] = _n(w["rpe"])
            if w["planned_rpe"] is not None:
                text += f" (planned {_n(w['planned_rpe'])})"
                vals["planned_rpe"] = _n(w["planned_rpe"])
        if w["internal_load"] is not None:
            text += f", load {_n(w['internal_load'])}"
            vals["load"] = _n(w["internal_load"])
            if w["planned_internal_load"] is not None:
                text += f" (planned {_n(w['planned_internal_load'])})"
                vals["planned_load"] = _n(w["planned_internal_load"])
        text += "."
        if w["pace_at_ref_hr_s_km"] is not None:
            pace = display.pace(float(w["pace_at_ref_hr_s_km"]))
            text += f" Pace at the reference HR was {pace}"
            vals["pace_at_ref_hr"] = pace
            if trend and trend["level"] is not None:
                diff = float(w["pace_at_ref_hr_s_km"]) - float(trend["level"])
                if display.imperial:
                    diff *= 1.609344
                text += (f", {abs(_n(diff))} s {'slower' if diff > 0 else 'faster'} than the trend ({display.pace(float(trend['level']))})"
                         if abs(diff) >= 1 else ", on the trend")
                vals.update({"vs_trend_s": _n(diff), "trend": display.pace(float(trend["level"]))})
            text += "."
        if w["decoupling_pct"] is not None:
            dec = _n(w["decoupling_pct"], 1)
            text += f" Decoupling was {dec}% ({'under' if dec < 5 else 'over'} the 5% mark)."
            vals["decoupling_pct"] = dec
        out.append(Observation(f"train.yesterday_{i + 1}", "training", "training", text, vals))
    if not done:
        out.append(Observation("train.yesterday", "training", "training", "No training was recorded yesterday.", {}))

    rows = phases(conn)
    phase = phase_on(rows, d) if rows else today.get("season_phase")
    monday = d - timedelta(days=d.weekday())
    week = phase_week(rows, monday) if rows else None
    if phase:
        from healthtracker.planning.library import PHASE_WORDS

        text = f"This is {'week ' + str(week) + ' of ' if week else ''}the {PHASE_WORDS.get(phase, phase)} phase"
        vals = {"phase": phase, "week": week}
        try:
            if deload_on(conn, d):
                text += ", a deload week"
                vals["deload"] = True
        except Exception:  # noqa: BLE001 - the deload label is a nicety
            log.exception("deload check failed")
        plan = fetch_one(conn, """SELECT summary FROM analytics.week_plan WHERE week_start = %s AND superseded_at IS NULL
                                  ORDER BY version DESC LIMIT 1""", (monday,))
        if plan and (plan["summary"] or {}).get("taper"):
            text += ", tapering before a tournament"
            vals["taper"] = True
        out.append(Observation("train.phase", "training", "training", text + ".", vals))
    planned = fetch_all(conn, """SELECT session_type, notes, sport, planned_duration_min, planned_rpe, reason, key
                                 FROM core.planned_session WHERE date = %s AND status <> 'skipped'
                                 ORDER BY session_type = 'game' DESC, key DESC NULLS LAST, id""", (d,))
    for i, s in enumerate(planned):
        name = s["notes"] or ("game" if s["session_type"] == "game" else f"{s['session_type']} {s['sport']}")
        text, vals = f"Planned today: {name}", {"session": name}
        if s["planned_duration_min"]:
            text += f", {_n(s['planned_duration_min'])} min"
            vals["minutes"] = _n(s["planned_duration_min"])
        if s["planned_rpe"]:
            text += f" at RPE {_n(s['planned_rpe'])}"
            vals["rpe"] = _n(s["planned_rpe"])
        why = (s["reason"] or {}).get("why")
        if why:
            text += f". Purpose: {why[0].lower() + why[1:]}"
            vals["purpose"] = why
        out.append(Observation(f"train.today_{i + 1}", "training", "training", text.rstrip(".") + ".", vals))
    if not planned:
        out.append(Observation("train.today", "training", "training", "Nothing is planned today.", {}))
    nxt = today.get("next_game_in_days")
    if nxt is not None:
        n = _n(nxt)
        when = "today" if n == 0 else "tomorrow" if n == 1 else f"in {n} days"
        out.append(Observation("train.next_game", "training", "training", f"The next game is {when}.", {"days": n}))
    return out


# ------------------------------------------------------------------ nutrition
def nutrition(conn, d: date, display: Display) -> list[Observation]:
    out = []
    y = d - timedelta(days=1)
    week = fetch_all(conn, """SELECT date, food_log_complete, kcal, protein_g, protein_g_per_kg, weight_kg_smoothed
                              FROM analytics.daily_features WHERE date BETWEEN %s AND %s ORDER BY date""",
                     (d - timedelta(days=7), y))
    by_date = {r["date"]: r for r in week}
    targets = {t["nutrient"]: t for t in fetch_all(conn, """SELECT nutrient, basis, min_value, max_value
                                                            FROM core.nutrient_target WHERE active
                                                              AND nutrient IN ('kcal', 'protein_g')""")}
    kcal_t, prot_t = targets.get("kcal"), targets.get("protein_g")
    yr = by_date.get(y)
    if yr and yr["food_log_complete"]:
        text, vals = f"Yesterday: {_n(yr['kcal'])} kcal", {"kcal": _n(yr["kcal"])}
        if kcal_t and (kcal_t["min_value"] is not None or kcal_t["max_value"] is not None):
            lo, hi = _n(kcal_t["min_value"]), _n(kcal_t["max_value"])
            k = float(yr["kcal"] or 0)
            where = ("under" if lo is not None and k < lo else "over" if hi is not None and k > hi else "within")
            rng = f"{lo}-{hi}" if lo is not None and hi is not None else str(lo if lo is not None else hi)
            text += f" ({where} the {rng} kcal target)"
            vals.update({"kcal_target": rng, "kcal_vs_target": where})
        if yr["protein_g"] is not None:
            text += f" and {_n(yr['protein_g'])} g protein"
            vals["protein_g"] = _n(yr["protein_g"])
            if yr["protein_g_per_kg"] is not None:
                text += f" ({_n(yr['protein_g_per_kg'], 1)} g/kg"
                vals["protein_g_per_kg"] = _n(yr["protein_g_per_kg"], 1)
                if prot_t and prot_t["min_value"] is not None and prot_t["basis"] == "per_kg_bodyweight":
                    text += f", target {_n(prot_t['min_value'], 1)}+ g/kg"
                    vals["protein_target_g_per_kg"] = _n(prot_t["min_value"], 1)
                text += ")"
        out.append(Observation("nut.yesterday", "nutrition", "nutrition", text + ".", vals))
    else:
        out.append(Observation("nut.yesterday", "nutrition", "nutrition", "Yesterday's food log isn't marked complete.", {}))
    complete = [r for r in week if r["food_log_complete"]]
    out.append(Observation("nut.logging", "nutrition", "nutrition",
                           f"Food was logged completely on {len(complete)} of the last 7 days.",
                           {"complete_days": len(complete), "of": 7}))
    if prot_t and prot_t["min_value"] is not None and prot_t["basis"] == "per_kg_bodyweight":
        monday = d - timedelta(days=d.weekday())
        this_week = [r for r in complete if r["date"] >= monday and r["protein_g_per_kg"] is not None]
        if this_week:
            under = sum(1 for r in this_week if float(r["protein_g_per_kg"]) < float(prot_t["min_value"]))
            out.append(Observation("nut.protein_week", "nutrition", "nutrition",
                                   f"Protein was under target on {under} of {len(this_week)} logged days this week.",
                                   {"under_days": under, "logged_days": len(this_week)}))
    out += weight_path(conn, d, display)
    return out


def weight_path(conn, d: date, display: Display) -> list[Observation]:
    from healthtracker.goals.progress import goal_progress
    from healthtracker.stats.insights import load_features_frame

    goal = fetch_one(conn, """SELECT * FROM core.goal WHERE active AND goal_type = 'body_weight'
                              ORDER BY id LIMIT 1""")
    if not goal:
        return []
    p = goal_progress(conn, goal, load_features_frame(conn, d), d)
    if p.get("current") is None or p.get("status") in ("no_data", "not_tracked"):
        return []
    u = display.weight_unit
    cur = display.weight(p["current"])
    text, vals = f"Weight trend is {cur} {u}", {"trend": cur}
    if p.get("expected") is not None:
        exp = display.weight(p["expected"])
        word = {"on_track": "on", "ahead": "ahead of", "behind": "behind"}.get(p["status"], "near")
        text += f", {word} the planned path ({exp} {u} for today)"
        vals.update({"planned": exp, "status": p["status"]})
    if p.get("rate_per_week") is not None:
        rate = display.weight(p["rate_per_week"])
        text += f"; it is moving {abs(rate):.1f} {u} a week {'down' if rate < 0 else 'up'}"
        vals["rate_per_week"] = rate
    return [Observation("nut.weight", "nutrition", "nutrition", text + ".", vals)]


# ------------------------------------------------------------------ outlook and learning
def outlook(conn, d: date, display: Display) -> list[Observation]:
    """G2 goal arrival ranges, only where the forecast is live and beats naive (goal_forecast checks)."""
    from healthtracker.goals.progress import goal_progress
    from healthtracker.stats.insights import load_features_frame

    goals = fetch_all(conn, "SELECT * FROM core.goal WHERE active AND goal_type IN ('body_weight', 'performance') ORDER BY id")
    if not goals:
        return []
    feats = load_features_frame(conn, d)
    out = []
    for g in goals:
        eta = goal_progress(conn, g, feats, d).get("eta")
        if not eta:
            continue
        likely, early, late = (_day(eta.get(k)) for k in ("likely", "earliest", "latest"))
        if likely:
            text = f"{g['description'].rstrip('.')}: most likely around {likely}"
            if early and late:
                text += f" (80% range {early} to {late})"
            elif early:
                text += f" (80% range from {early}, the latest not within a year)"
        else:
            text = f"{g['description'].rstrip('.')}: not within a year at the current trend"
        out.append(Observation(f"out.goal_{g['id']}", "outlook", "outlook", text + ".",
                               {"likely": likely, "earliest": early, "latest": late}))
    return out


def _day(iso: str | None) -> str | None:
    return f"{date.fromisoformat(iso):%b} {date.fromisoformat(iso).day}" if iso else None


def learning(conn) -> list[Observation]:
    """C5 records only, with their fixed confidence words (never stronger)."""
    from healthtracker.recommend.builder import supported_insights

    out = []
    for i, r in enumerate(supported_insights(conn)):
        text = r["finding"].strip()
        if r["confidence"] and r["confidence"].lower() not in text.lower():
            text = f"{text.rstrip('.')} ({r['confidence']})."
        out.append(Observation(f"learn.{i + 1}", "outlook", "learning", text, {"confidence": r["confidence"]}))
    return out


# ------------------------------------------------------------------ screens (Section I)
def screens(conn, d: date) -> list[Observation]:
    """Aggregates only, from complete days: last night's phone use after the intended bedtime and
    pickups in the night, and yesterday's screen minutes against the usual. Never an app."""
    rows = {r["date"]: r for r in fetch_all(conn, """
        SELECT date, active_min, after_bedtime_min, night_pickups FROM analytics.screen_daily
        WHERE device_id = 0 AND complete AND date BETWEEN %s AND %s""", (d - timedelta(days=29), d))}
    out = []
    night = rows.get(d)
    if night and night["after_bedtime_min"] is not None:
        late, picks = _n(night["after_bedtime_min"]), night["night_pickups"] or 0
        text = (f"Last night the phone was in use for {late} min after the intended bedtime" if late
                else "Last night the phone wasn't used after the intended bedtime")
        text += f", with {picks} pickup{'s' if picks != 1 else ''} during the night." if picks else "."
        out.append(Observation("scr.night", "recovery", "screens", text,
                               {"after_bedtime_min": late, "night_pickups": picks}))
    y = rows.get(d - timedelta(days=1))
    usual = sorted(float(r["active_min"]) for k, r in rows.items() if k < d - timedelta(days=1) and r["active_min"] is not None)
    if y and y["active_min"] is not None and len(usual) >= 7:
        med = usual[len(usual) // 2]
        diff = float(y["active_min"]) - med
        out.append(Observation("scr.yesterday", "recovery", "screens",
                               f"Screen time yesterday was {hm(y['active_min'])}, "
                               f"{hm(abs(diff))} {'more' if diff >= 0 else 'less'} than the usual {hm(med)}.",
                               {"screen": hm(y["active_min"]), "usual": hm(med)}))
    return out


# ------------------------------------------------------------------ all together
def build_observations(conn: psycopg.Connection, d: date, snapshot: dict, display: Display,
                       history_days: int = 0, params: dict | None = None) -> list[Observation]:
    """`snapshot` is the recommendation's input snapshot (features_today is read from it)."""
    params = params or briefing_params(conn)
    comps = component_status(conn)
    today = snapshot.get("features_today") or {}
    history = int(history_days or 0)
    parts = [
        ("recovery", lambda: recovery(conn, d, today, comps, params, history)),
        ("near_misses", lambda: near_misses(conn, d, params)),
        ("training", lambda: training(conn, d, today, display)),
        ("nutrition", lambda: nutrition(conn, d, display)),
        ("outlook", lambda: outlook(conn, d, display)),
        ("learning", lambda: learning(conn)),
        ("screens", lambda: screens(conn, d)),
    ]
    out: list[Observation] = []
    for name, fn in parts:
        try:
            with conn.transaction():  # a savepoint: a failed read never aborts the day's writes
                out += fn()
        except Exception:  # noqa: BLE001 - one source failing drops only its observations
            log.exception("briefing observations: %s failed", name)
    return sorted(out, key=lambda o: GROUP_ORDER.get(o.group, 9))  # stable: each source keeps its order
