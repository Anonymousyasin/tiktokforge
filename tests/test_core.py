import asyncio
import tempfile
from pathlib import Path

import httpx

from tiktokforge import format as account_format
from tiktokforge import identity, sheet
from tiktokforge.checker import DEAD, LIVE, UNKNOWN, check_one, classify


def test_password_shape():
    pw = identity.password(14)
    assert len(pw) == 14
    assert pw.isalnum()
    assert any(c.isupper() for c in pw)
    assert any(c.islower() for c in pw)
    assert any(c.isdigit() for c in pw)


def test_password_unique():
    assert identity.password() != identity.password()


def test_totp_secret():
    secret = identity.totp_secret()
    assert len(secret) >= 16
    assert secret == secret.upper()
    assert secret.isalnum()
    assert "=" not in secret


def test_format_pipe_four():
    row = account_format.parse_line("123|pw|SECRET|sessionid=a; sid_tt=b")
    assert row == ("123", "pw", "SECRET", "sessionid=a; sid_tt=b")


def test_format_pipe_three():
    row = account_format.parse_line("123|pw|sessionid=a; sid_tt=b")
    assert row == ("123", "pw", "", "sessionid=a; sid_tt=b")


def test_format_hyphen_four():
    row = account_format.parse_line("123-pw-SECRET-sessionid=a; sid_tt=b")
    assert row == ("123", "pw", "SECRET", "sessionid=a; sid_tt=b")


def test_format_hyphen_three():
    row = account_format.parse_line("123-pw-sessionid=a; sid_tt=b")
    assert row == ("123", "pw", "", "sessionid=a; sid_tt=b")


def test_format_cookie_with_dashes():
    cookies = "sessionid=a-b-c; tt_chain_token=zzz"
    row = account_format.parse_line(f"123-pw-{cookies}")
    assert row == ("123", "pw", "", cookies)


def test_format_hyphen_secret_without_cookie_marker():
    # 2FA secret is not itself cookie-shaped, so the 4-field split holds
    row = account_format.parse_line("123-pw-AAA-BBB-sessionid=real")
    assert row == ("123", "pw", "AAA", "BBB-sessionid=real")


def test_format_rejects_noise():
    assert account_format.parse_line("") is None
    assert account_format.parse_line("garbage") is None
    assert account_format.parse_line("123") is None


def test_format_text_counts():
    rows, skipped = account_format.parse_text("1|a|b|c\n\nnoise\n2|a|b|c\n")
    assert len(rows) == 2
    assert skipped == 1


def test_sheet_upsert_dedupe_remove():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "Accounts.xlsx"
        assert sheet.upsert(target, "1", "pw", "sec", "sessionid=x") is True
        assert sheet.upsert(target, "1", "pw2", "sec2", "sessionid=y") is False
        rows = sheet.read(target)
        assert rows == [["1", "pw2", "sec2", "sessionid=y"]]
        assert sheet.remove(target, {"1"}) == 1
        assert sheet.read(target) == []


def test_sheet_append_dedupes():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "Accounts.xlsx"
        added = sheet.append(target, [["1", "a", "b", "sessionid=x"], ["2", "c", "d", "sessionid=y"]])
        assert added == 2
        added = sheet.append(target, [["2", "c2", "d2", "sessionid=z"], ["3", "e", "f", "sessionid=w"]])
        assert added == 1
        rows = {r[0]: r for r in sheet.read(target)}
        assert rows["2"][1] == "c2"
        assert rows["3"][1] == "e"


def test_classify_live():
    assert classify(200, {"data": {"user_id": "42"}, "message": "success"}) == LIVE


def test_classify_dead_login_message():
    assert classify(200, {"data": {}, "message": "user not login"}) == DEAD


def test_classify_dead_status_code():
    assert classify(200, {"data": {"status_code": 2053}, "message": "error"}) == DEAD


def test_classify_dead_session_expired():
    # literal response captured from TikTok with a bogus sessionid
    body = {
        "data": {
            "description": "session expired, please sign in again",
            "error_code": 13,
            "name": "session_expired",
        },
        "message": "error",
    }
    assert classify(200, body) == DEAD


def test_classify_dead_beat_payload():
    body = {
        "data": {"error_code": 401, "error_name": "session_expired", "user_id_str": "0"},
        "message": "error",
    }
    assert classify(200, body) == DEAD


def test_classify_dead_401():
    assert classify(401, None) == DEAD


def test_classify_unknown_500():
    assert classify(500, None) == UNKNOWN


def test_classify_unknown_transport():
    assert classify(0, None, transport_ok=False) == UNKNOWN


def test_check_one_live():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "account/info" in str(request.url)
        assert "sessionid=abc" in request.headers.get("cookie", "")
        return httpx.Response(200, json={"data": {"user_id": "7", "username": "dj"}, "message": "success"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await check_one(client, "7", "sessionid=abc")

    verdict = asyncio.run(go())
    assert verdict.status == LIVE
    assert verdict.username == "dj"


def test_check_one_dead():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {"description": "session expired, please sign in again", "error_code": 13, "name": "session_expired"},
                "message": "error",
            },
        )

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await check_one(client, "7", "sessionid=abc")

    verdict = asyncio.run(go())
    assert verdict.status == DEAD
    assert "session expired" in verdict.reason


def test_check_one_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await check_one(client, "7", "sessionid=abc")

    assert asyncio.run(go()).status == UNKNOWN


def test_check_one_empty_cookies():
    async def go():
        async with httpx.AsyncClient() as client:
            return await check_one(client, "7", "")

    assert asyncio.run(go()).status == DEAD
