"""I4: the server-side check that the phone is still sending. Samsung's battery management can
stop a background collector; if the phone sends nothing for `phone_silent_hours` (6) while the
watch shows me awake (steps outside a sleep window), say so on Coverage and in the briefing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg

from healthtracker.db import fetch_all, fetch_one


def silent_phones(conn: psycopg.Connection, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(UTC)
    row = fetch_one(conn, """SELECT value FROM analytics.rule_parameter
                             WHERE rule_id = 'ANALYSIS_SCREENTIME' AND name = 'phone_silent_hours'""")
    hours = float(row["value"]) if row else 6.0
    out = []
    for dv in fetch_all(conn, "SELECT id, name, last_seen FROM core.device WHERE kind = 'phone' AND active"):
        last = dv["last_seen"]
        if last is None or now - last < timedelta(hours=hours):
            continue
        awake = fetch_one(conn, """SELECT coalesce(sum(st.steps), 0) AS steps FROM core.intraday_steps st
                                   WHERE st.start_utc >= %s AND st.start_utc < %s
                                     AND NOT EXISTS (SELECT 1 FROM core.sleep sl
                                                     WHERE st.start_utc >= sl.sleep_start AND st.start_utc < sl.sleep_end)""",
                           (last, now))
        if awake and awake["steps"] >= 300:
            out.append({"device": dv["name"], "last_seen": last, "silent_hours": round((now - last).total_seconds() / 3600, 1),
                        "text": f"{dv['name']} has sent nothing for {round((now - last).total_seconds() / 3600)} h "
                                "while the watch shows you awake. Open the app, and check its battery setting "
                                "is Unrestricted and it isn't in Sleeping apps."})
    return out
