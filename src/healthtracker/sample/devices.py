"""Demo: a phone and a desktop with screen-time events (I10), on their own random stream
(seed + 606), so nothing planted earlier moves.

Plants (each recoverable by the analysis that should find it):
* a work chat's `mentions` notifications raise Garmin stress by about 4 for about 10 minutes
  (handed to the intraday stress generator as bumps; I7 should find it, other apps not);
* phone use after the intended bedtime costs about 2 sleep-score points that night (the night's
  sleep payload is re-stored with the lower score; I6 should find it);
* a shopping app's `promotions` channel is noisy and harmless: many notifications, tapped about
  3% of the time, often waking the screen, no stress effect (I8's no-stress-evidence path).

The app list is synthetic: well-known public apps plus `com.example.*` stand-ins, nobody's real list.
"""

from __future__ import annotations

import copy
import uuid as uuidlib
from datetime import UTC, date, datetime, timedelta

import numpy as np
import psycopg

from healthtracker.db import execute, fetch_all, insert, upsert
from healthtracker.ingest.raw import store_raw
from healthtracker.sample.generator import TZ, local
from healthtracker.screen.categories import load_map, resolve
from healthtracker.screen.devices import hash_token

PLANT_APP, PLANT_CHANNEL, PLANT_STRESS, PLANT_MIN = "com.example.teamchat", "mentions", 4.0, 10
NOISY_APP, NOISY_CHANNEL = "com.example.shop", "promotions"
LATE_COST = 2  # sleep-score points after >= 20 min of phone use past the intended bedtime
BEDTIME_H = 23.0

PHONE_APPS = [  # package, weight, mean minutes
    ("com.whatsapp", 0.18, 2.5), ("com.instagram.android", 0.16, 4.0), ("com.google.android.youtube", 0.12, 7.0),
    ("com.android.chrome", 0.12, 3.5), ("com.google.android.gm", 0.08, 1.5), ("com.spotify.music", 0.05, 1.0),
    (PLANT_APP, 0.10, 2.0), ("com.reddit.frontpage", 0.09, 5.0), ("com.google.android.apps.maps", 0.04, 2.0),
    ("com.garmin.android.apps.connectmobile", 0.03, 1.5), (NOISY_APP, 0.03, 1.5),
]
NOTIFY = [  # package, channel, category, per day, tap rate, wake share (when the screen is off)
    ("com.whatsapp", "individual", "msg", 14, 0.55, 0.30),
    ("com.google.android.gm", "inbox", "email", 9, 0.20, 0.15),
    (PLANT_APP, PLANT_CHANNEL, "msg", 7, 0.60, 0.30),
    (PLANT_APP, "channel_posts", "msg", 6, 0.15, 0.10),
    (NOISY_APP, NOISY_CHANNEL, "promo", 12, 0.03, 0.55),
    ("com.instagram.android", "likes", "social", 6, 0.10, 0.20),
]
DESK_APPS = [("code", "work"), ("firefox", "github.com"), ("firefox", "youtube.com"), ("firefox", "docs.google.com"),
             ("org.kde.konsole", "work"), ("thunderbird", "email"), ("firefox", "reddit.com")]


def _uuid(*parts) -> uuidlib.UUID:
    return uuidlib.uuid5(uuidlib.NAMESPACE_URL, "demo:" + ":".join(str(p) for p in parts))


def _sleep_windows(conn: psycopg.Connection, start: date, end: date) -> dict[date, tuple[datetime, datetime, dict]]:
    out = {}
    for r in fetch_all(conn, """SELECT DISTINCT ON (for_date) for_date, payload FROM raw.ingest
                                WHERE source = 'garmin' AND endpoint = 'sleep' AND for_date BETWEEN %s AND %s
                                ORDER BY for_date, fetched_at DESC""", (start, end)):
        dto = r["payload"].get("dailySleepDTO") or {}
        if dto.get("sleepStartTimestampGMT"):
            out[r["for_date"]] = (datetime.fromtimestamp(dto["sleepStartTimestampGMT"] / 1000, UTC),
                                  datetime.fromtimestamp(dto["sleepEndTimestampGMT"] / 1000, UTC), r["payload"])
    return out


def _busy(conn: psycopg.Connection, start: date, end: date) -> list[tuple[datetime, datetime]]:
    from healthtracker.sample.intraday import windows

    return windows(conn, start, end)[1]


class Devices:
    def __init__(self, conn: psycopg.Connection, start: date, end: date, seed: int):
        self.conn, self.start, self.end = conn, start, end
        self.rng = np.random.default_rng(seed + 606)
        self.mapping = load_map(conn)
        self.rows: dict[str, list[dict]] = {k: [] for k in ("screen_session", "presence_span", "notification_event",
                                                            "unlock_event", "device_heartbeat", "device_gap")}
        self.bumps: dict[date, list] = {}
        self.late: dict[date, float] = {}

    def add_device(self, name: str, kind: str, joined: date) -> int:
        return insert(self.conn, "core.device", {"name": name, "kind": kind, "token_hash": hash_token(f"demo-{name}"),
                                                 "joined_on": joined, "app_version": "0.1.0"})

    # ---------------------------------------------------------------- the phone
    def phone_day(self, dev: int, d: date, wake: datetime, sleep_at: datetime, busy) -> None:
        rng = self.rng
        tz = int(local(d, 12).utcoffset().total_seconds() // 60)
        screen_off: list[tuple[datetime, datetime]] = []
        t = wake + timedelta(minutes=float(rng.uniform(1, 12)))
        apps = [a[0] for a in PHONE_APPS]
        w = np.array([a[1] for a in PHONE_APPS])
        w = w / w.sum()
        means = {a[0]: a[2] for a in PHONE_APPS}
        bed = local(d, BEDTIME_H)
        # a late-use night: keep scrolling past the intended bedtime (it ends at sleep onset)
        late_min = 0.0
        if rng.random() < 0.35 and sleep_at > bed + timedelta(minutes=10):
            late_min = float(min(rng.uniform(20, 55), (sleep_at - bed).total_seconds() / 60 - 2))
        while t < sleep_at:
            if any(a <= t < b for a, b in busy):
                t += timedelta(minutes=10)
                continue
            # a pickup: screen on, unlock, one to three apps, touches every ~1-2 minutes
            start = t
            self.mark(dev, "screen_on", t, tz)
            t += timedelta(seconds=float(rng.uniform(1, 4)))
            self.mark(dev, "unlock", t, tz)
            for _ in range(int(rng.integers(1, 4))):
                app = str(rng.choice(apps, p=w))
                dur = float(np.clip(rng.lognormal(np.log(means[app]), 0.6), 0.2, 30))
                end = t + timedelta(minutes=dur)
                self.session(dev, app, t, end, tz)
                k = t + timedelta(seconds=float(rng.uniform(30, 120)))
                while k < end:
                    self.mark(dev, "interaction", k, tz)
                    k += timedelta(seconds=float(rng.uniform(30, 150)))
                t = end
            if rng.random() < 0.06:  # set down with the screen on: unattended until the timeout
                t += timedelta(minutes=float(rng.uniform(6, 10)))
            self.presence(dev, "screen", start, t, None, None, tz)
            screen_off.append((start, t))
            gap = float(rng.exponential(14 if t.astimezone(TZ).hour < 21 else 25))
            t += timedelta(minutes=max(1.0, gap))
            if late_min and t >= bed - timedelta(minutes=late_min + 5) and t < sleep_at:
                break
        if late_min:
            start = sleep_at - timedelta(minutes=late_min + 1)
            self.mark(dev, "screen_on", start, tz)
            self.mark(dev, "unlock", start + timedelta(seconds=2), tz)
            t = start + timedelta(seconds=3)
            while t < sleep_at - timedelta(minutes=1):
                app = str(rng.choice(["com.instagram.android", "com.reddit.frontpage", "com.google.android.youtube"]))
                end = min(sleep_at - timedelta(minutes=1), t + timedelta(minutes=float(rng.uniform(3, 12))))
                self.session(dev, app, t, end, tz)
                k = t + timedelta(seconds=40)
                while k < end:
                    self.mark(dev, "interaction", k, tz)
                    k += timedelta(seconds=float(rng.uniform(30, 90)))
                t = end
            self.presence(dev, "screen", start, t, None, None, tz)
            screen_off.append((start, t))
            self.late[d + timedelta(days=1)] = late_min  # it costs the night that ends tomorrow
        self.notifications(dev, d, wake, sleep_at, screen_off, busy, tz)
        if rng.random() < 0.25:  # a pickup in the night (it belongs to the night ending tomorrow)
            at = sleep_at + timedelta(hours=float(rng.uniform(1.5, 5)))
            self.mark(dev, "screen_on", at, tz)
            self.session(dev, "com.whatsapp", at + timedelta(seconds=3), at + timedelta(minutes=float(rng.uniform(0.5, 2))), tz)
            self.presence(dev, "screen", at, at + timedelta(minutes=2.5), None, None, tz)
        for k in range(96):  # heartbeats every 15 min, on the charger at night most nights
            at = local(d, 0) + timedelta(minutes=15 * k)
            charging = at >= sleep_at or at < wake
            self.rows["device_heartbeat"].append({"device_id": dev, "uuid": _uuid(dev, "hb", at.isoformat()),
                                                  "at_utc": at, "app_version": "0.1.0", "queue_events": 0,
                                                  "battery_pct": 80, "charging": charging and self.rng.random() < 0.8})

    def notifications(self, dev, d, wake, sleep_at, screen_on, busy, tz) -> None:
        rng = self.rng
        awake_s = (sleep_at - wake).total_seconds()
        weekend = d.weekday() >= 5
        for pkg, ch, cat, per_day, tap, wake_share in NOTIFY:
            n = int(rng.poisson(per_day * (0.3 if pkg == PLANT_APP and weekend else 1.0)))
            for _ in range(n):
                at = wake + timedelta(seconds=float(rng.uniform(0, awake_s)))
                on = any(a <= at < b for a, b in screen_on)
                woke = (not on) and rng.random() < wake_share
                clicked = rng.random() < tap
                removed = at + timedelta(seconds=float(rng.exponential(600 if not clicked else 90)))
                if woke:
                    self.mark(dev, "screen_on", at + timedelta(seconds=float(rng.uniform(0.5, 3))), tz)
                self.rows["notification_event"].append({
                    "device_id": dev, "uuid": _uuid(dev, "n", pkg, ch, at.isoformat()), "package": pkg,
                    "channel_id": ch, "category": cat, "posted_at": at, "removed_at": removed,
                    "removal_reason": "click" if clicked else str(rng.choice(["cancel", "app_cancel", "cancel_all"])),
                    "screen_on_at_post": on, "tz_offset_min": tz})
                if pkg == PLANT_APP and ch == PLANT_CHANNEL and not any(a <= at < b for a, b in busy):
                    self.bumps.setdefault(at.astimezone(TZ).date(), []).append((at, PLANT_STRESS, PLANT_MIN))

    # ---------------------------------------------------------------- the desktop
    def desktop_day(self, dev: int, d: date, busy) -> None:
        rng = self.rng
        tz = int(local(d, 12).utcoffset().total_seconds() // 60)
        if d.weekday() < 5 and rng.random() < 0.9:
            t, stop = local(d, float(rng.uniform(8.6, 9.4))), local(d, float(rng.uniform(16.8, 17.6)))
            self.desk_block(dev, t, local(d, 12.0), tz)
            self.desk_block(dev, local(d, 12.8), stop, tz)
            self.idle(dev, local(d, 12.0), local(d, 12.8), tz)  # lunch, screen left on
            self.idle(dev, stop, stop + timedelta(minutes=12), tz)
        if rng.random() < 0.3:  # evening game with a controller, some of it after 22:00
            g0 = local(d, float(rng.uniform(20.5, 22.0)))
            g1 = g0 + timedelta(minutes=float(rng.uniform(45, 110)))
            if not any(a < g1 and g0 < b for a, b in busy):
                self.session(dev, "demo-game", g0, g1, tz)
                self.presence(dev, "game_in", g0, g0 + timedelta(minutes=3), "active", "input", tz)
                self.presence(dev, "game_idle", g0 + timedelta(minutes=3), g1, "idle", None, tz)
                self.presence(dev, "game_pad", g0 + timedelta(minutes=3), g1, "active", "gamepad", tz)
        if rng.random() < 0.25:  # a film in the browser, no input for long stretches
            m0 = local(d, float(rng.uniform(19.0, 20.0)))
            m1 = m0 + timedelta(minutes=float(rng.uniform(60, 100)))
            self.session(dev, "firefox", m0, m1, tz, "youtube.com")
            self.presence(dev, "film_in", m0, m0 + timedelta(minutes=2), "active", "input", tz)
            self.presence(dev, "film_idle", m0 + timedelta(minutes=2), m1, "idle", None, tz)
            self.presence(dev, "film_media", m0 + timedelta(minutes=2), m1, "active", "media", tz)

    def desk_block(self, dev, t: datetime, stop: datetime, tz: int) -> None:
        rng = self.rng
        start = t
        while t < stop:
            app, dom = DESK_APPS[int(rng.choice(len(DESK_APPS), p=[0.35, 0.15, 0.06, 0.12, 0.15, 0.1, 0.07]))]
            end = min(stop, t + timedelta(minutes=float(np.clip(rng.lognormal(np.log(9), 0.8), 0.5, 75))))
            self.session(dev, app, t, end, tz, dom if "." in dom else None)
            t = end
        self.presence(dev, "work", start, stop, "active", "input", tz)

    def idle(self, dev, a, b, tz) -> None:
        self.presence(dev, "idle", a, b, "idle", None, tz)

    # ---------------------------------------------------------------- rows
    def session(self, dev, app, a, b, tz, domain=None) -> None:
        kind = "desktop" if not app.startswith(("com.", "org.", "tv.")) else "phone"
        self.rows["screen_session"].append({
            "device_id": dev, "uuid": _uuid(dev, "s", app, a.isoformat()), "app": app, "domain": domain,
            "category": resolve(self.mapping, app, domain, None, kind), "start_utc": a, "end_utc": b,
            "tz_offset_min": tz, "source_event": None, "hint": None})

    def presence(self, dev, key, a, b, state, reason, tz) -> None:
        self.rows["presence_span"].append({
            "device_id": dev, "uuid": _uuid(dev, "p", key, a.isoformat()), "state": state or "active",
            "active_reason": reason, "app": None, "start_utc": a, "end_utc": b, "tz_offset_min": tz})

    def mark(self, dev, kind, at, tz) -> None:
        self.rows["unlock_event"].append({"device_id": dev, "uuid": _uuid(dev, "m", kind, at.isoformat()),
                                          "kind": kind, "at_utc": at, "tz_offset_min": tz})

    def write(self) -> int:
        n = 0
        for table, rows in self.rows.items():
            dedup = list({r["uuid"]: r for r in rows}.values())
            n += upsert(self.conn, f"core.{table}", dedup, conflict=["device_id", "uuid"]) if dedup else 0
        return n

    def plant_sleep(self, sleeps: dict) -> int:
        """Late-use nights lose LATE_COST sleep-score points: the night's payload is re-stored."""
        n = 0
        for d, minutes in self.late.items():
            if d not in sleeps or minutes < 20:
                continue
            payload = copy.deepcopy(sleeps[d][2])
            score = payload["dailySleepDTO"]["sleepScores"]["overall"]
            score["value"] = int(max(30, score["value"] - LATE_COST))
            payload["_demo_late_phone_min"] = round(minutes)
            n += store_raw(self.conn, "garmin", "sleep", d, payload)
        return n


def generate_devices(conn: psycopg.Connection, start: date, end: date, seed: int) -> tuple[int, dict]:
    """Synthetic phone and desktop history. Returns rows written and the stress bumps to plant."""
    upsert(conn, "knowledge.app_category", [
        {"kind": "package", "pattern": PLANT_APP, "category": "work", "label": "Team chat (demo)", "source": "seed"},
        {"kind": "package", "pattern": NOISY_APP, "category": "shopping", "label": "Shop (demo)", "source": "seed"},
        {"kind": "window_class", "pattern": "demo-game", "category": "games", "label": "A game (demo)", "source": "seed"},
    ], conflict=["kind", "pattern"])
    g = Devices(conn, start, end, seed)
    phone = g.add_device("demo-phone", "phone", start)
    desk = g.add_device("demo-desktop", "desktop", start + timedelta(days=10))
    sleeps = _sleep_windows(conn, start, end + timedelta(days=1))
    busy = _busy(conn, start, end)
    d = start
    while d <= end:
        today, tonight = sleeps.get(d), sleeps.get(d + timedelta(days=1))
        if today:  # the last day has no night yet: it runs to the evening
            g.phone_day(phone, d, today[1], tonight[0] if tonight else local(d, 22.5), busy)
        if d >= start + timedelta(days=10):
            g.desktop_day(desk, d, busy)
        d += timedelta(days=1)
    n = g.write() + g.plant_sleep(sleeps)
    last = min(datetime.combine(end, datetime.min.time(), TZ) + timedelta(hours=23, minutes=45),
               datetime.now(TZ) - timedelta(minutes=7))  # a demo ending today has synced a few minutes ago
    for dev, seq in ((phone, len(g.rows["unlock_event"])), (desk, len(g.rows["screen_session"]))):
        execute(conn, "UPDATE core.device SET last_seen = %s, last_seq = %s WHERE id = %s", (last, seq, dev))
    return n, g.bumps
