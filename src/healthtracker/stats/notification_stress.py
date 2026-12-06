"""I7: does stress rise after a notification? An event study on Garmin's ~3-minute stress.

For every phone notification outside sleep and activity (and with neither in the 30 minutes
around it): mean stress 0..+15 min minus mean stress -15..-1 min. Adjusted by least squares for
the change in steps across the two windows, caffeine or a drink logged in the hour before, and
the hour of day (a sine and a cosine). Then:

* estimates per channel are pooled toward their app, apps toward their category, categories
  toward the overall mean (normal-normal partial pooling, as B5);
* pre-trend: stress already rising before the event (-15..-1 vs -30..-16) in the same direction
  and at least half the size marks the finding "pre-trend", not an effect;
* permutation null: each event's time is replaced by a random waking, eligible moment on the
  same day; the share of shuffles whose group mean is at least as far from zero is p_perm;
* nothing is said about an app (or channel) with fewer than `min_notification_events` events
  (the H3 lesson: a handful of events made a "likely" out of noise).

Messaging apps are analysed as one row, their category, never by app or channel. App opens are
analysed the same way but kept apart and worded as association only (you may open an app
because you're already stressed). Shadow until COMP_SCREEN_EFFECTS is live.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from datetime import date, datetime, timedelta

import numpy as np
import psycopg
from scipy import stats

from healthtracker.db import execute, fetch_all, fetch_df, upsert
from healthtracker.screen.categories import load_map, resolve
from healthtracker.stats.pooling import pool
from healthtracker.stats.records import confidence_word

log = logging.getLogger(__name__)
MESSAGING = "messaging_people"
PRE, POST, LEAD = 15 * 60, 15 * 60, 30 * 60
DEFAULTS = {"min_notification_events": 30, "permutations": 200}


def params(conn: psycopg.Connection) -> dict[str, float]:
    rows = fetch_all(conn, "SELECT name, value FROM analytics.rule_parameter WHERE rule_id = 'ANALYSIS_SCREENTIME'")
    return {**DEFAULTS, **{r["name"]: float(r["value"]) for r in rows}}


class Series:
    """Stress samples (outside sleep and activity) with prefix sums for fast window means."""

    def __init__(self, t: np.ndarray, v: np.ndarray):
        order = np.argsort(t)
        self.t, self.v = t[order], v[order].astype(float)
        self.cs = np.concatenate([[0.0], np.cumsum(self.v)])

    def mean(self, a: np.ndarray, b: np.ndarray, min_n: int = 3) -> np.ndarray:
        i, j = np.searchsorted(self.t, a, "left"), np.searchsorted(self.t, b, "left")
        n = j - i
        out = (self.cs[j] - self.cs[i]) / np.maximum(n, 1)
        return np.where(n >= min_n, out, np.nan)


def _blocked(t: np.ndarray, spans: np.ndarray) -> np.ndarray:
    """True where [t - LEAD, t + POST] touches any span (sleep or activity). Spans sorted by start."""
    if spans.size == 0:
        return np.zeros(len(t), bool)
    reach = np.maximum.accumulate(spans[:, 1])          # furthest end among spans starting so far
    k = np.searchsorted(spans[:, 0], t + POST, "right")  # spans that start before the window ends
    return (k > 0) & (reach[np.maximum(k - 1, 0)] > t - LEAD)


def load_context(conn: psycopg.Connection, lo: datetime, hi: datetime) -> dict:
    st = fetch_df(conn, """SELECT extract(epoch FROM ts) AS t, stress FROM core.intraday_stress
                           WHERE ts >= %s AND ts < %s AND NOT in_sleep AND NOT in_activity""",
                  (lo - timedelta(hours=1), hi + timedelta(hours=1)))
    spans = fetch_all(conn, """SELECT extract(epoch FROM sleep_start) AS a, extract(epoch FROM sleep_end) AS b FROM core.sleep
                               WHERE sleep_end > %s AND sleep_start < %s
                               UNION ALL
                               SELECT extract(epoch FROM start_ts), extract(epoch FROM start_ts) + duration_s
                               FROM core.v_workout WHERE superseded_by IS NULL AND start_ts >= %s AND start_ts < %s""",
                      (lo, hi, lo - timedelta(days=1), hi))
    steps = fetch_df(conn, """SELECT extract(epoch FROM start_utc) AS t, steps FROM core.intraday_steps
                              WHERE start_utc >= %s AND start_utc < %s ORDER BY start_utc""",
                     (lo - timedelta(hours=1), hi + timedelta(hours=1)))
    intake = fetch_df(conn, """SELECT extract(epoch FROM logged_ts) AS t, coalesce(caffeine_mg, 0) AS caf,
                                      coalesce(alcohol_g, 0) AS alc
                               FROM core.v_food_nutrients WHERE logged_ts >= %s AND logged_ts < %s
                                 AND (coalesce(caffeine_mg, 0) > 0 OR coalesce(alcohol_g, 0) > 0)""",
                        (lo - timedelta(hours=2), hi))
    sp = np.array(sorted((float(r["a"]), float(r["b"])) for r in spans if r["a"] and r["b"]), float).reshape(-1, 2)
    return {"stress": Series(st["t"].to_numpy(float), st["stress"].to_numpy(float)) if not st.empty else None,
            "spans": sp, "steps": steps, "intake": intake}


def _steps_at(steps, t: np.ndarray) -> np.ndarray:
    if steps.empty:
        return np.zeros(len(t))
    st, sv = steps["t"].to_numpy(float), steps["steps"].to_numpy(float)
    i = np.clip(np.searchsorted(st, t, "right") - 1, 0, len(st) - 1)
    return np.where(np.abs(t - st[i]) < 900, sv[i], 0.0)


def _recent(intake, t: np.ndarray, col: str) -> np.ndarray:
    if intake.empty:
        return np.zeros(len(t))
    times = np.sort(intake.loc[intake[col] > 0, "t"].to_numpy(float))
    n = np.searchsorted(times, t, "left") - np.searchsorted(times, t - 3600, "left")
    return (n > 0).astype(float)


def event_frame(ctx: dict, t: np.ndarray, offset: np.ndarray) -> dict | None:
    """Pre/post means and the controls for events at epoch seconds `t` (local UTC offsets given)."""
    s = ctx["stress"]
    if s is None or len(t) == 0:
        return None
    ok = ~_blocked(t, ctx["spans"])
    pre, post = s.mean(t - PRE, t - 60), s.mean(t, t + POST)
    early = s.mean(t - LEAD, t - PRE - 60)
    d, trend = post - pre, pre - early
    hours = ((t + offset) % 86400) / 3600
    steps = _steps_at(ctx["steps"], t + POST / 2) - _steps_at(ctx["steps"], t - PRE / 2)
    # other notifications in each window: their own effects would otherwise leak into this one's
    nt = ctx.get("note_times", np.empty(0))
    n_pre = np.searchsorted(nt, t, "left") - np.searchsorted(nt, t - PRE, "left")
    n_post = np.searchsorted(nt, t + POST, "left") - np.searchsorted(nt, t, "right")
    return {"keep": ok & np.isfinite(d), "d": d, "trend": trend, "hour": hours, "steps": steps,
            "caf": _recent(ctx["intake"], t, "caf"), "alc": _recent(ctx["intake"], t, "alc"),
            "n_pre": n_pre.astype(float), "n_post": n_post.astype(float)}


def adjust(ev: dict, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Least squares on the controls; returns the adjusted change (intercept + residual) and the
    fitted coefficients, so shuffled events get the same adjustment."""
    X = np.column_stack([np.ones(mask.sum()), _controls(ev, mask)])
    y = ev["d"][mask]
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    return y - X[:, 1:] @ beta[1:], beta


def _controls(ev: dict, mask: np.ndarray) -> np.ndarray:
    return np.column_stack([ev["steps"][mask] / 1000, ev["caf"][mask], ev["alc"][mask],
                            np.sin(2 * np.pi * ev["hour"][mask] / 24), np.cos(2 * np.pi * ev["hour"][mask] / 24),
                            ev["n_pre"][mask], ev["n_post"][mask]])


def _adjusted(ev: dict, mask: np.ndarray, beta: np.ndarray) -> np.ndarray:
    return ev["d"][mask] - _controls(ev, mask) @ beta[1:]


def null_times(t: np.ndarray, offset: np.ndarray, rng: np.random.Generator, reps: int) -> np.ndarray:
    """For each event, `reps` random moments on the same local day between 07:00 and 23:00."""
    local_midnight = t - ((t + offset) % 86400)
    return local_midnight[None, :] + 7 * 3600 + rng.uniform(0, 16 * 3600, (reps, len(t)))


def group_rows(keys: list[tuple], adj: np.ndarray, trend: np.ndarray) -> dict[tuple, dict]:
    g: dict[tuple, dict] = defaultdict(lambda: {"idx": []})
    for i, k in enumerate(keys):
        g[k]["idx"].append(i)
    sd_all = float(np.std(adj, ddof=1)) if len(adj) > 2 else 1.0
    for r in g.values():
        x = adj[r["idx"]]
        r.update({"n": len(x), "mean": float(x.mean()), "se": max(sd_all, 1e-6) / math.sqrt(len(x)),
                  "trend": float(np.nanmean(trend[r["idx"]])) if len(x) else 0.0})
    return g


def _shrink(est: np.ndarray, se: np.ndarray, parent: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pull each estimate toward its parent's value by the between-unit spread (DerSimonian-Laird)."""
    tau = pool(est, se)[3] if len(est) >= 3 else 0.5
    tau = max(tau, 0.05)
    w, v = 1 / se**2, 1 / tau**2
    return (w * est + v * parent) / (w + v), np.sqrt(1 / (w + v))


def hierarchical(groups: dict[tuple, dict]) -> None:
    """Categories toward the overall mean, apps toward their category, channels toward their app."""
    keys = list(groups)
    if not keys:
        return
    sd_unit = float(np.mean([r["se"] * math.sqrt(r["n"]) for r in groups.values()]))

    def level(depth: int) -> tuple[list[tuple], np.ndarray, np.ndarray]:
        agg: dict[tuple, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for k, r in groups.items():
            a = agg[k[:depth]]
            a[0] += r["mean"] * r["n"]
            a[1] += r["n"]
        ks = list(agg)
        return ks, np.array([agg[k][0] / agg[k][1] for k in ks]), np.array([sd_unit / math.sqrt(agg[k][1]) for k in ks])

    post: dict[tuple, tuple[float, float]] = {}
    ck, ce, cs = level(1)
    overall = float(np.sum(ce / cs**2) / np.sum(1 / cs**2))
    m, sd = _shrink(ce, cs, np.full(len(ce), overall))
    post.update({k: (float(a), float(b)) for k, a, b in zip(ck, m, sd, strict=True)})
    for depth in (2, 3):
        ks, e, se = level(depth)
        m, sd = _shrink(e, se, np.array([post[k[:depth - 1]][0] for k in ks]))
        post.update({k: (float(a), float(b)) for k, a, b in zip(ks, m, sd, strict=True)})
    for k, r in groups.items():
        r["pooled"], r["pooled_sd"] = post[k]


def analyse(conn: psycopg.Connection, as_of: date, days: int = 120) -> int:
    from healthtracker.profile import load_profile

    tz = load_profile(conn).tz
    p = params(conn)
    hi = datetime.combine(as_of, datetime.min.time(), tz)
    lo = hi - timedelta(days=days)
    ctx = load_context(conn, lo, hi)
    if ctx["stress"] is None:
        return 0
    mapping = load_map(conn)
    labels = {r["pattern"]: r["label"] for r in fetch_all(conn, "SELECT pattern, label FROM knowledge.app_category WHERE kind <> 'domain'")}
    rows = []
    notes = fetch_all(conn, """SELECT n.package, n.channel_id, extract(epoch FROM n.posted_at) AS t FROM core.notification_event n
                               JOIN core.device d ON d.id = n.device_id
                               WHERE d.kind = 'phone' AND n.posted_at >= %s AND n.posted_at < %s""", (lo, hi))
    opens = fetch_all(conn, """SELECT s.app AS package, NULL AS channel_id, extract(epoch FROM s.start_utc) AS t
                               FROM core.screen_session s JOIN core.device d ON d.id = s.device_id
                               WHERE d.kind = 'phone' AND s.start_utc >= %s AND s.start_utc < %s""", (lo, hi))
    ctx["note_times"] = np.sort(np.array([float(n["t"]) for n in notes]))
    for kind, events in (("notification", notes), ("open", opens)):
        rows += study(ctx, events, kind, mapping, labels, tz, p, as_of)
    execute(conn, "DELETE FROM analytics.notification_stress_effect WHERE computed_on = %s", (as_of,))
    return upsert(conn, "analytics.notification_stress_effect", rows,
                  conflict=["computed_on", "kind", "package", "channel_id"]) if rows else 0


def study(ctx: dict, events: list[dict], kind: str, mapping, labels, tz, p: dict, as_of: date) -> list[dict]:
    if not events:
        return []
    t = np.array([float(e["t"]) for e in events])
    offset = np.array([datetime.fromtimestamp(x, tz).utcoffset().total_seconds() for x in t])
    keys = []
    for e in events:
        cat = resolve(mapping, e["package"])
        if cat == MESSAGING:  # never below the category
            keys.append((cat, MESSAGING, ""))
        else:
            keys.append((cat, e["package"], (e["channel_id"] or "") if kind == "notification" else ""))
    ev = event_frame(ctx, t, offset)
    if ev is None or ev["keep"].sum() < 20:
        return []
    mask = ev["keep"]
    adj, beta = adjust(ev, mask)
    kept = [k for k, m in zip(keys, mask, strict=True) if m]
    groups = group_rows(kept, adj, ev["trend"][mask])
    hierarchical(groups)
    # permutation null: the same events at random waking moments of their own day
    reps = int(p["permutations"])
    rng = np.random.default_rng(20260601)
    tk, ok_off = t[mask], offset[mask]
    null = null_times(tk, ok_off, rng, reps)
    idx = {k: np.array(r["idx"]) for k, r in groups.items()}
    null_means = {k: [] for k in groups}
    for r in range(reps):
        nev = event_frame(ctx, null[r], ok_off)
        nm = nev["keep"]
        nd = np.full(len(tk), np.nan)
        if nm.any():
            nd[nm] = _adjusted(nev, nm, beta)
        for k, ix in idx.items():
            vals = nd[ix]
            vals = vals[np.isfinite(vals)]
            null_means[k].append(float(vals.mean()) if len(vals) else np.nan)
    out = []
    min_n = int(p["min_notification_events"])
    for (cat, pkg, ch), r in groups.items():
        nulls = np.array([x for x in null_means[(cat, pkg, ch)] if np.isfinite(x)])
        centre = float(nulls.mean()) if len(nulls) else 0.0
        est = r["pooled"] - centre
        sd = r["pooled_sd"]
        p_perm = float((np.sum(np.abs(nulls - centre) >= abs(r["mean"] - centre)) + 1) / (len(nulls) + 1)) if len(nulls) else None
        p_dir = float(stats.norm.cdf(abs(est) / sd)) if sd > 0 else None
        lo80, hi80 = est - 1.2816 * sd, est + 1.2816 * sd
        credible = (lo80 > 0 or hi80 < 0) and p_perm is not None and p_perm < 0.05
        # a change that would count, but stress was already moving the same way beforehand, by at
        # least half as much: not an effect of the event (only asked of changes that would count)
        pre_trend = bool(abs(r["trend"]) >= 0.5 * abs(r["mean"] - centre) and np.sign(r["trend"]) == np.sign(r["mean"] - centre))
        if r["n"] < min_n:
            status = "too_early"
        elif credible:
            status = "pre_trend" if pre_trend else "effect"
        else:
            status = "no_effect"
        label = "Messaging (people)" if pkg == MESSAGING else labels.get(pkg, pkg)
        out.append({"computed_on": as_of, "kind": kind, "package": pkg, "channel_id": ch, "category": cat,
                    "n_events": r["n"], "raw_mean": round(r["mean"] - centre, 2), "estimate": round(est, 2),
                    "sd": round(sd, 3), "lo80": round(lo80, 2), "hi80": round(hi80, 2),
                    "p_direction": round(p_dir, 3) if p_dir is not None else None,
                    "p_perm": round(p_perm, 3) if p_perm is not None else None,
                    "pre_trend": round(r["trend"], 2), "status": status,
                    "confidence": confidence_word(p_dir) if status == "effect" else None,
                    "text": wording(kind, label, ch, status, est, lo80, hi80, r["n"], p_dir)})
    return out


def wording(kind: str, label: str, channel: str, status: str, est: float, lo: float, hi: float, n: int,
            p_dir: float | None) -> str:
    what = f"{label}{f' ({channel})' if channel else ''}"
    if status == "too_early":
        return f"Stress after {what}: too early to tell ({n} events)."
    if status == "pre_trend":
        return f"Stress was already changing before {what} {'notifications' if kind == 'notification' else 'opens'}, so no effect can be read from it."
    if status == "no_effect":
        return f"Stress after {what}: no clear change ({est:+.1f}, 80% interval {lo:+.1f} to {hi:+.1f}, {n} events)."
    word = confidence_word(p_dir)
    if kind == "open":
        return (f"Opening {label} went with stress {est:+.1f} over the next 15 minutes ({word}; association only: "
                f"you may open it because you're already stressed).")
    return (f"Notifications from {what} were followed by {'higher' if est > 0 else 'lower'} stress "
            f"({est:+.1f} over 15 minutes, {word}).")
