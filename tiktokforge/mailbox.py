"""mail.tm client: domains, account creation, message polling, code extraction.

TikTok blacklists disposable domains on a rolling basis. When a domain is
rejected at the signup email step, `block_domain()` records it and the next
mailbox rotates away from it.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import secrets
import string
import time
from pathlib import Path

import httpx

BASE = "https://api.mail.tm"
STATE_PATH = Path.home() / ".tiktokforge" / "mail_domains.json"

CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
SUBJECT_HINT = re.compile(r"(code|verif|tiktok)", re.I)


class MailboxError(RuntimeError):
    pass


def _state_load() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except (OSError, ValueError):
        return {"blocked": []}


def _state_save(state: dict) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, indent=2) + "\n")
    except OSError:
        pass


def block_domain(domain: str) -> None:
    state = _state_load()
    if domain and domain not in state["blocked"]:
        state["blocked"].append(domain)
        _state_save(state)


def blocked_domains() -> set[str]:
    return set(_state_load().get("blocked", []))


def extract_code(subject: str, body: str) -> str | None:
    for text in (subject, body):
        if not text:
            continue
        hits = CODE_RE.findall(text)
        if not hits:
            continue
        if SUBJECT_HINT.search(text):
            return hits[0]
        return hits[-1]
    return None


class Mailbox:
    def __init__(self, address: str, password: str, account_id: str, domain: str):
        self.address = address
        self.password = password
        self.account_id = account_id
        self.domain = domain
        self.token = ""

    def __repr__(self) -> str:
        return f"<Mailbox {self.address}>"


class MailTM:
    def __init__(self, rps: float = 6.0, timeout: float = 25.0):
        self._client = httpx.AsyncClient(base_url=BASE, timeout=timeout)
        self._domains: list[str] = []
        self._rps = rps
        self._lock = asyncio.Lock()
        self._last = 0.0
        self._blocked = blocked_domains()

    async def close(self) -> None:
        await self._client.aclose()

    async def _pace(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = (self._last + 1.0 / self._rps) - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        for attempt in range(4):
            await self._pace()
            try:
                resp = await self._client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                if attempt == 3:
                    raise MailboxError(f"mail.tm transport: {exc}") from exc
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            if resp.status_code == 429:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            return resp
        raise MailboxError("mail.tm rate limited")

    async def domains(self, refresh: bool = False) -> list[str]:
        if self._domains and not refresh:
            return self._domains
        resp = await self._request("GET", "/domains?page=1")
        if resp.status_code != 200:
            raise MailboxError(f"domains {resp.status_code}")
        payload = resp.json()
        items = payload.get("hydra:member") or payload.get("items") or []
        found = [d.get("domain", "") for d in items if d.get("isActive", True)]
        self._domains = [d for d in found if d]
        return self._domains

    async def create(self) -> Mailbox:
        domains = await self.domains(refresh=True)
        if not domains:
            raise MailboxError("mail.tm returned no domains")
        blocked = blocked_domains()
        usable = [d for d in domains if d not in blocked] or domains
        last_error = ""
        for _ in range(6):
            domain = random.choice(usable)
            local = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(12))
            address = f"{local}@{domain}"
            password = secrets.token_urlsafe(18)
            resp = await self._request(
                "POST", "/accounts", json={"address": address, "password": password}
            )
            if resp.status_code in (200, 201):
                data = resp.json()
                return Mailbox(address, password, str(data.get("id", "")), domain)
            last_error = resp.text[:200]
            if resp.status_code == 422:
                block_domain(domain)
                usable = [d for d in usable if d != domain]
                if not usable:
                    raise MailboxError("every mail.tm domain rejected for new accounts")
                continue
            raise MailboxError(f"create {resp.status_code}: {last_error}")
        raise MailboxError(f"create failed: {last_error}")

    async def login(self, box: Mailbox) -> None:
        resp = await self._request(
            "POST", "/token", json={"address": box.address, "password": box.password}
        )
        if resp.status_code != 200:
            raise MailboxError(f"token {resp.status_code}")
        box.token = resp.json().get("token", "")

    async def delete(self, box: Mailbox) -> None:
        if not box.account_id:
            return
        try:
            await self.login(box)
            await self._request(
                "DELETE", f"/accounts/{box.account_id}", headers={"Authorization": f"Bearer {box.token}"}
            )
        except MailboxError:
            pass

    async def messages(self, box: Mailbox) -> list[dict]:
        if not box.token:
            await self.login(box)
        resp = await self._request(
            "GET", "/messages?page=1", headers={"Authorization": f"Bearer {box.token}"}
        )
        if resp.status_code == 401:
            await self.login(box)
            resp = await self._request(
                "GET", "/messages?page=1", headers={"Authorization": f"Bearer {box.token}"}
            )
        if resp.status_code != 200:
            return []
        payload = resp.json()
        return payload.get("hydra:member") or payload.get("items") or []

    async def read(self, box: Mailbox, message_id: str) -> dict:
        resp = await self._request(
            "GET", f"/messages/{message_id}", headers={"Authorization": f"Bearer {box.token}"}
        )
        return resp.json() if resp.status_code == 200 else {}

    async def wait_code(
        self,
        box: Mailbox,
        timeout: float = 240,
        poll: float = 5,
        cancel: asyncio.Event | None = None,
    ) -> str | None:
        deadline = time.monotonic() + timeout
        seen: set[str] = set()
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                return None
            try:
                items = await self.messages(box)
            except MailboxError:
                await asyncio.sleep(poll)
                continue
            for item in items:
                mid = str(item.get("id", ""))
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                full = await self.read(box, mid)
                subject = str(full.get("subject") or item.get("subject") or "")
                body = str(full.get("text") or full.get("intro") or "")
                html = full.get("html")
                if isinstance(html, list):
                    html = " ".join(str(x) for x in html)
                code = extract_code(subject, body + " " + str(html or ""))
                if code:
                    return code
            await asyncio.sleep(poll)
        return None
