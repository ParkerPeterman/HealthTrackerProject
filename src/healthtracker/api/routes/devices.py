"""I1: device ingest (POST /api/ingest/screen) and the device list for Settings > Coverage.

The ingest endpoint takes a per-device bearer token and only answers on the tailnet: the API
listens on localhost and `tailscale serve` proxies to it, so a request reaches it from loopback
(or directly from a Tailscale address). Bodies may be gzip-compressed.
"""

from __future__ import annotations

import gzip
import ipaddress
import json
import logging
import zlib

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request

from healthtracker.api.deps import get_conn
from healthtracker.db import fetch_one
from healthtracker.jsonutil import to_jsonable
from healthtracker.screen.devices import device_for_token, list_devices
from healthtracker.screen.ingest import BadEvent, ingest_batch

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["devices"])

MAX_BODY = 2 * 1024 * 1024          # compressed
MAX_INFLATED = 16 * 1024 * 1024     # after gunzip
TAILNET = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"),
           ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def on_tailnet(request: Request) -> bool:
    host = request.client.host if request.client else None
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "testclient"  # starlette's test client
    return any(ip in net for net in TAILNET)


def bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else None


async def read_json(request: Request) -> dict:
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, "batch too large; send smaller batches")
    if request.headers.get("content-encoding", "").lower() == "gzip":
        try:
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            body = d.decompress(body, MAX_INFLATED)
            if d.unconsumed_tail:
                raise HTTPException(413, "batch too large after decompression")
        except (zlib.error, gzip.BadGzipFile) as exc:
            raise HTTPException(400, "body is not valid gzip") from exc
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise HTTPException(400, "body is not JSON") from exc
    if not isinstance(data, dict):
        raise HTTPException(400, "body must be a JSON object")
    return data


@router.post("/ingest/screen")
async def ingest_screen(request: Request, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    if not on_tailnet(request):
        raise HTTPException(403, "only reachable on the tailnet")
    device = device_for_token(conn, bearer(request))
    if not device:
        raise HTTPException(401, "unknown or missing device token")
    batch = await read_json(request)
    cap = fetch_one(conn, """SELECT value FROM analytics.rule_parameter
                             WHERE rule_id = 'ANALYSIS_SCREENTIME' AND name = 'max_batch_events'""")
    try:
        result = ingest_batch(conn, device, batch, int(cap["value"]) if cap else 5000)
    except BadEvent as exc:
        raise HTTPException(400, str(exc)) from exc
    if result["n_rejected"]:
        log.info("device %s: %d events rejected (%s)", device["name"], result["n_rejected"],
                 result["rejected"][0]["reason"])
    return result


@router.get("/screen/settings")
def screen_settings(request: Request, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """For collectors and the installer: the idle threshold, and a check that the token works."""
    if not on_tailnet(request):
        raise HTTPException(403, "only reachable on the tailnet")
    device = device_for_token(conn, bearer(request))
    if not device:
        raise HTTPException(401, "unknown or missing device token")
    row = fetch_one(conn, """SELECT value FROM analytics.rule_parameter
                             WHERE rule_id = 'ANALYSIS_SCREENTIME' AND name = 'idle_minutes'""")
    return {"device": device["name"], "kind": device["kind"], "idle_minutes": int(row["value"]) if row else 5}


@router.get("/devices")
def devices(conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    return to_jsonable(list_devices(conn))
