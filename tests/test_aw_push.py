"""I3: the desktop collector's conversion of ActivityWatch events (no network)."""

from __future__ import annotations

import gzip
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "collectors" / "desktop"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


aw_push = load("aw_push")
media = load("media_watch")
T0 = datetime(2026, 6, 1, 14, tzinfo=UTC)


def ev(i, minute, dur_min, **data):
    return {"id": i, "timestamp": (T0 + timedelta(minutes=minute)).isoformat(), "duration": dur_min * 60, "data": data}


def test_titles_and_urls_never_leave():
    windows = [ev(1, 0, 30, app="Code", title="secret.py"), ev(2, 30, 40, app="firefox", title="Bank - account 123")]
    tabs = [ev(7, 30, 25, url="https://www.youtube.com/watch?v=abc", title="Some video", incognito=False),
            ev(8, 55, 15, url="https://bank.example.com/acct/1", title="Bank", incognito=True)]
    out = aw_push.window_events("win", windows, tabs)
    text = json.dumps(out)
    assert "secret" not in text and "Bank" not in text and "watch" not in text and "bank.example" not in text
    fx = sorted((e for e in out if e["app"] == "firefox"), key=lambda e: e["start_utc"])
    assert [e.get("domain") for e in fx] == ["youtube.com", None]  # the private tab's time stays, without a domain
    assert sum((datetime.fromisoformat(e["end_utc"]) - datetime.fromisoformat(e["start_utc"])).seconds
               for e in fx) == 40 * 60


def test_ids_are_stable_as_an_event_grows():
    a = aw_push.window_events("win", [ev(1, 0, 5, app="code")], [])
    b = aw_push.window_events("win", [ev(1, 0, 9, app="code")], [])
    assert a[0]["uuid"] == b[0]["uuid"] and a[0]["end_utc"] != b[0]["end_utc"]


def test_presence_keeps_the_reason_and_gaps_are_missing():
    afk = [ev(1, 0, 40, status="not-afk"), ev(2, 40, 20, status="afk"), ev(3, 90, 5, status="not-afk")]
    extra = [ev(9, 40, 18, reason="media"), ev(10, 70, 5, reason="nonsense")]
    p = aw_push.presence_events("afk", afk, "ht", extra)
    assert [(x["state"], x["active_reason"]) for x in p] == [("active", "input"), ("idle", None), ("active", "input"),
                                                             ("active", "media")]
    gaps = aw_push.gap_events("afk", afk)
    assert len(gaps) == 1 and gaps[0]["start_utc"] == (T0 + timedelta(minutes=60)).isoformat()


class FakeAw:
    def __init__(self):
        self.ev = {"w": [ev(1, 0, 30, app="code")], "a": [ev(2, 0, 30, status="not-afk")]}

    def buckets(self):
        return {"w": {"type": "currentwindow", "hostname": None}, "a": {"type": "afkstatus", "hostname": None}}

    def events(self, bucket, start, end):
        return self.ev.get(bucket, [])


def test_queue_survives_an_outage_and_is_deleted_on_ack(tmp_path):
    calls = []

    def down(body):
        raise OSError("tailnet unreachable")

    def up(body):
        batch = json.loads(gzip.decompress(body))
        calls.append(batch)
        return {"acked_seq": max(e["seq"] for e in batch["events"])}

    now = lambda: T0 + timedelta(hours=1)  # noqa: E731
    p = aw_push.Pusher({"api_url": "x", "token": "t"}, tmp_path, FakeAw(), post=down, now=now)
    out = p.run()
    assert out["error"] and len(list((tmp_path / "queue").iterdir())) == 1
    p2 = aw_push.Pusher({"api_url": "x", "token": "t"}, tmp_path, FakeAw(), post=up, now=now)
    out = p2.run()
    assert out["error"] is None and not list((tmp_path / "queue").iterdir())
    seqs = [e["seq"] for b in calls for e in b["events"]]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert any(e["type"] == "heartbeat" for b in calls for e in b["events"])


def test_media_watch_helpers():
    assert media.parse_bool("(true,)") and not media.parse_bool("(false,)") and not media.parse_bool(None)
    assert media.parse_playback("(<'Playing'>,)") == "Playing"
    assert media.focused_plays("firefox", ["firefox"]) and media.focused_plays("org.mozilla.firefox", ["firefox"])
    assert not media.focused_plays("code", ["spotify"])  # music behind other work is not screen use
    assert media.is_game("steam_app_1234") and media.is_game("game.exe") and not media.is_game("code")
    init = bytes([0, 0, 0, 0, 0, 0, 0x81, 0])   # synthetic initial state: not input
    press = bytes([0, 0, 0, 0, 1, 0, 0x01, 3])  # a button press
    assert not media.js_events_active(init) and media.js_events_active(init + press)
