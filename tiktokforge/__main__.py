"""CLI entry. Bare invocation opens the menu; subcommands run headless."""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
import time
from pathlib import Path

from . import __version__, config, identity, log, sheet
from . import format as account_format
from .checker import DEAD, LIVE, UNKNOWN, check_rows

BANNER = f"TikTokForge {__version__} · creator + checker"


def resolve_sheet(raw: str) -> Path:
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    direct = Path.cwd() / path
    if direct.exists():
        return direct
    if len(path.parts) == 1:
        nested = Path.cwd() / "Accounts" / path.name
        if nested.exists():
            return nested
    return direct


def _prompt(text: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        raw = input(f"{text}{suffix}: ").strip()
    except EOFError:
        return default
    return raw or default


def _fmt_duration(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 60:02d}:{total % 60:02d}"


# ---------------------------------------------------------------- run


def cmd_run(args, cfg: dict) -> int:
    try:
        from .signup import Runner, load_proxies
    except ModuleNotFoundError as exc:
        log.say(
            f"create lanes need desktop Linux with Playwright ({exc.name} missing here) · "
            "run ./tiktokforge.sh setup on a Linux box",
            level="err",
        )
        return 3

    target = args.target
    if target is None:
        raw = _prompt("accounts to create", str(cfg.get("target", 100)))
        target = int(raw) if raw.isdigit() else 100
    if target < 1 or target > 9_999_999:
        print("target must be 1..9999999")
        return 2

    cfg["target"] = target
    if args.lanes:
        cfg["lanes"] = max(1, min(64, args.lanes))
    if args.sheet:
        cfg["sheet"] = str(resolve_sheet(args.sheet))
    if args.password is not None:
        cfg["password"] = args.password
    if args.captcha:
        cfg["captcha"]["mode"] = args.captcha
    if args.headed:
        cfg["browser"]["headless"] = False
    if args.headless:
        cfg["browser"]["headless"] = True
    if args.proxy:
        cfg["browser"]["proxy_file"] = args.proxy

    import os

    if cfg["browser"].get("headless") is False and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        log.say("headed mode without a display · use xvfb-run or drop --headed", level="warn")
    if cfg["captcha"]["mode"] == "manual" and cfg["browser"].get("headless") is not False:
        log.say("manual captcha needs a visible browser · use --headed", level="warn")

    proxies = load_proxies(cfg["browser"].get("proxy_file", ""))
    log.banner(BANNER)
    log.say(f"sheet {cfg['sheet']}")
    log.say(f"lanes {cfg['lanes']} · captcha {cfg['captcha']['mode']} · proxies {len(proxies)}")

    runner = Runner(cfg)
    runner.proxies = proxies
    try:
        asyncio.run(runner.run(target))
    except KeyboardInterrupt:
        log.say("interrupted · rows already written are kept", level="warn")
    except Exception as exc:
        message = str(exc)
        if "Executable doesn't exist" in message or "playwright install" in message:
            log.say("chromium missing · run ./tiktokforge.sh setup", level="err")
            return 3
        raise
    return 0 if runner.live >= target else 1


# ---------------------------------------------------------------- check


def cmd_check(args, cfg: dict) -> int:
    path = resolve_sheet(args.sheet or cfg["sheet"])
    if not path.exists():
        print(f"sheet not found: {path}")
        return 2
    rows = sheet.read(path)
    if not rows:
        print("sheet has no account rows")
        return 0
    workers = args.workers or int(cfg["checker"].get("workers", 16))
    remove_dead = not args.keep_dead and bool(cfg["checker"].get("remove_dead", True))
    log.banner(BANNER)
    log.say(f"checking {len(rows)} rows · workers {workers}")

    started = time.monotonic()
    counts = {LIVE: 0, DEAD: 0, UNKNOWN: 0}

    def progress(verdict) -> None:
        counts[verdict.status] = counts.get(verdict.status, 0) + 1
        level = "ok" if verdict.status == LIVE else ("warn" if verdict.status == UNKNOWN else "info")
        log.say(f"{verdict.uid} · {verdict.status} · {verdict.reason}", level=level)

    verdicts = asyncio.run(check_rows(rows, workers=workers, progress=progress))
    dead_uids = {v.uid for v in verdicts if v.status == DEAD}
    removed = sheet.remove(path, dead_uids) if remove_dead and dead_uids else 0

    log.say(
        f"checked {len(verdicts)} · live {counts[LIVE]} · dead {counts[DEAD]} · "
        f"unknown {counts[UNKNOWN]} · removed {removed} · {_fmt_duration(time.monotonic() - started)}",
        level="ok",
    )

    watch = args.watch or int(cfg["checker"].get("watch_seconds", 0))
    if watch > 0:
        log.say(f"watching · next pass in {watch}s")
        try:
            time.sleep(watch)
            return cmd_check(args, cfg)
        except KeyboardInterrupt:
            return 0
    return 0


# ---------------------------------------------------------------- format


def cmd_format(args, cfg: dict) -> int:
    path = resolve_sheet(args.sheet or cfg["sheet"])
    if args.text:
        parsed, skipped = account_format.parse_text(args.text)
    elif args.file:
        parsed, skipped = account_format.parse_file(args.file)
    else:
        print("give a file or --text")
        return 2
    if not parsed:
        print(f"nothing parsed · skipped {skipped}")
        return 1
    added = sheet.append(path, [list(row) for row in parsed])
    log.say(f"formatted {len(parsed)} · added {added} · skipped {skipped}", level="ok")
    log.say(f"sheet {path}")
    return 0


# ---------------------------------------------------------------- config


def cmd_config(args, cfg: dict) -> int:
    if not args.pairs:
        print(config.CONFIG_PATH)
        print(config.save(cfg))
        return 0
    for pair in args.pairs:
        if "=" not in pair:
            print(f"expected key=value, got {pair}")
            return 2
        key, value = pair.split("=", 1)
        config.set_value(cfg, key, value)
    path = config.save(cfg)
    log.say(f"saved {path}", level="ok")
    return 0


# ---------------------------------------------------------------- selftest


def cmd_test(_args, _cfg: dict) -> int:
    failures = 0

    def check(name: str, condition: bool) -> None:
        nonlocal failures
        if not condition:
            failures += 1
        print(f"{'PASS' if condition else 'FAIL'}  {name}")

    pw = identity.password(14)
    check("password length", len(pw) == 14)
    check("password alnum", pw.isalnum())
    check("password classes", any(c.isupper() for c in pw) and any(c.islower() for c in pw) and any(c.isdigit() for c in pw))
    secret = identity.totp_secret()
    check("totp base32", len(secret) >= 16 and secret.isupper() and secret.isalnum())

    rows, skipped = account_format.parse_text(
        "111|pw1|SECRET1|sessionid=aaa; sid_tt=bbb\n"
        "222|pw2|sessionid=ccc; sid_tt=ddd\n"
        "333-pw3-SECRET3-sessionid=eee; sid_tt=fff\n"
        "444-pw4-sessionid=ggg; sid_tt=hhh\n"
        "garbage line\n"
    )
    check("format parsed 4", len(rows) == 4)
    check("format skipped 1", skipped == 1)
    check("pipe 4", rows[0] == ("111", "pw1", "SECRET1", "sessionid=aaa; sid_tt=bbb"))
    check("pipe 3", rows[1] == ("222", "pw2", "", "sessionid=ccc; sid_tt=ddd"))
    check("hyphen 4", rows[2] == ("333", "pw3", "SECRET3", "sessionid=eee; sid_tt=fff"))
    check("hyphen 3", rows[3] == ("444", "pw4", "", "sessionid=ggg; sid_tt=hhh"))

    from .checker import classify

    check("classify live", classify(200, {"data": {"user_id": "7"}}) == LIVE)
    check("classify dead", classify(200, {"data": {}, "message": "user not login"}) == DEAD)
    check("classify 401", classify(401, None) == DEAD)
    check("classify 502", classify(502, None) == UNKNOWN)
    check("classify transport", classify(0, None, transport_ok=False) == UNKNOWN)

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "Accounts.xlsx"
        check("sheet add", sheet.upsert(target, "1", "pw", "sec", "sessionid=x"))
        check("sheet dedupe", sheet.upsert(target, "1", "pw2", "sec2", "sessionid=y") is False)
        check("sheet read", sheet.read(target)[0][0] == "1")
        check("sheet remove", sheet.remove(target, {"1"}) == 1)
        check("sheet empty", sheet.read(target) == [])

    print("all good" if failures == 0 else f"{failures} failed")
    return 0 if failures == 0 else 1


# ---------------------------------------------------------------- menu


def menu(cfg: dict) -> int:
    while True:
        print()
        log.banner(BANNER)
        print("  1  create accounts")
        print("  2  check accounts")
        print("  3  format account lines")
        print("  4  settings")
        print("  0  exit")
        choice = _prompt("choose", "1")
        if choice == "0":
            return 0
        if choice == "1":
            raw = _prompt("how many", str(cfg.get("target", 100)))
            args = argparse.Namespace(
                target=int(raw) if raw.isdigit() else 100,
                lanes=None,
                sheet=None,
                password=None,
                captcha=None,
                headed=False,
                headless=False,
                proxy=None,
            )
            cmd_run(args, cfg)
        elif choice == "2":
            args = argparse.Namespace(sheet=None, workers=None, keep_dead=False, watch=0)
            cmd_check(args, cfg)
        elif choice == "3":
            raw = _prompt("file with account lines", "")
            if raw:
                args = argparse.Namespace(file=raw, text=None, sheet=None)
                cmd_format(args, cfg)
        elif choice == "4":
            print(f"config {config.CONFIG_PATH}")
            print(f"sheet  {cfg['sheet']}")
            print(f"lanes  {cfg['lanes']}")
            raw = _prompt("set key=value (blank to skip)", "")
            if raw:
                args = argparse.Namespace(pairs=raw.split())
                cmd_config(args, cfg)


# ---------------------------------------------------------------- entry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tiktokforge", description=BANNER)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="create accounts")
    run.add_argument("-n", "--target", type=int, default=None)
    run.add_argument("-l", "--lanes", type=int, default=None)
    run.add_argument("--sheet", default=None)
    run.add_argument("--password", default=None)
    run.add_argument("--captcha", choices=["auto", "manual", "off"], default=None)
    run.add_argument("--headed", action="store_true")
    run.add_argument("--headless", action="store_true")
    run.add_argument("--proxy", default=None)

    check = sub.add_parser("check", help="classify live/dead and drop dead rows")
    check.add_argument("--sheet", default=None)
    check.add_argument("--workers", type=int, default=None)
    check.add_argument("--keep-dead", action="store_true")
    check.add_argument("--watch", type=int, default=0)

    fmt = sub.add_parser("format", help="append formatted account lines")
    fmt.add_argument("file", nargs="?", default=None)
    fmt.add_argument("--text", default=None)
    fmt.add_argument("--sheet", default=None)

    conf = sub.add_parser("config", help="show or set config")
    conf.add_argument("pairs", nargs="*")

    sub.add_parser("test", help="offline selftest")
    sub.add_parser("menu", help="interactive menu")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = config.load()

    if args.command is None or args.command == "menu":
        try:
            return menu(cfg)
        except KeyboardInterrupt:
            print()
            return 0
    if args.command == "run":
        return cmd_run(args, cfg)
    if args.command == "check":
        return cmd_check(args, cfg)
    if args.command == "format":
        return cmd_format(args, cfg)
    if args.command == "config":
        return cmd_config(args, cfg)
    if args.command == "test":
        return cmd_test(args, cfg)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
