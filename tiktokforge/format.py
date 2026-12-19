"""Account line formatter.

Accepts, per line:
    uid|pass|2fa|cookies
    uid|pass|cookies
    uid-pass-2fa-cookies
    uid-pass-cookies

Hyphen form is disambiguated by where the cookie payload starts: a cookie name
(`sessionid=`, `sid_tt=`, ...) at the start of the string or right after `-`/`;`.
Everything between the second hyphen and that point is the 2FA secret.
"""

from __future__ import annotations

import re

COOKIE_MARKERS = ("sessionid=", "sessionid_ss=", "sid_tt=", "tt_chain_token=", "sid_guard=")

COOKIE_NAMES = (
    "sessionid",
    "sessionid_ss",
    "sid_tt",
    "tt_chain_token",
    "sid_guard",
    "uid_tt",
    "uid_tt_ss",
    "msToken",
    "passport_csrf_token",
    "ttwid",
)

_COOKIE_START = re.compile(
    r"(?:^|[;\-])((?:" + "|".join(COOKIE_NAMES) + r")=)", re.IGNORECASE
)


def _clean(value: str) -> str:
    return (value or "").strip().strip('"').strip("'")


def _cookie_start(value: str) -> int | None:
    match = _COOKIE_START.search(value)
    if not match:
        return None
    return match.start(1)


def parse_line(line: str) -> tuple[str, str, str, str] | None:
    raw = _clean(line)
    if not raw or raw.startswith("#"):
        return None

    if "|" in raw:
        parts = [p.strip() for p in raw.split("|")]
        parts = [p for p in parts if p]
        if len(parts) == 4:
            uid, pw, twofa, cookies = parts
        elif len(parts) == 3:
            uid, pw, cookies = parts
            twofa = ""
        else:
            return None
        if not uid or not cookies:
            return None
        return uid, pw, twofa, cookies

    i = raw.find("-")
    j = raw.find("-", i + 1) if i >= 0 else -1
    if i <= 0 or j <= i + 1:
        return None
    uid, pw, rest = raw[:i].strip(), raw[i + 1 : j].strip(), raw[j + 1 :].strip()
    if not uid or not pw or not rest:
        return None

    if _cookie_start(rest) == 0:
        twofa, cookies = "", rest
    else:
        k = rest.find("-")
        if k <= 0:
            return None
        twofa, cookies = rest[:k].strip(), rest[k + 1 :].strip()
    if not cookies:
        return None
    return uid, pw, twofa, cookies


def parse_text(text: str) -> tuple[list[tuple[str, str, str, str]], int]:
    rows: list[tuple[str, str, str, str]] = []
    skipped = 0
    for line in text.splitlines():
        parsed = parse_line(line)
        if parsed:
            rows.append(parsed)
        elif _clean(line):
            skipped += 1
    return rows, skipped


def parse_file(path) -> tuple[list[tuple[str, str, str, str]], int]:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return parse_text(fh.read())
