# tiktokforge

TikTok account creator + checker CLI. Playwright lanes, mail.tm mailboxes,
local captcha solving, `Accounts.xlsx` output with the same
`UID - Pass - 2Fa - Cookies` shape LiteForge uses.

## Install

One command, self-bootstrapping:

```bash
./tiktokforge.sh setup
```

That creates `~/.tiktokforge/venv`, installs dependencies, and downloads
Playwright Chromium. Re-run with `./tiktokforge.sh update` to pull the latest
build from the release.

## Use

```bash
./tiktokforge.sh              # menu
./tiktokforge.sh run -n 50 -l 4
./tiktokforge.sh check
./tiktokforge.sh format lines.txt
./tiktokforge.sh test         # offline selftest
```

Menu mode mirrors LiteForge: create, check, format, settings.

## What runs where

| piece | detail |
|---|---|
| signup | `www.tiktok.com/signup/phone-or-email/email`, form-driven lane loop |
| mailbox | mail.tm, domain rotation with a learned blocklist at `~/.tiktokforge/mail_domains.json` |
| captcha | local OpenCV: slide gap match + rotate correlation; icon grids fall back to manual |
| success test | `/passport/web/account/info/` returns `user_id` for the lane cookies |
| checker | same endpoint; payload → live, explicit rejection → dead, transport failure → unknown |
| sheet | `Accounts/Accounts.xlsx`, dedupe by UID, atomic rewrite, dead rows removed |
| 2FA column | generated base32 secret (TikTok has no TOTP on fresh web accounts) |

## Flags

```
run    -n target   -l lanes   --sheet path   --password pw
       --captcha auto|manual|off   --headed   --headless   --proxy file
check  --sheet path  --workers 16  --keep-dead  --watch seconds
format FILE | --text "uid-pass-cookies"
config key=value ...
```

Proxy file lines: `host:port` or `host:port:user:pass`.

## Where it runs

| host | what works |
|---|---|
| Linux desktop / VPS (glibc, x86_64 or arm64) | everything, including browser lanes |
| Android userspace / Termux (bionic) | `check`, `format`, `config`, `test` — Playwright Chromium does not run there |

`run` needs desktop Chromium, so it belongs on a Linux box. `check`,
`format`, and `test` only need Python + httpx + openpyxl and run anywhere.

## Notes

- Headed mode is better against TikTok. On a server without a display:
  `xvfb-run -a ./tiktokforge.sh run ...`.
- Signup email domains are the main failure source. mail.tm domains get
  blacklisted in waves; the runner rotates and records rejections.
- TikTok ships new captcha builds. Slide and rotate are handled locally;
  anything else pauses in manual mode or backs the lane off in auto mode.
- A dead session answers `/passport/web/account/info/` with HTTP 200 and
  `{"data":{"error_code":13,"name":"session_expired"},"message":"error"}`.
  The checker reads that as `dead`; only transport/5xx failures are `unknown`.
