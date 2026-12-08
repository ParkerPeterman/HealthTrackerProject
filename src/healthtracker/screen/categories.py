"""App category lookup: package (phone) or window class (desktop), and browser domain.

A browser span takes its domain's category when the domain is mapped (youtube.com -> video),
otherwise 'browser'. An app with no mapping takes the device's own hint (Android's app category,
e.g. game) when that is one of ours, otherwise 'other'. The owner edits mappings in Settings;
`recategorize` then rewrites stored spans.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import psycopg

from healthtracker.db import execute, fetch_all
from healthtracker.screen import CATEGORIES

# Android ApplicationInfo.category names -> ours
ANDROID_HINTS = {"game": "games", "audio": "music", "video": "video", "image": "other", "social": "social",
                 "news": "news", "maps": "navigation", "productivity": "work", "accessibility": "system"}


def clean_domain(value: str | None) -> str | None:
    """A host name only: no scheme, path, query, port, or user info; no leading www."""
    if not value:
        return None
    v = value.strip().lower()
    host = urlsplit(v if "//" in v else "//" + v).hostname or ""
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host or len(host) > 253:
        return None
    return host


def load_map(conn: psycopg.Connection) -> dict[tuple[str, str], str]:
    return {(r["kind"], r["pattern"]): r["category"]
            for r in fetch_all(conn, "SELECT kind, pattern, category FROM knowledge.app_category")}


def resolve(mapping: dict[tuple[str, str], str], app: str, domain: str | None = None, hint: str | None = None,
            device_kind: str = "phone") -> str:
    kind = "package" if device_kind == "phone" else "window_class"
    app_cat = mapping.get((kind, app)) or mapping.get(("package", app)) or mapping.get(("window_class", app))
    if not app_cat and (stem := re.sub(r"[_-]?\d+$", "", app)) != app:  # steam_app_1234 -> steam_app
        app_cat = mapping.get((kind, stem))
    if domain:
        parts = domain.split(".")
        for i in range(len(parts) - 1):  # mail.google.com, then google.com
            cat = mapping.get(("domain", ".".join(parts[i:])))
            if cat:
                return cat
    if app_cat:
        return app_cat
    h = ANDROID_HINTS.get((hint or "").lower(), (hint or "").lower())
    return h if h in CATEGORIES else "other"


def recategorize(conn: psycopg.Connection) -> int:
    """Re-resolve stored spans after the owner edits a mapping (one update per distinct app)."""
    mapping = load_map(conn)
    combos = fetch_all(conn, """SELECT DISTINCT s.app, s.domain, s.hint, d.kind, s.category
                                FROM core.screen_session s JOIN core.device d ON d.id = s.device_id""")
    n = 0
    for r in combos:
        cat = resolve(mapping, r["app"], r["domain"], r["hint"], r["kind"])
        if cat != r["category"]:
            n += execute(conn, """UPDATE core.screen_session s SET category = %s FROM core.device d
                                  WHERE d.id = s.device_id AND d.kind = %s AND s.app = %s
                                    AND s.domain IS NOT DISTINCT FROM %s AND s.hint IS NOT DISTINCT FROM %s""",
                         (cat, r["kind"], r["app"], r["domain"], r["hint"]))
    return n
