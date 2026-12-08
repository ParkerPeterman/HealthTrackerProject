"""Registered devices and their bearer tokens. Only a token's SHA-256 is stored; the token itself
is printed once by `healthtracker device add` and lives on the device (Android Keystore, or a
mode-600 file for the desktop collector)."""

from __future__ import annotations

import hashlib
import hmac
import secrets

import psycopg

from healthtracker.db import fetch_all, fetch_one, insert

TOKEN_PREFIX = "htd_"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def add_device(conn: psycopg.Connection, name: str, kind: str) -> tuple[int, str]:
    """Register a device. Returns (id, token); the token is never stored or shown again."""
    if kind not in ("phone", "desktop", "laptop"):
        raise ValueError("kind must be phone, desktop, or laptop")
    if fetch_one(conn, "SELECT 1 FROM core.device WHERE name = %s", (name,)):
        raise ValueError(f"a device named {name!r} already exists")
    token = new_token()
    dev_id = insert(conn, "core.device", {"name": name, "kind": kind, "token_hash": hash_token(token)})
    return dev_id, token


def rotate_token(conn: psycopg.Connection, name: str) -> str:
    token = new_token()
    with conn.cursor() as cur:
        cur.execute("UPDATE core.device SET token_hash = %s WHERE name = %s", (hash_token(token), name))
        if cur.rowcount != 1:
            raise ValueError(f"no device named {name!r}")
    return token


def device_for_token(conn: psycopg.Connection, token: str | None) -> dict | None:
    if not token or not token.startswith(TOKEN_PREFIX):
        return None
    h = hash_token(token)
    row = fetch_one(conn, "SELECT * FROM core.device WHERE token_hash = %s AND active", (h,))
    # compare_digest keeps the check constant-time even though the lookup is by hash
    return row if row and hmac.compare_digest(row["token_hash"], h) else None


def list_devices(conn: psycopg.Connection) -> list[dict]:
    return fetch_all(conn, """SELECT id, name, kind, created_at, joined_on, last_seen, last_seq, app_version, active
                              FROM core.device ORDER BY id""")
