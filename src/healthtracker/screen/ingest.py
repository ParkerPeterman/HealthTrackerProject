"""I1: one batch of device events -> core screen tables, upserted on (device, uuid).

A batch is {"app_version": str, "events": [{"seq": int, "uuid": str, "type": str, ...}]}.
Each type keeps only its whitelisted fields; anything else a client sends (a title, a URL path,
notification text) is dropped before anything is stored, the raw copy included. Invalid events
are reported and still acknowledged, since resending them can never make them valid.

The reply's `acked_seq` is the highest sequence number the server has stored for the device;
a client deletes everything at or below it.
"""

from __future__ import annotations

import uuid as uuidlib
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from healthtracker.db import execute, upsert
from healthtracker.ingest.raw import store_raw
from healthtracker.screen.categories import clean_domain, load_map, resolve

MAX_SPAN = timedelta(hours=24)
FUTURE_SLACK = timedelta(minutes=10)

# type -> (table, allowed fields beyond uuid/seq/type)
TYPES: dict[str, tuple[str, tuple[str, ...]]] = {
    "screen_session": ("core.screen_session", ("app", "domain", "hint", "start_utc", "end_utc", "tz_offset_min",
                                               "source_event")),
    "presence": ("core.presence_span", ("state", "active_reason", "app", "start_utc", "end_utc", "tz_offset_min")),
    "notification": ("core.notification_event", ("package", "channel_id", "category", "posted_at", "removed_at",
                                                 "removal_reason", "screen_on_at_post", "woke_screen",
                                                 "seconds_to_pickup", "tz_offset_min")),
    "unlock": ("core.unlock_event", ("at_utc", "kind", "tz_offset_min")),
    "heartbeat": ("core.device_heartbeat", ("at_utc", "app_version", "queue_events", "oldest_unsent_h",
                                            "battery_pct", "charging")),
    "gap": ("core.device_gap", ("start_utc", "end_utc", "reason")),
}
TIME_FIELDS = {"start_utc", "end_utc", "posted_at", "removed_at", "at_utc"}
REMOVAL_REASONS = {"click", "cancel", "cancel_all", "app_cancel", "app_cancel_all", "timeout", "group_summary",
                   "group_optimization", "package_suspended", "profile_turned_off", "listener_cancel",
                   "snoozed", "channel_banned", "user_stopped", "error", "unknown", "other"}


class BadEvent(ValueError):
    pass


def _ts(v: Any, name: str) -> datetime:
    if not isinstance(v, str | int | float):
        raise BadEvent(f"{name} missing")
    try:
        t = (datetime.fromtimestamp(v / 1000, UTC) if isinstance(v, int | float)
             else datetime.fromisoformat(v.replace("Z", "+00:00")))
    except (ValueError, OverflowError) as exc:
        raise BadEvent(f"{name} is not a time") from exc
    if t.tzinfo is None:
        raise BadEvent(f"{name} needs a UTC offset")
    if t > datetime.now(UTC) + FUTURE_SLACK:
        raise BadEvent(f"{name} is in the future")
    return t.astimezone(UTC)


def _short(v: Any, name: str, n: int = 200, required: bool = False) -> str | None:
    if v is None or v == "":
        if required:
            raise BadEvent(f"{name} missing")
        return None
    s = str(v).strip().lower()
    if len(s) > n:
        raise BadEvent(f"{name} too long")
    return s


def clean_event(ev: dict, device: dict, mapping: dict) -> tuple[str, dict]:
    """Validate one event and keep only its whitelisted fields. Returns (table, row)."""
    kind = ev.get("type")
    if kind not in TYPES:
        raise BadEvent(f"unknown type {kind!r}")
    table, fields = TYPES[kind]
    try:
        uid = uuidlib.UUID(str(ev.get("uuid")))
    except ValueError as exc:
        raise BadEvent("uuid is not a UUID") from exc
    row: dict[str, Any] = {"device_id": device["id"], "uuid": uid}
    for f in fields:
        if f not in ev or ev[f] is None:
            continue
        v = ev[f]
        if f in TIME_FIELDS:
            row[f] = _ts(v, f)
        elif f == "tz_offset_min":
            if not isinstance(v, int) or not -840 <= v <= 840:
                raise BadEvent("tz_offset_min out of range")
            row[f] = v
        elif f in ("screen_on_at_post", "woke_screen", "charging"):
            row[f] = bool(v)
        elif f in ("seconds_to_pickup", "queue_events", "battery_pct"):
            if not isinstance(v, int) or v < 0:
                raise BadEvent(f"{f} must be a whole number")
            row[f] = v
        elif f == "oldest_unsent_h":
            row[f] = round(float(v), 1)
        elif f == "domain":
            row[f] = clean_domain(str(v))
        elif f == "app_version":
            row[f] = str(v)[:40]
        else:
            row[f] = _short(v, f, {"app": 120, "package": 120, "channel_id": 120, "source_event": 200}.get(f, 40))
    if kind == "screen_session":
        if not row.get("app"):
            raise BadEvent("app missing")
        row["category"] = resolve(mapping, row["app"], row.get("domain"), row.get("hint"), device["kind"])
    if kind == "notification" and not row.get("package"):
        raise BadEvent("package missing")
    if kind == "notification" and row.get("removal_reason") and row["removal_reason"] not in REMOVAL_REASONS:
        row["removal_reason"] = "other"
    if kind == "presence" and row.get("state") not in ("active", "idle"):
        raise BadEvent("state must be active or idle")
    if kind == "presence" and row.get("active_reason") not in (None, "input", "media", "gamepad"):
        raise BadEvent("active_reason must be input, media, or gamepad")
    if kind == "unlock" and row.setdefault("kind", "unlock") not in ("unlock", "screen_on", "interaction"):
        raise BadEvent("kind must be unlock, screen_on, or interaction")
    if kind == "gap" and row.get("reason") not in ("off", "no_data", "collector_stopped"):
        raise BadEvent("reason must be off, no_data, or collector_stopped")
    for a, b in (("start_utc", "end_utc"), ("posted_at", "removed_at")):
        if a in fields and a not in row:
            raise BadEvent(f"{a} missing")
        if b in row and a in row:
            if row[b] < row[a]:
                raise BadEvent(f"{b} before {a}")
            if kind != "gap" and row[b] - row[a] > MAX_SPAN:
                raise BadEvent("span longer than 24 h")
    if "end_utc" in fields and "end_utc" not in row:
        raise BadEvent("end_utc missing")
    if kind in ("unlock", "heartbeat") and "at_utc" not in row:
        raise BadEvent("at_utc missing")
    return table, row


def _clean_for_raw(ev: dict) -> dict:
    """The raw copy keeps only whitelisted fields too: privacy holds in raw.ingest as well."""
    kind = ev.get("type")
    keep = {"seq", "uuid", "type", *TYPES.get(kind, ("", ()))[1]}
    out = {k: v for k, v in ev.items() if k in keep}
    if "domain" in out:
        out["domain"] = clean_domain(str(out["domain"])) if out["domain"] else None
    return out


def ingest_batch(conn: psycopg.Connection, device: dict, batch: dict, max_events: int = 5000) -> dict:
    events = batch.get("events")
    if not isinstance(events, list):
        raise BadEvent("events must be a list")
    if len(events) > max_events:
        raise BadEvent(f"at most {max_events} events per batch")
    mapping = load_map(conn)
    by_table: dict[str, list[dict]] = {}
    rejected, max_seq = [], int(device.get("last_seq") or 0)
    for ev in events:
        if not isinstance(ev, dict):
            rejected.append({"uuid": None, "reason": "not an object"})
            continue
        seq = ev.get("seq")
        if isinstance(seq, int) and seq > max_seq:
            max_seq = seq
        try:
            table, row = clean_event(ev, device, mapping)
        except BadEvent as exc:
            rejected.append({"uuid": ev.get("uuid"), "seq": seq, "reason": str(exc)})
            continue
        by_table.setdefault(table, []).append(row)
    stored = 0
    for table, rows in by_table.items():
        # a batch can carry the same event twice (an extended AW span): the last one wins
        dedup = {r["uuid"]: r for r in rows}
        for group in _by_columns(dedup.values()).values():
            stored += upsert(conn, table, group, conflict=["device_id", "uuid"])
    now = datetime.now(UTC)
    store_raw(conn, "device", "screen_batch", now.date(),
              {"device_id": device["id"], "app_version": batch.get("app_version"),
               "events": [_clean_for_raw(e) for e in events if isinstance(e, dict)]})
    execute(conn, """UPDATE core.device SET last_seen = %s, last_seq = greatest(last_seq, %s),
                     app_version = coalesce(%s, app_version) WHERE id = %s""",
            (now, max_seq, (str(batch["app_version"])[:40] if batch.get("app_version") else None), device["id"]))
    return {"acked_seq": max_seq, "stored": stored, "rejected": rejected[:50], "n_rejected": len(rejected)}


def _by_columns(rows) -> dict[tuple, list[dict]]:
    """upsert() takes its column list from the first row, so rows are grouped by their columns."""
    out: dict[tuple, list[dict]] = {}
    for r in rows:
        out.setdefault(tuple(sorted(r)), []).append(r)
    return out
