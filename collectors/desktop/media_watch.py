#!/usr/bin/env python3
"""The idle rule's exceptions (I3): media playback and gamepad play keep a span active.

A screen that is on with no keyboard or mouse input for 5 minutes is idle. Two kinds of real use
don't touch the keyboard or mouse, so this small watcher records them into a local ActivityWatch
bucket (`healthtracker-presence_<host>`, type `healthtracker.presence`), polling every 10 s:

* media: the focused app is playing (its MPRIS player reports PlaybackStatus "Playing"), or an
  idle inhibitor is held (fullscreen video asks the desktop not to blank the screen);
* gamepad: a game window is focused and a joystick device produced events since the last poll.
  Only /dev/input/js* joystick devices are opened, read-only and non-blocking; their events are
  counted, never stored, and keyboards are never read.

aw_push.py sends these spans as presence with active_reason media or gamepad; the server counts
them as active time and keeps the reason for auditing. Standard library only (uses `gdbus`).
"""

from __future__ import annotations

import glob
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from urllib.parse import quote

POLL_S = 10
GAME_CLASSES = ("steam_app_", "steam", "lutris", "heroic", "retroarch", "gamescope", "minecraft")
JS_EVENT_INIT = 0x80


def gdbus(*args: str) -> str | None:
    try:
        r = subprocess.run(["gdbus", "call", "--session", *args], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def parse_bool(out: str | None) -> bool:
    return bool(out) and out.strip("() ,\n").startswith("true")


def parse_playback(out: str | None) -> str | None:
    m = re.search(r"'(Playing|Paused|Stopped)'", out or "")
    return m.group(1) if m else None


def idle_inhibited() -> bool:
    gnome = gdbus("--dest", "org.gnome.SessionManager", "--object-path", "/org/gnome/SessionManager",
                  "--method", "org.gnome.SessionManager.IsInhibited", "8")  # 8 = inhibit idle
    if gnome is not None:
        return parse_bool(gnome)
    kde = gdbus("--dest", "org.freedesktop.PowerManagement", "--object-path", "/org/freedesktop/PowerManagement/Inhibit",
                "--method", "org.freedesktop.PowerManagement.Inhibit.HasInhibit")
    return parse_bool(kde)


def playing_players() -> list[str]:
    names = gdbus("--dest", "org.freedesktop.DBus", "--object-path", "/org/freedesktop/DBus",
                  "--method", "org.freedesktop.DBus.ListNames") or ""
    out = []
    for name in re.findall(r"'(org\.mpris\.MediaPlayer2\.[^']+)'", names):
        status = parse_playback(gdbus("--dest", name, "--object-path", "/org/mpris/MediaPlayer2", "--method",
                                      "org.freedesktop.DBus.Properties.Get", "org.mpris.MediaPlayer2.Player",
                                      "PlaybackStatus"))
        if status == "Playing":
            out.append(name.split(".")[3].lower())  # org.mpris.MediaPlayer2.firefox.instance_1 -> firefox
    return out


def focused_plays(focused: str, players: list[str]) -> bool:
    """The focused window's own player is playing (firefox <-> firefox, org.mozilla.firefox, ...)."""
    f = focused.lower()
    return any(p and (p in f or f.split(".")[-1] in p) for p in players)


def is_game(focused: str) -> bool:
    f = focused.lower()
    return f.startswith(GAME_CLASSES) or f.endswith(".exe")


class Joysticks:
    def __init__(self) -> None:
        self.fds: dict[str, int] = {}

    def refresh(self) -> None:
        for path in glob.glob("/dev/input/js*"):
            if path not in self.fds:
                try:
                    self.fds[path] = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                except OSError:
                    continue

    def had_input(self) -> bool:
        self.refresh()
        seen = False
        for path, fd in list(self.fds.items()):
            try:
                data = os.read(fd, 8 * 256)
            except BlockingIOError:
                continue
            except OSError:  # unplugged
                os.close(fd)
                del self.fds[path]
                continue
            seen = seen or js_events_active(data)
        return seen


def js_events_active(data: bytes) -> bool:
    """struct js_event {u32 time; s16 value; u8 type; u8 number}: any event that isn't the
    synthetic initial-state burst counts as input."""
    return any(not (data[i + 6] & JS_EVENT_INIT) for i in range(0, len(data) - 7, 8))


class Aw:
    def __init__(self, base: str = "http://127.0.0.1:5600") -> None:
        self.base, host = base.rstrip("/"), socket.gethostname()
        self.bucket = f"healthtracker-presence_{host}"
        self.window_bucket = f"aw-watcher-window_{host}"
        self._req("POST", f"/api/0/buckets/{quote(self.bucket)}",
                  {"client": "healthtracker-media-watch", "type": "healthtracker.presence", "hostname": host})

    def _req(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            if exc.code == 304:  # bucket already exists
                return None
            raise

    def focused(self) -> str:
        evs = self._req("GET", f"/api/0/buckets/{quote(self.window_bucket)}/events?limit=1") or []
        return str((evs[0].get("data") or {}).get("app") or "") if evs else ""

    def beat(self, reason: str) -> None:
        self._req("POST", f"/api/0/buckets/{quote(self.bucket)}/heartbeat?pulsetime={POLL_S + 5}",
                  {"timestamp": datetime.now(UTC).isoformat(), "duration": 0, "data": {"reason": reason}})


def main() -> int:
    aw = Aw(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5600")
    js = Joysticks()
    while True:
        try:
            focused = aw.focused()
            pad = js.had_input()  # always drained, so a burst from minutes ago never counts later
            if focused and is_game(focused) and pad:
                aw.beat("gamepad")
            elif focused and (idle_inhibited() or focused_plays(focused, playing_players())):
                aw.beat("media")
        except Exception as exc:  # noqa: BLE001 - keep watching; systemd keeps the log
            print(f"media_watch: {exc}", file=sys.stderr)
        time.sleep(POLL_S)


if __name__ == "__main__":
    sys.exit(main())
