"""Signup lane: one identity, one mailbox, one browser context.

The lane is form-driven, not step-numbered. Each tick it inspects the page and
acts on what is actually there: birthday, email, password, captcha, code. That
survives TikTok's A/B layout changes far better than a fixed script.

Success is not inferred from the UI. It is confirmed by
/passport/web/account/info/ returning a user_id for the lane's cookies.
"""

from __future__ import annotations

import asyncio
import random
import re
import time

from playwright.async_api import Page

from . import identity, log, sheet
from .browser import BrowserPool
from .captcha import Solver
from .mailbox import MailTM, Mailbox, MailboxError, block_domain

SIGNUP_URL = "https://www.tiktok.com/signup/phone-or-email/email?lang=en"

EMAIL_SELECTORS = [
    'input[name="email"]',
    'input[type="email"]',
    'input[placeholder*="email" i]',
    'input[autocomplete="email"]',
]
PASSWORD_SELECTORS = [
    'input[name="password"]',
    'input[type="password"]',
    'input[placeholder*="password" i]',
]
CODE_SELECTORS = [
    'input[name="code"]',
    'input[name="verifyCode"]',
    'input[autocomplete="one-time-code"]',
    'input[placeholder*="code" i]',
    'input[placeholder*="verification" i]',
]
SUBMIT_TEXTS = re.compile(r"next|continue|send code|sign up|create account|confirm", re.I)
ERROR_PATTERNS = [
    (re.compile(r"too many (attempts|requests)", re.I), "rate limited"),
    (re.compile(r"try again later", re.I), "rate limited"),
    (re.compile(r"already (registered|exists)", re.I), "email taken"),
    (re.compile(r"(invalid|unsupported|not supported|cannot be used|not allowed).{0,24}(email|domain)", re.I), "domain rejected"),
    (re.compile(r"(email|domain).{0,24}(invalid|unsupported|not supported|cannot be used|not allowed)", re.I), "domain rejected"),
    (re.compile(r"something went wrong", re.I), "site error"),
    (re.compile(r"verification (code )?(is )?(invalid|incorrect|expired)", re.I), "bad code"),
]

MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

INFO_JS = """
async () => {
  try {
    const r = await fetch('/passport/web/account/info/', {
      credentials: 'include',
      headers: { 'Accept': 'application/json' }
    });
    if (!r.ok) return { http: r.status, body: null };
    return { http: r.status, body: await r.json() };
  } catch (e) {
    return { http: 0, body: null };
  }
}
"""


class LaneError(RuntimeError):
    def __init__(self, reason: str, kind: str = "failed"):
        super().__init__(reason)
        self.reason = reason
        self.kind = kind


def cookie_header(cookies: list[dict]) -> str:
    pairs = []
    seen = set()
    for cookie in cookies:
        domain = str(cookie.get("domain", ""))
        if "tiktok.com" not in domain:
            continue
        name = cookie.get("name", "")
        if not name or name in seen:
            continue
        seen.add(name)
        pairs.append(f"{name}={cookie.get('value', '')}")
    return "; ".join(pairs)


def extract_uid(payload: dict | None) -> tuple[str, str]:
    if not isinstance(payload, dict):
        return "", ""
    data = payload.get("data")
    if isinstance(data, dict):
        uid = str(data.get("user_id") or data.get("uid") or "")
        handle = str(data.get("username") or data.get("unique_id") or data.get("screen_name") or "")
        if uid:
            return uid, handle
    return "", ""


class Lane:
    def __init__(
        self,
        index: int,
        cfg: dict,
        pool: BrowserPool,
        mailer: MailTM,
        proxies: list[dict],
        proxy_cursor: list[int],
    ):
        self.index = index
        self.cfg = cfg
        self.pool = pool
        self.mailer = mailer
        self.proxies = proxies
        self.proxy_cursor = proxy_cursor
        self.password = cfg.get("password") or ""
        self.secret = identity.totp_secret()
        self.box: Mailbox | None = None
        self.started = 0.0

    def _log(self, msg: str, level: str = "info") -> None:
        log.say(msg, lane=self.index, level=level)

    async def _pause(self, low: float = 0.25, high: float = 0.7) -> None:
        await asyncio.sleep(random.uniform(low, high))

    async def _first(self, selectors: list[str], timeout_ms: int = 0):
        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            for selector in selectors:
                locator = self.page.locator(selector).first
                try:
                    if await locator.count() and await locator.is_visible():
                        return locator
                except Exception:
                    continue
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.35)

    async def _type(self, locator, text: str) -> None:
        await locator.click()
        await self._pause(0.1, 0.25)
        await self.page.keyboard.type(text, delay=random.uniform(45, 115))
        await self._pause(0.2, 0.5)

    async def _click(self, locator) -> None:
        box = await locator.bounding_box()
        if box:
            x = box["x"] + box["width"] * random.uniform(0.35, 0.65)
            y = box["y"] + box["height"] * random.uniform(0.35, 0.65)
            await self.page.mouse.move(x, y, steps=random.randint(8, 16))
            await self._pause(0.08, 0.2)
            await self.page.mouse.click(x, y)
        else:
            await locator.click()
        await self._pause(0.3, 0.8)

    async def _submit(self) -> bool:
        button = self.page.get_by_role("button", name=SUBMIT_TEXTS).first
        try:
            if await button.count() and await button.is_visible():
                await self._click(button)
                return True
        except Exception:
            pass
        fallback = self.page.locator('button[type="submit"]').first
        try:
            if await fallback.count() and await fallback.is_visible():
                await self._click(fallback)
                return True
        except Exception:
            pass
        return False

    async def _error_text(self) -> str:
        script = """
        () => {
          const nodes = document.querySelectorAll('[role="alert"], [class*="error"], [class*="Error"], [class*="warn"]');
          const out = [];
          for (const n of nodes) {
            const text = (n.innerText || "").trim();
            if (text && text.length < 220) out.push(text);
          }
          return out.join(" | ");
        }
        """
        try:
            return str(await self.page.evaluate(script))
        except Exception:
            return ""

    async def _match_error(self) -> tuple[str, str] | None:
        text = await self._error_text()
        if not text:
            return None
        for pattern, reason in ERROR_PATTERNS:
            if pattern.search(text):
                return reason, text[:160]
        return None

    async def _account_info(self) -> dict | None:
        try:
            result = await self.page.evaluate(INFO_JS)
        except Exception:
            return None
        if not isinstance(result, dict):
            return None
        body = result.get("body")
        return body if isinstance(body, dict) else None

    async def _birthday_fields(self) -> dict:
        fields: dict = {}
        selects = self.page.locator("select")
        count = await selects.count()
        for i in range(count):
            element = selects.nth(i)
            try:
                first = (await element.locator("option").first.inner_text()).strip().lower()
                element_id = (await element.get_attribute("id") or "").lower()
                name = (await element.get_attribute("name") or "").lower()
            except Exception:
                continue
            key = ""
            for candidate, words in (
                ("month", ("month", "mm")),
                ("day", ("day", "dd")),
                ("year", ("year", "yyyy")),
            ):
                if candidate in element_id or candidate in name or first.startswith(words[0]):
                    key = candidate
                    break
            if key and key not in fields:
                fields[key] = element
        return fields

    async def _set_birthday(self, fields: dict) -> None:
        month = random.randint(1, 12)
        day = random.randint(1, 28)
        year = random.randint(1990, 2002)
        for key, value in (("month", month), ("day", day), ("year", year)):
            element = fields.get(key)
            if element is None:
                continue
            try:
                await element.select_option(value=str(value))
            except Exception:
                try:
                    await element.select_option(label=str(value))
                except Exception:
                    try:
                        await element.select_option(index=value)
                    except Exception:
                        pass
            await asyncio.sleep(random.uniform(0.15, 0.4))
        self._log(f"birthday {year}-{month:02d}-{day:02d}")

    async def _choose_email_tab(self) -> None:
        """Some builds land on a chooser or login first. Prefer the email path."""
        if "/login" in self.page.url:
            for text in ("Sign up", "Sign up now"):
                link = self.page.get_by_text(text, exact=True).first
                try:
                    if await link.count() and await link.is_visible():
                        await self._click(link)
                        self._log(f"tab · {text}")
                        await self._pause(0.8, 1.5)
                        break
                except Exception:
                    continue
        for text in ("Use email", "Continue with email", "Sign up with email", "Email"):
            link = self.page.get_by_text(text, exact=False).first
            try:
                if await link.count() and await link.is_visible():
                    await self._click(link)
                    self._log(f"tab · {text}")
                    await self._pause(0.6, 1.2)
                    return
            except Exception:
                continue

    async def _dismiss_cookies(self) -> None:
        script = """
        () => {
          const banner = document.querySelector('tiktok-cookie-banner');
          if (banner && banner.shadowRoot) {
            const buttons = banner.shadowRoot.querySelectorAll('button');
            for (const b of buttons) {
              if (/accept|allow|agree|got it/i.test(b.textContent || '')) { b.click(); return true; }
            }
          }
          return false;
        }
        """
        try:
            await self.page.evaluate(script)
        except Exception:
            pass

    async def _solve_captcha(self) -> None:
        mode = self.cfg["captcha"].get("mode", "auto")
        if mode == "off":
            return
        solver = Solver(self.page, self.cfg, log_fn=lambda m: self._log(m))
        if not await solver.present():
            return
        result = await solver.solve()
        if result == "absent":
            result = "unsupported"
        self._log(f"captcha · {result}", "ok" if result == "solved" else "warn")
        if result == "solved":
            return
        if mode == "manual":
            self._log("captcha · solve it in the browser window", "warn")
            if not self.cfg["browser"].get("headless"):
                await asyncio.to_thread(input, "  press Enter once solved... ")
                return
        raise LaneError(f"captcha {result}", "captcha")

    async def _code_boxes(self) -> list:
        locator = self.page.locator('input[maxlength="1"]')
        try:
            count = await locator.count()
        except Exception:
            return []
        if count < 4:
            return []
        return [locator.nth(i) for i in range(min(count, 8))]

    async def _enter_code(self, field, code: str) -> None:
        boxes = await self._code_boxes()
        if len(boxes) >= 4:
            for box, digit in zip(boxes, code):
                try:
                    await box.click()
                    await self.page.keyboard.type(digit, delay=random.uniform(60, 140))
                except Exception:
                    break
            return
        await self._type(field, code)

    async def _wait_code(self) -> str:
        assert self.box is not None
        timeout = float(self.cfg["mailbox"].get("code_timeout", 240))
        poll = float(self.cfg["mailbox"].get("poll_seconds", 5))
        self._log(f"waiting for code · {self.box.address}")
        code = await self.mailer.wait_code(self.box, timeout=timeout, poll=poll)
        if not code:
            raise LaneError("no code in mailbox", "code")
        self._log(f"code {code}", "ok")
        return code

    async def _finish(self) -> None:
        payload = await self._account_info()
        uid, handle = extract_uid(payload)
        if not uid:
            uid, handle = await self._scrape_uid()
        cookies = await self.page.context.cookies()
        header = cookie_header(cookies)
        if not uid or not header:
            raise LaneError("session not confirmed", "verify")

        added = sheet.upsert(self.cfg["sheet"], uid, self.password, self.secret, header)
        label = f"@{handle}" if handle else uid
        verb = "saved" if added else "updated"
        self._log(f"{verb} · {label} · {len(cookies)} cookies", "ok")

    async def _scrape_uid(self) -> tuple[str, str]:
        script = """
        () => {
          try {
            const node = document.querySelector('#__UNIVERSAL_DATA_FOR_REHYDRATION__');
            if (node) {
              const data = JSON.parse(node.textContent || '{}');
              const scope = data.__DEFAULT_SCOPE__ || {};
              const detail = scope['webapp.user-detail'] || {};
              const user = (detail.userInfo || {}).user || {};
              if (user.id) return { id: String(user.id), handle: String(user.uniqueId || '') };
            }
          } catch (e) {}
          try {
            const match = document.documentElement.innerHTML.match(/"userInfo":\\{"user":\\{"id":"(\\d+)"/);
            if (match) return { id: match[1], handle: '' };
          } catch (e) {}
          return { id: '', handle: '' };
        }
        """
        try:
            result = await self.page.evaluate(script)
        except Exception:
            return "", ""
        if isinstance(result, dict):
            return str(result.get("id") or ""), str(result.get("handle") or "")
        return "", ""

    async def run(self) -> None:
        self.started = time.monotonic()
        self.box = await self.mailer.create()
        self.password = self.password or identity.password()
        self._log(f"mailbox {self.box.address}")

        proxy = None
        if self.proxies:
            proxy = self.proxies[self.proxy_cursor[0] % len(self.proxies)]
            self.proxy_cursor[0] += 1

        lane = await self.pool.new_lane(proxy)
        self.page: Page = lane.page
        try:
            await self._drive()
        finally:
            try:
                await lane.context.close()
            except Exception:
                pass

    async def _drive(self) -> None:
        page = self.page
        await page.goto(SIGNUP_URL, wait_until="domcontentloaded")
        await self._pause(1.2, 2.2)
        await self._dismiss_cookies()
        await self._choose_email_tab()

        deadline = time.monotonic() + 420
        last_action = ""
        action_time = 0.0
        code_requested = False
        code_tries = 0

        while time.monotonic() < deadline:
            info = await self._account_info()
            uid, _ = extract_uid(info)
            if uid:
                await self._finish()
                return

            error = await self._match_error()
            if error:
                reason, text = error
                if reason == "domain rejected" and self.box:
                    block_domain(self.box.domain)
                raise LaneError(f"{reason}: {text}", reason)

            solver_probe = Solver(page, self.cfg)
            if await solver_probe.present():
                await self._solve_captcha()
                action_time = time.monotonic()
                continue

            code_field = await self._first(CODE_SELECTORS)
            if code_field is not None:
                if time.monotonic() - action_time < 1.2:
                    await self._pause(0.3, 0.6)
                    continue
                if not code_requested:
                    code_requested = True
                code = await self._wait_code()
                await self._enter_code(code_field, code)
                if await self._submit():
                    self._log("code submitted")
                await asyncio.sleep(4)
                action_time = time.monotonic()
                code_tries += 1
                if code_tries >= 3:
                    raise LaneError("code rejected 3x", "code")
                continue

            email_field = await self._first(EMAIL_SELECTORS)
            if email_field is not None:
                value = await email_field.input_value()
                if not value and self.box is not None:
                    await self._type(email_field, self.box.address)
                    self._log("email filled")
                submit = await self._submit()
                if not submit:
                    await self._pause(0.4, 0.9)
                action_time = time.monotonic()
                continue

            password_field = await self._first(PASSWORD_SELECTORS)
            if password_field is not None:
                value = await password_field.input_value()
                if not value:
                    await self._type(password_field, self.password)
                    self._log("password filled")
                submit = await self._submit()
                if not submit:
                    await self._pause(0.4, 0.9)
                action_time = time.monotonic()
                continue

            birthday = await self._birthday_fields()
            if len(birthday) == 3:
                await self._set_birthday(birthday)
                if await self._submit():
                    self._log("birthday submitted")
                action_time = time.monotonic()
                continue

            if last_action != "idle":
                await self._submit()
                last_action = "idle"
                action_time = time.monotonic()
                await self._pause(1.0, 1.8)
                continue

            await asyncio.sleep(0.8)

        raise LaneError("lane timed out", "timeout")


class Runner:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.pool = BrowserPool(cfg)
        self.mailer = MailTM()
        self.proxies = []
        self.proxy_cursor = [0]
        self.live = 0
        self.failed = 0
        self.attempts = 0
        self.target = 0
        self.started = 0.0
        self.stop = asyncio.Event()

    async def _one(self, index: int, sem: asyncio.Semaphore) -> bool:
        async with sem:
            if self.stop.is_set():
                return False
            lane = Lane(index, self.cfg, self.pool, self.mailer, self.proxies, self.proxy_cursor)
            try:
                await lane.run()
            except LaneError as exc:
                self.failed += 1
                log.say(f"failed · {exc.reason}", lane=index, level="warn")
                return False
            except MailboxError as exc:
                self.failed += 1
                log.say(f"mailbox · {exc}", lane=index, level="err")
                return False
            except Exception as exc:  # renderer gone, nav crash, anything
                self.failed += 1
                log.say(f"crashed · {type(exc).__name__}: {str(exc)[:120]}", lane=index, level="err")
                return False
            self.live += 1
            elapsed = int(time.monotonic() - self.started)
            log.say(
                f"live {self.live}/{self.target} · {elapsed // 60:02d}:{elapsed % 60:02d}",
                level="ok",
            )
            return True

    async def run(self, target: int) -> None:
        self.target = target
        self.started = time.monotonic()
        await self.pool.start()
        lanes = max(1, int(self.cfg["lanes"]))
        sem = asyncio.Semaphore(lanes)
        budget = min(1_000_000, target * 10 + 10)
        log.say(f"target {target} · lanes {lanes} · budget {budget}")

        tasks: set[asyncio.Task] = set()
        next_index = 0
        try:
            while self.live < target and self.attempts < budget and not self.stop.is_set():
                while len(tasks) < lanes and self.attempts < budget and self.live < target:
                    self.attempts += 1
                    next_index += 1
                    task = asyncio.create_task(self._one(next_index, sem))
                    tasks.add(task)
                if not tasks:
                    break
                done, tasks = await asyncio.wait(
                    tasks, timeout=30, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                if not done and tasks:
                    elapsed = int(time.monotonic() - self.started)
                    log.say(
                        f"live {self.live}/{target} · failed {self.failed} · "
                        f"attempts {self.attempts}/{budget} · {elapsed // 60:02d}:{elapsed % 60:02d}"
                    )
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.pool.stop()
            await self.mailer.close()

        elapsed = int(time.monotonic() - self.started)
        log.say(
            f"done · live {self.live}/{target} · failed {self.failed} · "
            f"{elapsed // 60:02d}:{elapsed % 60:02d}",
            level="ok" if self.live >= target else "warn",
        )


def load_proxies(path: str) -> list[dict]:
    from .browser import load_proxies as _load

    return _load(path)
