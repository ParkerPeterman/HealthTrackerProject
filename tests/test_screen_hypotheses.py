"""I6: screen features join the daily frame (with burn-in), and their hypotheses are estimated."""

from __future__ import annotations

from datetime import timedelta

import pandas as pd


def test_frame_has_screen_columns_with_burn_in(tx, seeded):
    from healthtracker.db import fetch_all
    from healthtracker.stats.insights import BURN_IN_DAYS, load_features_frame

    f = load_features_frame(tx, seeded["end"])
    assert "scr_after_bedtime_min" in f and "scr_social_min" in f
    for r in fetch_all(tx, "SELECT joined_on FROM core.device WHERE name LIKE 'demo-%%'"):
        start = pd.Timestamp(r["joined_on"])
        burn = f.loc[(f.index >= start) & (f.index < start + pd.Timedelta(days=BURN_IN_DAYS)), "scr_active_min"]
        assert burn.isna().all()
    later = f.loc[f.index >= pd.Timestamp(seeded["end"] - timedelta(days=20)), "scr_active_min"]
    assert later.notna().sum() > 10


def test_screen_hypotheses_are_estimated_and_pooled(tx, seeded):
    from healthtracker.db import fetch_all

    rows = fetch_all(tx, """SELECT h.exposure, h.outcome, e.family, e.n_days FROM analytics.effect_estimate e
                            JOIN analytics.hypothesis h ON h.id = e.hypothesis_id
                            WHERE e.computed_on = (SELECT max(computed_on) FROM analytics.effect_estimate)
                              AND (h.exposure LIKE 'scr\\_%%' OR h.outcome LIKE 'scr\\_%%')""")
    assert len(rows) >= 20
    assert {r["family"] for r in rows} == {"screen->sleep", "screen->day", "state->screen"}
    assert all(r["n_days"] >= 20 for r in rows)


def test_only_verified_priors(tx, seeded):
    from healthtracker.db import fetch_all

    rows = fetch_all(tx, "SELECT exposure, source FROM knowledge.effect_priors WHERE exposure LIKE 'scr\\_%%'")
    assert rows and all("Kushlev" in r["source"] or "Fitz" in r["source"] for r in rows)
