"""I7: the notification event study finds a planted rise, refuses pre-trends and small samples,
and keeps messaging apps at category level."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from healthtracker.stats import notification_stress as ns

DAY0 = 1_780_000_000.0 - (1_780_000_000.0 % 86400)  # a UTC midnight


def synthetic(rng, events: dict[tuple, list[float]], bump: dict[tuple, float], days: int = 40):
    """3-minute stress with noise; events of some groups add a bump for 10 minutes after."""
    t = np.arange(DAY0, DAY0 + days * 86400, 180.0)
    v = 30 + rng.normal(0, 4, len(t))
    for key, times in events.items():
        for x in times:
            v[(t >= x) & (t < x + 600)] += bump.get(key, 0.0)
    ctx = {"stress": ns.Series(t, v), "spans": np.empty((0, 2)), "steps": pd.DataFrame(), "intake": pd.DataFrame(),
           "note_times": np.sort(np.concatenate([np.array(x) for x in events.values()]))}
    return ctx


def times(rng, n, days=40):
    d = rng.integers(0, days, n)
    return list(DAY0 + d * 86400 + 8 * 3600 + rng.uniform(0, 13 * 3600, n))


def run(ctx, events, min_n=30):
    mapping = {("package", "com.example.chat"): "work", ("package", "com.example.shop"): "shopping",
               ("package", "com.whatsapp"): "messaging_people"}
    evs = [{"package": pkg, "channel_id": ch, "t": x} for (pkg, ch), ts in events.items() for x in ts]
    p = {"min_notification_events": min_n, "permutations": 100}
    from datetime import UTC
    return {(r["package"], r["channel_id"]): r for r in ns.study(ctx, evs, "notification", mapping, {}, UTC, p, date(2026, 6, 1))}


def test_planted_rise_is_found_and_others_are_not():
    rng = np.random.default_rng(1)
    ev = {("com.example.chat", "mentions"): times(rng, 150), ("com.example.shop", "promo"): times(rng, 200),
          ("com.whatsapp", "individual"): times(rng, 200)}
    out = run(synthetic(rng, ev, {("com.example.chat", "mentions"): 6.0}), ev)
    hit = out[("com.example.chat", "mentions")]
    assert hit["status"] == "effect" and 2.5 < hit["estimate"] < 6 and "higher stress" in hit["text"]
    assert out[("com.example.shop", "promo")]["status"] != "effect"
    assert ("messaging_people", "") in out and ("com.whatsapp", "individual") not in out  # category only


def test_small_samples_stay_too_early():
    rng = np.random.default_rng(2)
    ev = {("com.example.chat", "mentions"): times(rng, 12), ("com.example.shop", "promo"): times(rng, 200)}
    out = run(synthetic(rng, ev, {("com.example.chat", "mentions"): 6.0}), ev)
    assert out[("com.example.chat", "mentions")]["status"] == "too_early"
    assert "too early" in out[("com.example.chat", "mentions")]["text"]


def test_a_rise_that_started_before_is_a_pre_trend():
    rng = np.random.default_rng(3)
    ev = {("com.example.chat", "mentions"): times(rng, 150), ("com.example.shop", "promo"): times(rng, 200)}
    ctx = synthetic(rng, ev, {})
    t, v = ctx["stress"].t, ctx["stress"].v.copy()
    for x in ev[("com.example.chat", "mentions")]:  # stress climbing for half an hour before, and on after
        sel = (t >= x - 1800) & (t < x + 900)
        v[sel] += (t[sel] - (x - 1800)) / 2700 * 8
    ctx["stress"] = ns.Series(t, v)
    out = run(ctx, ev)
    assert out[("com.example.chat", "mentions")]["status"] == "pre_trend"


def test_demo_plant_recovered(tx, seeded):
    from healthtracker.db import fetch_all

    rows = {(r["package"], r["channel_id"]): r for r in fetch_all(tx, """
        SELECT * FROM analytics.notification_stress_effect WHERE kind = 'notification'
        AND computed_on = (SELECT max(computed_on) FROM analytics.notification_stress_effect)""")}
    plant = rows[("com.example.teamchat", "mentions")]
    assert plant["status"] == "effect" and float(plant["estimate"]) > 1.5
    assert rows[("com.example.shop", "promotions")]["status"] != "effect"  # noisy but harmless
    assert all(r["status"] != "effect" for k, r in rows.items() if k != ("com.example.teamchat", "mentions"))
