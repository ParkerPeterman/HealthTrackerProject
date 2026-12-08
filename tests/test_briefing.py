"""K1-K3: observations, rule margins, the section guard, per-section fallback, and medication apart."""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import date

import pandas as pd
import pytest

from healthtracker.llm import briefing as briefing_mod
from healthtracker.llm.briefing import render_briefing, template_sentences
from healthtracker.llm.client import LLMUnavailable
from healthtracker.llm.guard import check_section
from healthtracker.medication import SENSITIVE_TABLES
from healthtracker.profile import Profile
from healthtracker.rules import catalog
from healthtracker.rules.base import Margin, RuleContext, near_miss

D = date(2026, 10, 8)


# ------------------------------------------------------------------ margins
def test_margin_distance_and_near_miss():
    m = Margin("HRV vs 30-day baseline", -0.85, "<=", -1.0, "SD")
    assert not m.met and m.distance == pytest.approx(0.15)
    met = Margin("yesterday's load vs usual", 1.3, ">=", 1.0, "SD")
    assert met.met and met.distance == 0
    assert near_miss([m.as_dict(), met.as_dict()], 0.2)
    assert not near_miss([m.as_dict(), met.as_dict()], 0.1)
    far = Margin("yesterday's load vs usual", 0.2, ">=", 1.0, "SD")
    assert not near_miss([m.as_dict(), far.as_dict()], 0.2)  # one condition far off: not close
    assert not near_miss([met.as_dict()], 0.2)                # everything met means it fired


def _ctx(today: dict, yesterday: dict) -> RuleContext:
    f = pd.DataFrame.from_dict({D: today, date(2026, 10, 7): yesterday}, orient="index")
    return RuleContext(date=D, features=f, params={}, profile=Profile(timezone="America/Chicago"))


def test_threshold_rule_reports_its_margins():
    p = {"load_z_threshold": 1.0, "hrv_z_threshold": -1.0, "easy_max_rpe": 4}
    res = catalog.recov_high_load_low_hrv(_ctx({"hrv_z_30d": -0.9, "hrv": 50}, {"load_z_28d": 1.4}), p)
    assert not res.fired
    assert [m.met for m in res.margins] == [True, False]
    assert near_miss([m.as_dict() for m in res.margins], 0.2)
    res = catalog.recov_high_load_low_hrv(_ctx({"hrv_z_30d": -1.2, "hrv": 45}, {"load_z_28d": 1.4}), p)
    assert res.fired and res.margins  # margins ride along when it fires too


# ------------------------------------------------------------------ the section guard
PAYLOAD = {
    "section": "recovery",
    "observations": [
        {"id": "rec.hrv", "text": "HRV last night was 52 ms, 0.8 SD below your 30-day baseline.",
         "values": {"hrv_ms": 52, "hrv_vs_baseline_sd": -0.8}},
        {"id": "rec.sleep", "text": "Sleep last night was 6h40 (score 70).", "values": {"sleep": "6h40", "sleep_score": 70}},
        {"id": "train.today_1", "text": "Planned today: Tempo run, 40 min at RPE 6. Purpose: increase threshold pace.",
         "values": {"minutes": 40}},
        {"id": "learn.1", "text": "After nights under 7 h, energy is 0.6 points lower (very likely).",
         "values": {"confidence": "very likely"}},
    ],
    "actions": [{"id": "act_7", "text": "Keep today easy: nothing above RPE 5 (3 short nights in a row)"}],
}
ACTIONS = [{"id": 7, "action_text": PAYLOAD["actions"][0]["text"], "target_value": 5, "target_value_high": None}]


def good() -> dict:
    return {"sentences": [
        {"text": "Your HRV was 52 ms, 0.8 SD below baseline, after 6h40 of sleep.", "refs": ["rec.hrv", "rec.sleep"]},
        {"text": "Today's tempo run is 40 min, planned to increase threshold pace.", "refs": ["train.today_1"]},
        {"text": "Keep today easy, nothing above RPE 5, after 3 short nights.", "refs": ["act_7"]},
        {"text": "After nights under 7 h, energy is 0.6 points lower (very likely).", "refs": ["learn.1"]},
    ]}


def problems(out: dict) -> str:
    return " | ".join(check_section(out, PAYLOAD, ACTIONS).problems)


def test_good_section_passes():
    assert check_section(good(), PAYLOAD, ACTIONS).passed, problems(good())


def test_every_sentence_must_cite_something_known():
    out = good()
    out["sentences"][0]["refs"] = []
    assert "cites nothing" in problems(out)
    out = good()
    out["sentences"][0]["refs"] = ["rec.made_up"]
    assert "unknown ids" in problems(out)


def test_numbers_must_come_from_what_the_sentence_cites():
    out = good()
    out["sentences"][0] = {"text": "Your HRV was 52 ms, with 40 min planned.", "refs": ["rec.hrv"]}
    assert "not in what it cites: ['40']" in problems(out)  # 40 is in another observation, not this one


def test_advice_needs_an_action():
    out = good()
    out["sentences"][0] = {"text": "Your HRV was 52 ms, so take it easy today.", "refs": ["rec.hrv"]}
    assert "gives advice" in problems(out)
    # "increase" quoted from the session's purpose is the code's word, not advice
    assert check_section(good(), PAYLOAD, ACTIONS).passed


def test_interpretation_is_rejected():
    out = good()
    out["sentences"][0] = {"text": "Your HRV was 52 ms, which may indicate fatigue.", "refs": ["rec.hrv"]}
    assert "interprets" in problems(out)


def test_actions_must_be_cited_with_their_targets():
    out = good()
    del out["sentences"][2]
    assert "act_7 is not cited" in problems(out)
    out = good()
    out["sentences"][2]["text"] = "Keep today easy after 3 short nights."
    assert "lost its target" in problems(out)


def test_confidence_words_are_kept_exactly():
    out = good()
    out["sentences"][3]["text"] = "After nights under 7 h, energy is 0.6 points lower (likely)."
    assert "confidence word 'likely'" in problems(out)
    out["sentences"][3]["text"] = "After nights under 7 h, energy is 0.6 points lower."
    assert "drops the finding's confidence word" in problems(out)


def test_banned_wording_still_applies():
    out = good()
    out["sentences"][2]["text"] = "Keep today easy, nothing above RPE 5, and skip the ibuprofen."
    assert "ibuprofen" in problems(out)


def test_templates_pass_their_own_guard():
    out = {"sentences": template_sentences(PAYLOAD)}
    assert check_section(out, PAYLOAD, ACTIONS).passed, problems(out)


# ------------------------------------------------------------------ with the database
@contextmanager
def recording(conn, seen: list[str]):
    """Record every SQL statement run through `conn`'s cursors."""
    import psycopg

    class Spy(psycopg.Cursor):
        def execute(self, query, *args, **kwargs):
            seen.append(str(query))
            return super().execute(query, *args, **kwargs)

    real = conn.cursor_factory
    conn.cursor_factory = Spy
    try:
        yield
    finally:
        conn.cursor_factory = real


def _last_rec(tx, seeded) -> dict:
    from healthtracker.db import fetch_one

    return fetch_one(tx, "SELECT * FROM analytics.recommendation WHERE date = %s AND kind = 'daily'", (seeded["end"],))


def test_observations_never_touch_medication(tx, seeded):
    from healthtracker.recommend.observations import build_observations
    from healthtracker.units import Display

    rec = _last_rec(tx, seeded)
    seen: list[str] = []
    with recording(tx, seen):
        obs = build_observations(tx, rec["date"], rec["input_snapshot"], Display("imperial"),
                                 rec["decisions"]["history_days"])
    assert seen and obs
    text = " ".join(seen).lower()
    for table in SENSITIVE_TABLES:
        assert table.split(".")[1] not in text, f"{table} was read while building the briefing"
    assert not re.search(r"medication|medicine|dose", " ".join(o.text.lower() for o in obs))
    assert {o.section for o in obs} >= {"recovery", "training", "nutrition"}


def test_quiet_day_still_gets_a_full_template_briefing(tx, seeded):
    from healthtracker.db import fetch_all
    from healthtracker.llm.phrase import phrase

    text = phrase(tx, seeded["end"], use_llm=False)
    assert "**Recovery**" in text and "**Training**" in text and "No flags today" not in text
    rows = fetch_all(tx, """SELECT section, source, shown FROM analytics.briefing_section b
                            JOIN analytics.recommendation r ON r.id = b.recommendation_id WHERE r.date = %s""",
                     (seeded["end"],))
    assert {r["section"] for r in rows} >= {"recovery", "training", "nutrition"}
    assert all(r["source"] == "template" and r["shown"] for r in rows)  # COMP_BRIEFING starts live


def test_one_failing_section_falls_back_alone(tx, seeded, monkeypatch):
    from healthtracker.db import fetch_all
    from healthtracker.llm.phrase import phrase

    def fake_chat(system, user, schema, temperature=0.2):
        import json

        p = json.loads(user)
        if p["section"] == "training":
            return {"sentences": [{"text": "You trained 999 minutes yesterday.", "refs": [p["observations"][0]["id"]]}]}
        return {"sentences": template_sentences(p)}

    monkeypatch.setattr(briefing_mod, "chat_json", fake_chat)
    phrase(tx, seeded["end"], use_llm=True)
    src = {r["section"]: r["source"] for r in fetch_all(tx, """
        SELECT section, source FROM analytics.briefing_section b JOIN analytics.recommendation r
        ON r.id = b.recommendation_id WHERE r.date = %s""", (seeded["end"],))}
    assert src["training"] == "template_fallback"
    assert {v for k, v in src.items() if k != "training"} == {"llm"}


def test_llm_outage_gives_a_full_briefing(tx, seeded, monkeypatch):
    from healthtracker.api.routes.coach import briefing_sections
    from healthtracker.llm.phrase import phrase

    def down(*a, **kw):
        raise LLMUnavailable("connection refused")

    monkeypatch.setattr(briefing_mod, "chat_json", down)
    text = phrase(tx, seeded["end"], use_llm=True)
    rec = _last_rec(tx, seeded)
    assert rec["output_check"] == "failed_fallback_used" and "**Nutrition**" in text
    secs = briefing_sections(tx, rec["id"])
    assert secs and all(s["source"] == "template_fallback" for s in secs)
    first = secs[0]["sentences"][0]
    assert first["basis"] and first["basis"][0]["text"] == first["text"]  # each sentence opens to its numbers


def test_brief_setting_keeps_the_old_message(tx, seeded):
    from healthtracker.db import execute
    from healthtracker.llm.phrase import phrase

    execute(tx, "UPDATE analytics.rule_parameter SET value = 0 WHERE rule_id = 'ANALYSIS_BRIEFING' AND name = 'detailed'")
    text = phrase(tx, seeded["end"], use_llm=False)
    assert "**Training & recovery**" in text


def test_render_orders_sections():
    secs = {"nutrition": {"section": "nutrition", "position": 1, "sentences": [{"text": "B."}]},
            "recovery": {"section": "recovery", "position": 0, "sentences": [{"text": "A."}]}}
    assert render_briefing(secs).index("Recovery") < render_briefing(secs).index("Nutrition")
