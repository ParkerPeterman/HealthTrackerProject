"""I8: the ladder (smallest change first, messaging never silenced, uninstall last), the demo's
suggestions, and the block experiment a suggestion starts."""

from __future__ import annotations

import json
from datetime import date, timedelta

from healthtracker.screen import advice


def _tried(tx, pkg, ch, step):
    from healthtracker.db import insert

    insert(tx, "analytics.experiment", {"design": "test", "start_date": date(2026, 1, 1), "end_date": date(2026, 1, 14),
                                        "status": "done", "design_code": f"screen_{step}",
                                        "protocol": json.dumps({"kind": "screen", "package": pkg, "channel": ch, "step": step})})


def test_ladder(tx, seeded):
    assert advice.next_step(tx, "com.example.app", "alerts") == "mute"
    _tried(tx, "com.example.app", "alerts", "mute")
    assert advice.next_step(tx, "com.example.app", "alerts") == "batch"
    _tried(tx, "com.example.app", "alerts", "batch")
    _tried(tx, "com.example.app", "alerts", "dnd")
    assert advice.next_step(tx, "com.example.app", "alerts") == "uninstall"  # only after mute and batch
    assert advice.next_step(tx, "messaging_people", "") == "batch"           # never silenced
    _tried(tx, "messaging_people", "", "batch")
    assert advice.next_step(tx, "messaging_people", "") is None


def test_demo_suggestions_and_experiment(tx, seeded):
    from healthtracker.db import execute, fetch_all, fetch_one
    from healthtracker.recommend.metrics import MetricResolver

    advice.build_candidates(tx, seeded["end"])
    rows = fetch_all(tx, "SELECT * FROM analytics.screen_advice WHERE computed_on = %s ORDER BY rank", (seeded["end"],))
    ids = [r["id"] for r in rows]
    assert "mute:com.example.teamchat|mentions" in ids            # the planted stress effect
    assert "mute:com.example.shop|promotions" in ids              # noisy, no stress evidence
    assert ids.index("mute:com.example.teamchat|mentions") < ids.index("mute:com.example.shop|promotions")
    assert not any(r["package"] == "messaging_people" and r["step"] != "batch" for r in rows)
    assert advice.visible_candidates(tx) == []                    # shadow: nothing shown
    execute(tx, "UPDATE analytics.rule SET status = 'active' WHERE rule_id = 'COMP_SCREEN_ADVICE'")
    assert advice.visible_candidates(tx)
    exp_id = advice.start_experiment(tx, "mute:com.example.teamchat|mentions", seeded["end"], seed=1)
    exp = fetch_one(tx, "SELECT * FROM analytics.experiment WHERE id = %s", (exp_id,))
    assert exp["start_date"].weekday() == 0 and exp["protocol"]["conditions"]["A"]["metric"] == "notifications:com.example.teamchat|mentions"
    assert set(exp["assignment"].values()) == {"A", "B"}
    r = MetricResolver(tx)
    day = seeded["end"] - timedelta(days=2)
    assert r.value("notifications:com.example.teamchat|mentions", day) is not None
    assert r.value("app_opens:com.whatsapp", day) is not None
