"""Today screen, recommendations and ratings, approvals, rules, experiments, pipeline."""

from __future__ import annotations

import logging
import threading
from datetime import date, timedelta
from datetime import date as Date
from typing import Literal

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from healthtracker.api.deps import bad_request, get_conn, local_date, not_found
from healthtracker.api.routes.goals import goals_summary
from healthtracker.api.routes.training import ADDON_NAMES
from healthtracker.db import execute, fetch_all, fetch_one
from healthtracker.goals.targets import decide_target, pending_target_proposals
from healthtracker.jsonutil import to_jsonable
from healthtracker.stats.experiments import create_experiment, protocol_for
from healthtracker.stats.promotion import decide_status, set_status
from healthtracker.stats.tuning import decide_parameter, pending_parameter_proposals, set_parameter

router = APIRouter(prefix="/api", tags=["coach"])


def _recommendation(conn: psycopg.Connection, rec: dict | None) -> dict | None:
    if not rec:
        return None
    rec["actions"] = fetch_all(conn, """SELECT a.*, r.domain FROM analytics.recommendation_action a
                                        JOIN analytics.rule r USING (rule_id)
                                        WHERE a.recommendation_id = %s AND a.visible ORDER BY a.id""", (rec["id"],))
    rec["flags"] = [f for f in (rec.get("decisions") or {}).get("fired", []) if f.get("visible")]
    rec["briefing"] = briefing_sections(conn, rec["id"])
    rec.pop("input_snapshot", None)
    return rec


def briefing_sections(conn: psycopg.Connection, rec_id: int) -> list[dict]:
    """K3: the shown briefing sections, each sentence with the observations and actions behind it."""
    from healthtracker.recommend.observations import SECTION_TITLES

    rows = fetch_all(conn, """SELECT section, sentences, observations, actions, source, guard
                              FROM analytics.briefing_section WHERE recommendation_id = %s AND shown
                              ORDER BY position""", (rec_id,))
    out = []
    for r in rows:
        items = {o["id"]: {"id": o["id"], "kind": "observation", "text": o["text"], "values": o.get("values") or {}}
                 for o in r["observations"]}
        items.update({a["id"]: {"id": a["id"], "kind": "action", "text": a["text"], "values": {}} for a in r["actions"]})
        out.append({"section": r["section"], "title": SECTION_TITLES.get(r["section"], r["section"]),
                    "source": r["source"],
                    "sentences": [{"text": s["text"], "basis": [items[x] for x in s.get("refs", []) if x in items]}
                                  for s in r["sentences"]]})
    return out


@router.get("/today")
def today(day: date | None = None, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    d = day or local_date(conn)
    rec = fetch_one(conn, "SELECT * FROM analytics.recommendation WHERE date = %s AND kind = 'daily'", (d,))
    status = (rec or {}).get("input_snapshot", {}).get("status") if rec else None
    week = fetch_one(conn, """SELECT id, date, rendered_text FROM analytics.recommendation
                              WHERE kind = 'weekly' AND date <= %s ORDER BY date DESC LIMIT 1""", (d + timedelta(days=1),))
    food = fetch_one(conn, """SELECT round(sum(kcal)) AS kcal, round(sum(protein_g)) AS protein_g, count(*) AS n
                              FROM core.v_food_nutrients WHERE date = %s""", (d,))
    food_status = fetch_one(conn, "SELECT complete FROM core.food_day_status WHERE date = %s", (d,))
    yesterday_status = fetch_one(conn, "SELECT complete FROM core.food_day_status WHERE date = %s",
                                 (d - timedelta(days=1),))
    tz_row = fetch_one(conn, "SELECT timezone FROM core.profile WHERE id = 1")
    weight = fetch_one(conn, """SELECT weight_kg, ts FROM core.body_measurement
                                WHERE (ts AT TIME ZONE %s)::date = %s ORDER BY ts LIMIT 1""", (tz_row["timezone"], d))
    planned = fetch_all(conn, f"""SELECT p.*, {ADDON_NAMES} FROM core.planned_session p
                                  WHERE date = %s AND status <> 'skipped'
                                  ORDER BY session_type = 'game' DESC, id""", (d,))
    injuries = fetch_all(conn, """SELECT i.id, i.body_part, i.side, i.status,
                                         EXISTS (SELECT 1 FROM core.injury_checkin c
                                                 WHERE c.injury_id = i.id AND c.date = %s) AS checked_in
                                  FROM core.injury i WHERE i.status <> 'resolved'""", (d,))
    pending = fetch_one(conn, """SELECT (SELECT count(*) FROM analytics.rule_parameter_history WHERE approved IS NULL)
                                      + (SELECT count(*) FROM analytics.rule_status_change WHERE approved IS NULL)
                                      + (SELECT count(*) FROM analytics.target_proposal WHERE approved IS NULL) AS n""")
    # Steps carry no run id, but a step appears once per run: the latest run is everything after
    # the newest second-to-last occurrence of any step. (A time window merged a failed run with a
    # good one minutes later and kept reporting the old failure.)
    last_run = fetch_one(conn, """
        WITH l AS (SELECT job FROM analytics.pipeline_run ORDER BY id DESC LIMIT 1),
             r AS (SELECT p.*, row_number() OVER (PARTITION BY p.step ORDER BY p.id DESC) AS k
                   FROM analytics.pipeline_run p JOIN l USING (job)),
             cut AS (SELECT coalesce(max(id), 0) AS id FROM r WHERE k = 2)
        SELECT r.job, min(r.started_at) AS started_at, max(r.finished_at) AS finished_at,
               bool_and(coalesce(r.status, 'ok') = 'ok') AS ok,
               string_agg(r.step, ', ') FILTER (WHERE r.status = 'failed') AS failed_steps
        FROM r, cut
        WHERE r.id > cut.id
        GROUP BY r.job""")
    return to_jsonable({
        "date": d,
        "recommendation": _recommendation(conn, rec),
        "status": status,
        "week_plan": week,
        "journal": fetch_one(conn, "SELECT * FROM core.journal WHERE date = %s", (d,)),
        "weight": weight,
        "food": {**(food or {}), "complete": bool(food_status and food_status["complete"]),
                 "yesterday_complete": bool(yesterday_status and yesterday_status["complete"])},
        "planned": planned,
        "injuries": injuries,
        "pending_proposals": pending["n"] if pending else 0,
        "goals": goals_summary(conn, d),
        "last_run": last_run,
    })


@router.get("/recommendations")
def recommendations(limit: int = 30, kind: Literal["daily", "weekly"] = "daily",
                    conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    recs = fetch_all(conn, """SELECT * FROM analytics.recommendation WHERE kind = %s
                              ORDER BY date DESC LIMIT %s""", (kind, limit))
    return to_jsonable([_recommendation(conn, r) for r in recs])


class RatingIn(BaseModel):
    rating: int = Field(ge=1, le=5)


@router.put("/recommendations/{rec_id}/rating")
def rate(rec_id: int, body: RatingIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    if not execute(conn, "UPDATE analytics.recommendation SET rating = %s WHERE id = %s", (body.rating, rec_id)):
        raise not_found()
    return {"ok": True}


class NoteIn(BaseModel):
    user_note: str | None = None


@router.put("/actions/{action_id}/note")
def action_note(action_id: int, body: NoteIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    execute(conn, "UPDATE analytics.recommendation_action SET user_note = %s WHERE id = %s",
            (body.user_note, action_id))
    return {"ok": True}


# ------------------------------------------------------------------ approvals and rules
@router.get("/proposals")
def proposals(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    return to_jsonable({
        "parameters": pending_parameter_proposals(conn),
        "targets": pending_target_proposals(conn),
        "statuses": fetch_all(conn, """SELECT c.*, r.description, r.evidence_level FROM analytics.rule_status_change c
                                       JOIN analytics.rule r USING (rule_id) WHERE c.approved IS NULL
                                       ORDER BY c.changed_at DESC"""),
        "history": fetch_all(conn, """SELECT 'parameter' AS kind, rule_id, name, old_value::text AS old,
                                             new_value::text AS new, approved, proposed_by, reason, changed_at
                                      FROM analytics.rule_parameter_history WHERE approved IS NOT NULL
                                      UNION ALL
                                      SELECT 'status', rule_id, NULL, old_status, new_status, approved, proposed_by,
                                             reason, changed_at
                                      FROM analytics.rule_status_change WHERE approved IS NOT NULL
                                      ORDER BY changed_at DESC LIMIT 30"""),
    })


class DecisionIn(BaseModel):
    approve: bool


@router.post("/proposals/parameter/{proposal_id}")
def decide_param(proposal_id: int, body: DecisionIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    try:
        decide_parameter(conn, proposal_id, body.approve)
    except ValueError as exc:
        raise bad_request(str(exc)) from exc
    return {"ok": True}


@router.post("/proposals/target/{proposal_id}")
def decide_nutrient_target(proposal_id: int, body: DecisionIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    try:
        decide_target(conn, proposal_id, body.approve, local_date(conn))
    except ValueError as exc:
        raise bad_request(str(exc)) from exc
    return {"ok": True}


@router.post("/proposals/status/{proposal_id}")
def decide_rule_status(proposal_id: int, body: DecisionIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    try:
        decide_status(conn, proposal_id, body.approve)
    except ValueError as exc:
        raise bad_request(str(exc)) from exc
    return {"ok": True}


@router.get("/shadow-log")
def shadow_log(weeks: int = 4, conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    """Section 13: where the old and new logic disagreed, week by week."""
    return to_jsonable(fetch_all(conn, """SELECT * FROM analytics.shadow_log
                                          WHERE week_start >= (SELECT max(week_start) FROM analytics.shadow_log) - %s * 7
                                          ORDER BY week_start DESC, component""", (max(weeks - 1, 0),)))


@router.get("/advice-grades")
def advice_grades(conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    """G5: what following each rule's advice did on comparable days, with the raw comparison beside it."""
    from healthtracker.recommend.fair import latest_grades

    return to_jsonable(sorted(latest_grades(conn, local_date(conn)).values(), key=lambda r: r["rule_id"]))


@router.get("/rules")
def rules(conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    rows = fetch_all(conn, """SELECT r.*, p.n_actions, p.followed_rate, p.avg_outcome_when_followed,
                                     p.avg_outcome_when_not
                              FROM analytics.rule r LEFT JOIN analytics.v_rule_performance p USING (rule_id)
                              ORDER BY r.domain, r.rule_id""")
    params = fetch_all(conn, "SELECT * FROM analytics.rule_parameter ORDER BY rule_id, name")
    from healthtracker.components import schedule

    try:  # section 14: when each shadow part is due; never worth breaking the rules list over
        with conn.transaction():
            sched = {s["code"]: s for s in schedule(conn, local_date(conn))}
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("component schedule failed")
        sched = {}
    for r in rows:
        r["parameters"] = [p for p in params if p["rule_id"] == r["rule_id"]]
        s = sched.get(r["rule_id"])
        r["schedule"] = ({k: s[k] for k in ("planned_on", "note", "due", "evidence", "gate_met")} if s else None)
    return to_jsonable(rows)


class StatusIn(BaseModel):
    status: Literal["shadow", "active", "retired"]


@router.put("/rules/{rule_id}/status")
def put_rule_status(rule_id: str, body: StatusIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    try:
        set_status(conn, rule_id, body.status)
    except ValueError as exc:
        raise (not_found if "unknown" in str(exc) else bad_request)(str(exc)) from exc
    return {"ok": True}


class ParamIn(BaseModel):
    value: float


@router.put("/rules/{rule_id}/parameters/{name}")
def put_param(rule_id: str, name: str, body: ParamIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    p = fetch_one(conn, "SELECT * FROM analytics.rule_parameter WHERE rule_id = %s AND name = %s", (rule_id, name))
    if not p:
        raise not_found("unknown parameter")
    if (p["min_allowed"] is not None and body.value < p["min_allowed"]) or \
            (p["max_allowed"] is not None and body.value > p["max_allowed"]):
        raise bad_request(f"value must be within [{p['min_allowed']}, {p['max_allowed']}]")
    set_parameter(conn, rule_id, name, body.value, "manual change in settings")
    return {"ok": True}


# ------------------------------------------------------------------ insights and experiments
@router.get("/hypotheses")
def hypotheses(conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    rows = fetch_all(conn, """SELECT h.*, i.status AS insight_status, i.summary, i.effect_size, i.ci_low, i.ci_high,
                                     i.p_adjusted, i.n_exposed, i.n_unexposed, i.replicated, i.computed_at,
                                     i.confidence, i.probability, i.what_would_change, i.shown,
                                     i.record->>'text' AS claim
                              FROM analytics.hypothesis h
                              LEFT JOIN LATERAL (SELECT * FROM analytics.insight x WHERE x.hypothesis_id = h.id
                                                 ORDER BY computed_at DESC LIMIT 1) i ON true
                              ORDER BY i.status = 'supported' DESC NULLS LAST, i.p_adjusted NULLS LAST, h.id""")
    for r in rows:
        try:
            protocol_for(r["exposure"], r["outcome"], r["lag_days"])
            r["can_experiment"] = True
        except ValueError:
            r["can_experiment"] = False
    return to_jsonable(rows)


@router.get("/experiments")
def experiments(conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    return to_jsonable(fetch_all(conn, """SELECT e.*, h.exposure, h.outcome FROM analytics.experiment e
                                          LEFT JOIN analytics.hypothesis h ON h.id = e.hypothesis_id
                                          ORDER BY e.start_date DESC"""))


class ExperimentIn(BaseModel):
    hypothesis_id: int
    start_date: date | None = None
    days: int = Field(14, ge=14, le=56)


@router.post("/experiments")
def start_experiment(body: ExperimentIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    running = fetch_one(conn, "SELECT 1 FROM analytics.experiment WHERE status IN ('planned','running')")
    if running:
        raise bad_request("finish or abandon the current experiment first (one at a time keeps results clean)")
    try:
        eid = create_experiment(conn, body.hypothesis_id, body.start_date or local_date(conn) + timedelta(days=1),
                                body.days)
    except ValueError as exc:
        raise bad_request(str(exc)) from exc
    return {"id": eid}


@router.get("/insights/week")
def week_insights(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """C3: this week's ranked insights (at most three), once the ranking is live."""
    from healthtracker.components import component_status, is_live

    live = is_live(component_status(conn), "COMP_INSIGHT_RANKING")
    rows = fetch_all(conn, """SELECT week_start, key, kind, text, rating FROM analytics.weekly_insight WHERE shown
                              AND week_start = (SELECT max(week_start) FROM analytics.weekly_insight)
                              ORDER BY score DESC""") if live else []
    # Section 13's target: at least half of the rated insights "new to me".
    rated = fetch_one(conn, """SELECT count(*) FILTER (WHERE rating = 'new') AS new, count(rating) AS rated
                               FROM analytics.weekly_insight WHERE shown""")
    return to_jsonable({"live": live, "insights": rows,
                        "ratings": {"new": int(rated["new"]), "rated": int(rated["rated"]), "target_share": 0.5}})


class InsightRatingIn(BaseModel):
    rating: Literal["new", "knew"]


@router.put("/insights/week/{week_start}/{key}/rating")
def rate_insight(week_start: date, key: str, body: InsightRatingIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Section 13: "new to me" or "knew it"; the target is at least half new."""
    n = execute(conn, "UPDATE analytics.weekly_insight SET rating = %s WHERE week_start = %s AND key = %s",
                (body.rating, week_start, key))
    if not n:
        raise not_found()
    return {"ok": True}


@router.get("/experiments/next")
def suggested_experiment(conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """B7: the block design expected to teach the most now (None if one is already running)."""
    from healthtracker.stats.designs import DESIGNS, next_experiment

    running = fetch_one(conn, "SELECT 1 FROM analytics.experiment WHERE status IN ('planned','running')")
    nxt = None if running else next_experiment(conn, local_date(conn))
    if nxt:
        des = DESIGNS[nxt["code"]]
        nxt["conditions"] = {k: v["label"] for k, v in des["conditions"].items()}
        nxt["outcomes"] = [o for o, _ in des["outcomes"]]
    return to_jsonable({"suggestion": nxt})


class DesignIn(BaseModel):
    design: str
    start_date: date | None = None


@router.post("/experiments/design")
def start_block_experiment(body: DesignIn, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    from healthtracker.stats.designs import DESIGNS, create_block_experiment

    if body.design not in DESIGNS:
        raise not_found("unknown design")
    if fetch_one(conn, "SELECT 1 FROM analytics.experiment WHERE status IN ('planned','running')"):
        raise bad_request("finish or abandon the current experiment first (one at a time keeps results clean)")
    today = local_date(conn)
    start = body.start_date or today + timedelta(days=(7 - today.weekday()) % 7 or 7)  # next Monday
    try:
        return {"id": create_block_experiment(conn, body.design, start)}
    except ValueError as exc:
        raise bad_request(str(exc)) from exc


@router.post("/experiments/{experiment_id}/abandon")
def abandon_experiment(experiment_id: int, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    execute(conn, "UPDATE analytics.experiment SET status = 'abandoned' WHERE id = %s", (experiment_id,))
    return {"ok": True}


# ------------------------------------------------------------------ pipeline
_running = threading.Lock()


class RunIn(BaseModel):
    job: Literal["nightly", "weekly"] = "nightly"
    date: Date | None = None
    skip_ingest: bool = False


@router.post("/pipeline/run")
def run_pipeline(body: RunIn) -> dict:
    """Kick off a job in the background (e.g. after the watch syncs). One at a time."""
    from healthtracker.db import current_url, use_database
    from healthtracker.pipeline.jobs import nightly, weekly

    if not _running.acquire(blocking=False):
        raise bad_request("a job is already running")
    url = current_url()

    def work() -> None:
        try:
            use_database(url)
            if body.job == "nightly":
                nightly(body.date, skip_ingest=body.skip_ingest)
            else:
                weekly(body.date)
        finally:
            _running.release()

    threading.Thread(target=work, daemon=True).start()
    return {"started": body.job}


@router.get("/pipeline/runs")
def pipeline_runs(limit: int = 30, conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    return to_jsonable(fetch_all(conn, "SELECT * FROM analytics.pipeline_run ORDER BY id DESC LIMIT %s", (limit,)))


@router.get("/pipeline/status")
def pipeline_status() -> dict:
    return {"running": _running.locked()}
