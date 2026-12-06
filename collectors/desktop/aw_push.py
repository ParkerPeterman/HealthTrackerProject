#!/usr/bin/env python3
"""Desktop/laptop screen-usage collector (I3): local ActivityWatch -> the tracker's ingest API.

Runs every 5 minutes from a systemd user timer. Standard library only, so it runs with the
system python3. Each run:

1. reads the local ActivityWatch buckets: the focused window (`currentwindow`, from awatcher),
   input presence (`afkstatus`), browser tabs (`web.tab.current`, from aw-watcher-web), and the
   media/gamepad watcher (`healthtracker.presence`, from media_watch.py);
2. re-reads the last 10 minutes before the cursor each time, because ActivityWatch extends the
   current event in place (event ids stay the same, so the server simply updates them);
3. drops window titles and URLs, keeping the window class and the browser tab's domain only;
4. appends one batch to an outbound queue on disk, then sends every queued batch in order and
   deletes a batch only once the server acknowledges its highest sequence number;
5. sends a heartbeat.

Presence becomes events too: not-afk spans are active (reason input), afk spans are idle, and
the media/gamepad watcher's spans are active with reason media or gamepad. The server (I5) takes
active time as the union of those, so the idle rule's exceptions stay auditable.

Usage: aw_push.py [--config PATH] [--state DIR] [--dry-run]
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

VERSION = "0.1.0"
NAMESPACE = uuid.UUID("6f1d7a52-6a7e-4a0f-9a55-3b0f6e1c2d11")
RESEND = timedelta(minutes=10)
FIRST_RUN_BACK = timedelta(days=2)
MAX_SPAN = timedelta(hours=24)
MAX_BATCH = 2000
GAP_MIN = timedelta(minutes=10)


def default_config() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "healthtracker" / "collector.json"


def default_state() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "healthtracker"


# ------------------------------------------------------------------ ActivityWatch
class AwClient:
    def __init__(self, base: str = "http://127.0.0.1:5600"):
        self.base = base.rstrip("/")

    def _get(self, path: str):
        with urllib.request.urlopen(self.base + path, timeout=20) as r:
            return json.loads(r.read())

    def buckets(self) -> dict[str, dict]:
        return self._get("/api/0/buckets/")

    def events(self, bucket: str, start: datetime, end: datetime) -> list[dict]:
        q = f"?start={quote(start.isoformat())}&end={quote(end.isoformat())}&limit=-1"
        return self._get(f"/api/0/buckets/{quote(bucket, safe='')}/events{q}")


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)


def span(ev: dict) -> tuple[datetime, datetime]:
    start = parse_ts(ev["timestamp"])
    end = start + timedelta(seconds=float(ev.get("duration") or 0))
    return start, min(end, start + MAX_SPAN)


def domain_of(url: str | None) -> str | None:
    if not url or not url.startswith(("http://", "https://")):
        return None
    host = (urlsplit(url).hostname or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host or None


def tz_offset(t: datetime) -> int:
    return int(t.astimezone().utcoffset().total_seconds() // 60)


def uid(*parts) -> str:
    return str(uuid.uuid5(NAMESPACE, ":".join(str(p) for p in parts)))


def iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat()


# ------------------------------------------------------------------ events -> ingest events
def window_events(bucket: str, windows: list[dict], tabs: list[dict]) -> list[dict]:
    """Focused-window spans, titles dropped. A browser window is split by the tab spans inside it
    so each piece carries its domain; every piece keeps a stable id across runs."""
    out = []
    tab_spans = [(span(t), t) for t in tabs if not (t.get("data") or {}).get("incognito")]
    for ev in windows:
        app = str((ev.get("data") or {}).get("app") or "").strip().lower()
        if not app:
            continue
        s, e = span(ev)
        if e <= s:
            continue
        base = {"type": "screen_session", "app": app[:120], "tz_offset_min": tz_offset(s)}
        pieces = []
        if tab_spans and any(b in app for b in ("firefox", "chrom", "brave", "vivaldi", "edge", "opera", "librewolf")):
            for (ts, te), t in tab_spans:
                a, b = max(s, ts), min(e, te)
                if b > a:
                    dom = domain_of((t.get("data") or {}).get("url"))
                    pieces.append((a, b, dom, f"{bucket}:{ev['id']}:tab{t['id']}"))
        if not pieces:
            out.append({**base, "uuid": uid(bucket, ev["id"]), "start_utc": iso(s), "end_utc": iso(e),
                        "source_event": f"{bucket}:{ev['id']}"[:200]})
            continue
        # time in the browser outside any (non-private) tab span still counts, without a domain;
        # each hole is keyed by its start, which stays put while the event grows
        pieces.sort()
        cursor, holes = s, []
        for a, b, _, _ in pieces:
            if a > cursor:
                holes.append((cursor, a))
            cursor = max(cursor, b)
        if e > cursor:
            holes.append((cursor, e))
        pieces += [(a, b, None, f"{bucket}:{ev['id']}:rest{a.isoformat()}") for a, b in holes]
        for a, b, dom, key in pieces:
            out.append({**base, "uuid": uid(key), "domain": dom, "start_utc": iso(a), "end_utc": iso(b),
                        "source_event": key[:200]})
    return out


def presence_events(afk_bucket: str, afk: list[dict], extra_bucket: str | None, extra: list[dict]) -> list[dict]:
    out = []
    for ev in afk:
        s, e = span(ev)
        if e <= s:
            continue
        status = (ev.get("data") or {}).get("status")
        if status not in ("afk", "not-afk"):
            continue
        active = status == "not-afk"
        out.append({"type": "presence", "uuid": uid(afk_bucket, ev["id"]), "state": "active" if active else "idle",
                    "active_reason": "input" if active else None, "start_utc": iso(s), "end_utc": iso(e),
                    "tz_offset_min": tz_offset(s)})
    for ev in extra:
        s, e = span(ev)
        reason = (ev.get("data") or {}).get("reason")
        if e <= s or reason not in ("media", "gamepad"):
            continue
        out.append({"type": "presence", "uuid": uid(extra_bucket, ev["id"]), "state": "active",
                    "active_reason": reason, "start_utc": iso(s), "end_utc": iso(e), "tz_offset_min": tz_offset(s)})
    return out


def gap_events(afk_bucket: str, afk: list[dict]) -> list[dict]:
    """Holes in the presence record (the computer off, asleep, or logged out): missing, not zero."""
    spans = sorted(span(ev) for ev in afk)
    out = []
    for (_, prev_end), (next_start, _) in zip(spans, spans[1:], strict=False):
        if next_start - prev_end >= GAP_MIN:
            out.append({"type": "gap", "uuid": uid(afk_bucket, "gap", prev_end.isoformat()), "reason": "off",
                        "start_utc": iso(prev_end), "end_utc": iso(next_start)})
    return out


def find_buckets(buckets: dict[str, dict]) -> dict[str, list[str]]:
    by: dict[str, list[str]] = {"currentwindow": [], "afkstatus": [], "web.tab.current": [], "healthtracker.presence": []}
    host = socket.gethostname()
    for bid, meta in buckets.items():
        kind = meta.get("type")
        if kind in by and (meta.get("hostname") in (None, host, "unknown") or kind == "web.tab.current"):
            by[kind].append(bid)
    return by


# ------------------------------------------------------------------ state, queue, sending
class Pusher:
    def __init__(self, config: dict, state_dir: Path, aw: AwClient, post=None, now=None):
        self.cfg, self.dir, self.aw = config, state_dir, aw
        self.queue = state_dir / "queue"
        self.queue.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_file = state_dir / "state.json"
        self.state = json.loads(self.state_file.read_text()) if self.state_file.exists() else {"seq": 0, "cursor": None}
        self.post = post or self._post
        self.now = now or (lambda: datetime.now(UTC))

    def save(self) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        tmp.replace(self.state_file)

    def collect(self) -> list[dict]:
        now = self.now()
        cursor = parse_ts(self.state["cursor"]) if self.state.get("cursor") else now - FIRST_RUN_BACK
        start = cursor - RESEND
        b = find_buckets(self.aw.buckets())
        tabs = [ev for bid in b["web.tab.current"] for ev in self.aw.events(bid, start, now)]
        events: list[dict] = []
        for bid in b["currentwindow"]:
            events += window_events(bid, self.aw.events(bid, start, now), tabs)
        extra_bid = (b["healthtracker.presence"] or [None])[0]
        extra = self.aw.events(extra_bid, start, now) if extra_bid else []
        for bid in b["afkstatus"]:
            afk = self.aw.events(bid, start, now)
            events += presence_events(bid, afk, extra_bid, extra)
            events += gap_events(bid, afk)
            extra = []  # only once
        self.state["cursor"] = now.isoformat()
        return events

    def enqueue(self, events: list[dict]) -> int:
        n = 0
        for i in range(0, len(events), MAX_BATCH):
            chunk = events[i:i + MAX_BATCH]
            for ev in chunk:
                self.state["seq"] += 1
                ev["seq"] = self.state["seq"]
            path = self.queue / f"{self.state['seq']:012d}.json.gz"
            path.write_bytes(gzip.compress(json.dumps({"app_version": VERSION, "events": chunk}).encode()))
            os.chmod(path, 0o600)
            n += len(chunk)
        self.save()  # the cursor moves only once the events are safely on disk
        return n

    def heartbeat(self) -> dict:
        files = sorted(self.queue.glob("*.json.gz"))
        oldest = (time.time() - files[0].stat().st_mtime) / 3600 if files else 0.0
        self.state["seq"] += 1
        self.save()
        return {"type": "heartbeat", "seq": self.state["seq"], "uuid": str(uuid.uuid4()), "at_utc": iso(self.now()),
                "app_version": VERSION, "queue_events": len(files), "oldest_unsent_h": round(oldest, 1)}

    def _post(self, body: bytes) -> dict:
        req = urllib.request.Request(self.cfg["api_url"].rstrip("/") + "/api/ingest/screen", data=body, method="POST",
                                     headers={"Authorization": f"Bearer {self.cfg['token']}",
                                              "Content-Type": "application/json", "Content-Encoding": "gzip",
                                              "User-Agent": f"healthtracker-desktop/{VERSION}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())

    def flush(self) -> int:
        """Send queued batches oldest first; delete each once the server acknowledges it."""
        sent = 0
        for path in sorted(self.queue.glob("*.json.gz")):
            top = int(path.name.split(".")[0])
            reply = self.post(path.read_bytes())
            if int(reply.get("acked_seq", 0)) >= top:
                path.unlink()
                sent += 1
            else:
                break
        return sent

    def run(self, dry_run: bool = False) -> dict:
        events = self.collect()
        if dry_run:
            return {"events": len(events), "sample": events[:3]}
        queued = self.enqueue(events)
        sent, error = 0, None
        try:
            sent = self.flush()
            hb = self.heartbeat()
            self.post(gzip.compress(json.dumps({"app_version": VERSION, "events": [hb]}).encode()))
        except (urllib.error.URLError, OSError, ValueError) as exc:  # offline: the queue keeps everything
            error = str(exc)
        return {"queued": queued, "batches_sent": sent, "error": error}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", type=Path, default=default_config())
    ap.add_argument("--state", type=Path, default=default_state())
    ap.add_argument("--aw", default="http://127.0.0.1:5600")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    cfg = json.loads(a.config.read_text())
    out = Pusher(cfg, a.state, AwClient(a.aw)).run(dry_run=a.dry_run)
    print(json.dumps(out, default=str))
    return 0 if not out.get("error") else 75  # EX_TEMPFAIL: the timer simply tries again


if __name__ == "__main__":
    sys.exit(main())
