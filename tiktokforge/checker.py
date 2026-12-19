"""TikTok session checker.

Primary probe: GET /passport/web/account/info/ with the stored cookie header.
That endpoint answers with the account payload for a live session and an
explicit auth error for a dead one. Transport failure is the only `unknown`.

Classification mirrors LiteForge's Chand rules: payload -> live, explicit
JSON rejection -> dead, no answer -> unknown (kept).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Callable

import httpx

INFO_URL = "https://www.tiktok.com/passport/web/account/info/"
BEAT_URL = "https://www.tiktok.com/passport/token/beat/web/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
AUTH_ERRORS = {2053, 2043, 10000, 10101, 10102, 10103}

LIVE = "live"
DEAD = "dead"
UNKNOWN = "unknown"


@dataclass
class Verdict:
    uid: str
    status: str
    reason: str
    user_id: str = ""
    username: str = ""


def parse_cookie_header(header: str) -> dict[str, str]:
    jar: dict[str, str] = {}
    for part in (header or "").split(";"):
        name, sep, value = part.partition("=")
        if sep and name.strip():
            jar[name.strip()] = value.strip()
    return jar


def cookie_header(jar: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in jar.items() if k and v)


def classify(status: int, body: dict | None, transport_ok: bool = True) -> str:
    if not transport_ok:
        return UNKNOWN
    if status >= 500:
        return UNKNOWN
    if body is None:
        return DEAD if status in (200, 400, 401, 403, 404) else UNKNOWN
    data = body.get("data")
    if isinstance(data, dict):
        if data.get("user_id") or data.get("username") or data.get("screen_name"):
            return LIVE
        code = data.get("status_code")
        if code in AUTH_ERRORS:
            return DEAD
        # Observed on a dead session:
        # {"data":{"error_code":13,"name":"session_expired",...},"message":"error"}
        if any(key in data for key in ("error_code", "error_name", "name", "description")):
            return DEAD
    message = str(body.get("message", "")).lower()
    if message in ("error", "fail", "failed"):
        return DEAD
    if "not login" in message or "not logged" in message or "session" in message:
        return DEAD
    if status in (400, 401, 403):
        return DEAD
    if status == 200 and message in ("success", ""):
        return DEAD
    return UNKNOWN


def _headers(cookies: str) -> dict[str, str]:
    return {
        "Cookie": cookies,
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.tiktok.com/",
        "Accept-Language": "en-US,en;q=0.9",
    }


async def check_one(client: httpx.AsyncClient, uid: str, cookies: str) -> Verdict:
    if not cookies.strip():
        return Verdict(uid, DEAD, "no cookies")
    try:
        resp = await client.get(INFO_URL, headers=_headers(cookies), follow_redirects=False)
    except httpx.HTTPError as exc:
        return Verdict(uid, UNKNOWN, f"transport: {type(exc).__name__}")
    if resp.status_code in (301, 302, 307, 308):
        return Verdict(uid, DEAD, f"redirect {resp.status_code}")
    try:
        body = resp.json()
    except ValueError:
        body = None
    status = classify(resp.status_code, body)
    reason = f"http {resp.status_code}"
    user_id = ""
    username = ""
    if status == LIVE and isinstance(body, dict):
        data = body.get("data") or {}
        user_id = str(data.get("user_id", ""))
        username = str(data.get("username", "") or data.get("unique_id", ""))
        reason = f"user {username or user_id}"
    elif status == DEAD and isinstance(body, dict):
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        detail = data.get("description") or data.get("error_name") or data.get("name") or body.get("message")
        reason = str(detail or reason)[:80]
    return Verdict(uid, status, reason, user_id, username)


async def check_rows(
    rows: list[list[str]],
    workers: int = 16,
    progress: Callable[[Verdict], None] | None = None,
    timeout: float = 25.0,
) -> list[Verdict]:
    limits = httpx.Limits(max_connections=workers * 2, max_keepalive_connections=workers)
    sem = asyncio.Semaphore(max(1, workers))
    out: list[Verdict] = []

    async with httpx.AsyncClient(timeout=timeout, limits=limits, http2=False) as client:

        async def task(uid: str, cookies: str) -> None:
            async with sem:
                verdict = await check_one(client, uid, cookies)
                out.append(verdict)
                if progress:
                    progress(verdict)

        jobs = [task(str(r[0]), str(r[3])) for r in rows if str(r[0]).strip()]
        await asyncio.gather(*jobs)

    out.sort(key=lambda v: (v.status != LIVE, v.status != UNKNOWN))
    return out
