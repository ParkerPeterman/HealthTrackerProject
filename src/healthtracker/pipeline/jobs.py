"""Nightly, weekly, and backfill jobs.

Nightly (runs in the morning, after the watch syncs last night's sleep):
  ingest -> core -> zones -> session features -> load -> daily_features -> baselines
  -> grade earlier actions -> rules/flags -> recommendation + actions -> LLM message
Weekly: hypotheses -> insights -> parameter tuning + rule promotion proposals
  -> experiments -> goal check (calorie/protein target proposals) -> next week's plan
Every load is an upsert on a natural key, so any step can be re-run.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from healthtracker.config import get_settings
from healthtracker.db import connect
from healthtracker.features.baselines import build_metric_status
from healthtracker.features.daily import build_daily_features
from healthtracker.features.intensity import build_intensity_weekly
from healthtracker.features.lifting import build_lift_progress, build_weekly_muscle_volume
from healthtracker.features.load import build_load
from healthtracker.features.sessions import build_session_features
from healthtracker.features.zones import raise_from_observed
from healthtracker.goals.targets import run_goal_check
from healthtracker.ingest.garmin import pull
from healthtracker.llm.phrase import phrase
from healthtracker.pipeline.runner import JobReport, finish, run_step
from healthtracker.planning.season import ensure_season
from healthtracker.profile import load_profile
from healthtracker.recommend.builder import write_recommendation
from healthtracker.recommend.grading import grade_actions
from healthtracker.recommend.metrics import MetricResolver
from healthtracker.rules.engine import run_rules
from healthtracker.stats.bayes import run_effects
from healthtracker.stats.experiments import update_experiments
from healthtracker.stats.insights import run_insights
from healthtracker.stats.promotion import run_promotion
from healthtracker.stats.ranking import run_ranking
from healthtracker.stats.screen import run_screen
from healthtracker.stats.sleep_drivers import run_sleep_drivers
from healthtracker.stats.tuning import run_tuning
from healthtracker.transform.garmin import load_all

log = logging.getLogger("healthtracker.jobs")


def local_today() -> date:
    with connect() as conn:
        tz = load_profile(conn).tz
    return datetime.now(tz).date()


def _features_step(d: date, start: date | None = None) -> int:
    with connect() as conn:
        ensure_season(conn, local_today())  # F1: defaults until I set my first game
        tz = load_profile(conn).timezone
        n = build_daily_features(conn, d, start)
        since = start or d - timedelta(days=21)
        n += build_weekly_muscle_volume(conn, tz, since)
        n += build_lift_progress(conn, tz, since)
        return n


def _baselines_step(d: date, start: date | None = None) -> int:
    with connect() as conn:
        return build_metric_status(conn, d, start)


def _zones_step() -> int:
    """Raise max HR if a recorded session held a higher, checked value (D3)."""
    with connect() as conn:
        return raise_from_observed(conn, load_profile(conn).timezone)


def _sessions_step(since: date | None) -> int:
    """Session features (A5): the window, anything new, and everything after a zones change."""
    with connect() as conn:
        return build_session_features(conn, since)


def _readiness_step(d: date) -> int:
    """G1 v1 (shadow): after the medication messages, since a flagged day lowers the score."""
    from healthtracker.features.readiness import build_readiness

    with connect() as conn:
        return build_readiness(conn, d, days=14)


def _anomaly_step(d: date, days: int = 30) -> int:
    """G4: after the rules, since the possible-illness flag is one of the explanations."""
    from healthtracker.stats.anomaly import build_anomalies

    with connect() as conn:
        return build_anomalies(conn, d, days=days)


def _fitness_step(d: date) -> int:
    from healthtracker.features.fitness import build_fitness

    with connect() as conn:
        return build_fitness(conn, d)


def _load_step(d: date) -> int:
    """One internal load scale and the daily channels (A6)."""
    with connect() as conn:
        return build_load(conn, d) + build_intensity_weekly(conn)


def _weather_step(d: date) -> int:
    """A7: Open-Meteo forecast and archive gaps (rounded points and dates only)."""
    from healthtracker.ingest.weather import pull_weather

    with connect() as conn:
        return pull_weather(conn, d)


def _long_term(conn, d: date) -> int:
    from healthtracker.features.long_term import build_health_weekly, build_long_trends

    return build_long_trends(conn, d) + build_health_weekly(conn, d)


def _session_response(conn, d: date) -> int:
    from healthtracker.features.session_response import build_session_response

    return build_session_response(conn, d)


def _tweak_screen(conn, d: date) -> int:
    from healthtracker.stats.tweaks import run_tweak_screen

    return run_tweak_screen(conn, d)


def _shadow_log(conn, d: date) -> int:
    from healthtracker.stats.shadow_log import build_shadow_log

    return build_shadow_log(conn, d)


def _advice_grading(conn, d: date) -> int:
    from healthtracker.recommend.fair import grade_advice

    return grade_advice(conn, d)


def _change_points(conn, d: date) -> int:
    from healthtracker.stats.changepoint import build_change_points

    return build_change_points(conn, d)


def _forecasts(conn, d: date) -> int:
    from healthtracker.stats.forecast import build_forecasts

    return build_forecasts(conn, d)


def _readiness_model(conn, d: date) -> int:
    from healthtracker.features.readiness_v2 import build_readiness_model

    return build_readiness_model(conn, d)


def _fitness_fatigue(conn, d: date) -> int:
    from healthtracker.features.fitness_fatigue import build_fitness_fatigue

    return build_fitness_fatigue(conn, d)


def _med_analysis(conn, d: date) -> int:
    from healthtracker.medication.analysis import run_med_analysis

    return run_med_analysis(conn, d)


def _medication_step(d: date) -> int:
    from healthtracker.medication.features import build_medication_daily

    with connect() as conn:
        return build_medication_daily(conn, d)


def _medication_messages(d: date) -> int:
    """After the recommendation and apart from it: the LLM never sees medication data."""
    from healthtracker.medication.messages import build_messages

    with connect() as conn:
        return build_messages(conn, d)


def _screen_step(start: date, end: date) -> int:
    """I5: screen-time features; the nightly run redoes the last 3 days for late uploads."""
    from healthtracker.screen.features import build_screen_features

    with connect() as conn:
        return build_screen_features(conn, start, end)


def _notification_stress(conn, d: date) -> int:
    """I7: the notification and app-open event study (shadow until COMP_SCREEN_EFFECTS)."""
    from healthtracker.stats.notification_stress import analyse

    return analyse(conn, d)


def _screen_advice(conn, d: date) -> int:
    """I8: rank notification suggestions from I7/I6 evidence (shadow until COMP_SCREEN_ADVICE)."""
    try:
        from healthtracker.screen.advice import build_candidates
    except ImportError:
        return 0
    return build_candidates(conn, d)


def _rules_and_recommendation(d: date) -> tuple[int, int]:
    with connect() as conn:
        ctx, results = run_rules(conn, d)
        flags = len(results)
        n = write_recommendation(conn, ctx, results)
    return flags, n


def nightly(d: date | None = None, skip_ingest: bool = False, use_llm: bool | None = None) -> JobReport:
    s = get_settings()
    d = d or local_today()
    report = JobReport("nightly")
    lookback = d - timedelta(days=s.garmin_lookback_days)

    if not skip_ingest:
        run_step("nightly", "ingest_garmin", lambda: pull(lookback, d), report)
        run_step("nightly", "weather", lambda: _weather_step(d), report)

    def transform() -> int:
        with connect() as conn:
            return load_all(conn, lookback - timedelta(days=1), d)

    run_step("nightly", "core", transform, report)
    run_step("nightly", "zones", _zones_step, report)
    run_step("nightly", "sessions", lambda: _sessions_step(lookback - timedelta(days=1)), report)
    run_step("nightly", "load", lambda: _load_step(d), report)
    run_step("nightly", "daily_features", lambda: _features_step(d), report)
    run_step("nightly", "baselines", lambda: _baselines_step(d), report)
    run_step("nightly", "fitness", lambda: _fitness_step(d), report)
    run_step("nightly", "medication_features", lambda: _medication_step(d), report)
    run_step("nightly", "screen_features", lambda: _screen_step(d - timedelta(days=3), d), report)

    def grade() -> int:
        from healthtracker.planning.weekly import link_planned

        with connect() as conn:
            return grade_actions(conn, d) + link_planned(conn, d - timedelta(days=7), d)

    run_step("nightly", "grade", grade, report)

    state: dict = {}

    def rules() -> int:
        state["flags"], state["rec"] = _rules_and_recommendation(d)
        return state["flags"]

    run_step("nightly", "rules", rules, report)
    run_step("nightly", "recommendation", lambda: state.get("rec", 0), report)
    run_step("nightly", "medication_messages", lambda: _medication_messages(d), report)
    run_step("nightly", "readiness", lambda: _readiness_step(d), report)
    run_step("nightly", "anomalies", lambda: _anomaly_step(d), report)  # G4 (shadow)

    def llm() -> int:
        with connect() as conn:
            return 1 if phrase(conn, d, use_llm=use_llm) else 0

    run_step("nightly", "llm_message", llm, report)
    return finish(report)


def weekly(d: date | None = None) -> JobReport:
    from healthtracker.planning.weekly import grade_week_plan, write_week_plan

    d = d or local_today()
    report = JobReport("weekly")

    def step(fn):
        def run() -> int:
            with connect() as conn:
                return fn(conn, d)
        return run

    run_step("weekly", "effects", step(run_effects), report)  # B1 (shadow), before the OLS cross-check
    run_step("weekly", "sleep_drivers", step(run_sleep_drivers), report)  # E3 (shadow)
    run_step("weekly", "screen", step(run_screen), report)  # B6 (exploratory, shadow)
    run_step("weekly", "tweak_screen", step(_tweak_screen), report)  # F2/B6: groin tweaks, exploratory
    run_step("weekly", "notification_stress", step(_notification_stress), report)  # I7 (shadow)
    run_step("weekly", "screen_advice", step(_screen_advice), report)  # I8 (shadow)
    run_step("weekly", "insights", step(run_insights), report)
    run_step("weekly", "insight_ranking", step(run_ranking), report)  # C1-C4 (shadow)
    run_step("weekly", "fitness_fatigue", step(_fitness_fatigue), report)  # D2 (shadow)
    run_step("weekly", "readiness_model", step(_readiness_model), report)  # G1 v2 (shadow)
    run_step("weekly", "session_response", step(_session_response), report)  # D5 (shadow)
    run_step("weekly", "long_term", step(_long_term), report)  # E4
    run_step("weekly", "forecasts", step(_forecasts), report)  # G2 (shown once live and better than naive)
    run_step("weekly", "change_points", step(_change_points), report)  # G3 (shadow)
    run_step("weekly", "medication_analysis", step(_med_analysis), report)  # H3, sensitive, shadow
    run_step("weekly", "parameter_tuning", step(run_tuning), report)
    run_step("weekly", "advice_grading", step(_advice_grading), report)  # G5, before promotion
    run_step("weekly", "rule_promotion", step(run_promotion), report)
    run_step("weekly", "experiments", step(update_experiments), report)
    run_step("weekly", "goal_check", step(run_goal_check), report)
    next_monday = d + timedelta(days=(7 - d.weekday()) % 7 or 7)
    run_step("weekly", "plan_grade", step(lambda conn, _d: grade_week_plan(conn, next_monday - timedelta(days=7))),
             report)
    run_step("weekly", "week_plan", step(lambda conn, _d: write_week_plan(conn, next_monday)), report)
    run_step("weekly", "shadow_log", step(_shadow_log), report)  # section 13: old vs new, for the owner
    return finish(report)


def backfill(start: date, end: date, llm_days: int = 0, weekly_every: int = 7) -> JobReport:
    """Rebuild everything for [start, end] from what is already in raw/core.

    No Garmin fetch (use `healthtracker garmin-backfill` for that). The LLM is
    used only for the last `llm_days` days; earlier days get the template.
    Weekly jobs run on each Sunday in range so insights and proposals evolve
    the way they would have live.
    """
    report = JobReport("backfill")

    def transform() -> int:
        with connect() as conn:
            return load_all(conn, None, end)

    run_step("backfill", "core", transform, report)

    def weather() -> int:
        from healthtracker.ingest.weather import load_weather

        with connect() as conn:
            return load_weather(conn)

    run_step("backfill", "weather", weather, report)
    run_step("backfill", "zones", _zones_step, report)
    run_step("backfill", "sessions", lambda: _sessions_step(start - timedelta(days=60)), report)
    run_step("backfill", "load", lambda: _load_step(end), report)

    def features() -> int:
        with connect() as conn:
            tz = load_profile(conn).timezone
            n = build_daily_features(conn, end, start=start - timedelta(days=60))
            n += build_weekly_muscle_volume(conn, tz, None)
            n += build_lift_progress(conn, tz, None)
            return n

    run_step("backfill", "daily_features", features, report)
    run_step("backfill", "baselines", lambda: _baselines_step(end, start - timedelta(days=60)), report)
    run_step("backfill", "medication_features", lambda: _medication_step(end), report)
    run_step("backfill", "screen_features", lambda: _screen_step(start, end), report)
    run_step("backfill", "fitness", lambda: _fitness_step(end), report)

    def days() -> int:
        from healthtracker.planning.weekly import grade_week_plan, write_week_plan

        total, d = 0, start
        llm_from = end - timedelta(days=llm_days - 1) if llm_days > 0 else end + timedelta(days=1)
        while d <= end:
            with connect() as conn:
                total += grade_actions(conn, d, resolver=MetricResolver(conn))
            _, n = _rules_and_recommendation(d)
            total += n + _medication_messages(d)
            with connect() as conn:
                phrase(conn, d, use_llm=d >= llm_from)
            if weekly_every and d.weekday() == 6 and (d - start).days >= 27:
                with connect() as conn:
                    run_effects(conn, d)
                    run_sleep_drivers(conn, d)
                    if d + timedelta(days=7) > end:  # exploratory: only the latest week matters
                        run_screen(conn, d)
                        _tweak_screen(conn, d)
                        try:  # I7/I8 (shadow): a failure never stops the backfill
                            with conn.transaction():
                                _notification_stress(conn, d)
                                _screen_advice(conn, d)
                        except Exception:  # noqa: BLE001
                            log.exception("screen effects failed for %s; backfill continues", d)
                    run_insights(conn, d)
                    run_ranking(conn, d)
                    _med_analysis(conn, d)
                    try:  # G1 v2 (shadow): each past day is scored by the model fitted before it
                        with conn.transaction():
                            _readiness_model(conn, d)
                    except Exception:  # noqa: BLE001
                        log.exception("readiness model failed for %s; backfill continues", d)
                    run_tuning(conn, d)
                    _advice_grading(conn, d)
                    run_promotion(conn, d)
                    _shadow_log(conn, d)
                    update_experiments(conn, d)
                    run_goal_check(conn, d)
                    grade_week_plan(conn, d - timedelta(days=6))
                    write_week_plan(conn, d + timedelta(days=1))
            d += timedelta(days=1)
        return total

    run_step("backfill", "daily_loop", days, report)

    def readiness() -> int:
        from healthtracker.features.readiness import build_readiness

        with connect() as conn:
            return build_readiness(conn, end, days=(end - start).days + 1)

    run_step("backfill", "readiness", readiness, report)

    def long_term() -> int:
        with connect() as conn:
            return _long_term(conn, end)

    run_step("backfill", "long_term", long_term, report)

    def forecasts() -> int:
        with connect() as conn:
            return _forecasts(conn, end)

    run_step("backfill", "forecasts", forecasts, report)

    def change_points() -> int:
        with connect() as conn:
            return _change_points(conn, end)

    run_step("backfill", "change_points", change_points, report)
    run_step("backfill", "anomalies", lambda: _anomaly_step(end, days=(end - start).days + 1), report)
    return report
