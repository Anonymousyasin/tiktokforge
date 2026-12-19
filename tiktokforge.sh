#!/bin/sh
# tiktokforge launcher — self-bootstrapping.
# Usage: ./tiktokforge.sh [run|check|format|config|test|menu] [args...]
#        ./tiktokforge.sh setup      install full runtime + browser
#        ./tiktokforge.sh update     refresh source from the latest release
#
# Browser commands (run/menu/setup) need desktop Linux. check/format/config/test
# only need Python + httpx + openpyxl and also run on Android/Termux.

# /bin/sh on Android is mksh; re-exec under bash for the rest of this file.
if [ -z "${BASH_VERSION:-}" ]; then
    exec bash "$0" "$@"
fi
set -euo pipefail

REPO="${REPO:-Anonymousyasin/tiktokforge}"
TAG="${TAG:-latest}"
APP_DIR="${TIKTOKFORGE_HOME:-$HOME/.tiktokforge}"
SRC_DIR="$APP_DIR/src"
VENV_DIR="$APP_DIR/venv"
PY="$VENV_DIR/bin/python"
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"

say() { printf '  %s\n' "$*" >&2; }
die() { printf '  error: %s\n' "$*" >&2; exit 1; }

find_python() {
    for candidate in python3 python3.12 python3.11 python3.10 python; do
        if command -v "$candidate" >/dev/null 2>&1; then
            if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then
                echo "$candidate"
                return 0
            fi
        fi
    done
    return 1
}

ensure_source() {
    if [ "${UPDATE:-0}" != "1" ] && [ -f "$SELF_DIR/tiktokforge/__main__.py" ]; then
        mkdir -p "$SRC_DIR"
        cp -r "$SELF_DIR/tiktokforge" "$SELF_DIR/requirements.txt" \
              "$SELF_DIR/requirements-core.txt" "$SELF_DIR/pyproject.toml" "$SRC_DIR/" 2>/dev/null || true
        if [ -f "$SRC_DIR/tiktokforge/__main__.py" ]; then
            say "source   local checkout"
            return 0
        fi
    fi
    if [ "${UPDATE:-0}" != "1" ] && [ -f "$SRC_DIR/tiktokforge/__main__.py" ]; then
        return 0
    fi
    mkdir -p "$APP_DIR"
    local url="https://github.com/$REPO/releases/download/$TAG/tiktokforge-source.tar.gz"
    say "fetch    $url"
    curl -fL --retry 3 --connect-timeout 20 -o "$APP_DIR/source.tar.gz" "$url" \
        || die "could not fetch source (no network or release not published yet)"
    rm -rf "$SRC_DIR"
    mkdir -p "$SRC_DIR"
    tar -xzf "$APP_DIR/source.tar.gz" -C "$SRC_DIR" || die "bad source archive"
    rm -f "$APP_DIR/source.tar.gz"
}

ensure_venv() {
    local full="$1"
    if [ ! -x "$PY" ]; then
        local py
        py="$(find_python)" || die "python 3.10+ not found"
        say "venv     $VENV_DIR ($py)"
        "$py" -m venv "$VENV_DIR" || die "could not create venv (install python3-venv)"
    fi
    local req="$SRC_DIR/requirements-core.txt"
    local kind="core"
    if [ "$full" = "1" ]; then
        req="$SRC_DIR/requirements.txt"
        kind="full"
    fi
    local sum
    sum="$(md5sum "$req" 2>/dev/null | cut -d' ' -f1 || echo none)"
    local marker="$APP_DIR/.deps-$kind-$sum"
    if [ ! -f "$marker" ]; then
        say "deps     installing ($kind)"
        "$PY" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
        if ! "$PY" -m pip install --quiet -r "$req"; then
            if [ "$full" = "1" ]; then
                die "pip install failed — browser lanes need desktop Linux (glibc); on Android only check/format/config/test run"
            fi
            die "pip install failed"
        fi
        touch "$marker"
    fi
}

ensure_browser() {
    if "$PY" - <<'PY' >/dev/null 2>&1
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    path = p.chromium.executable_path
    import os
    raise SystemExit(0 if path and os.path.exists(path) else 1)
PY
    then
        return 0
    fi
    say "browser  installing chromium (~170 MB, one time)"
    "$PY" -m playwright install chromium || die "playwright install failed"
    if [ "$(id -u)" = "0" ]; then
        "$PY" -m playwright install-deps chromium >/dev/null 2>&1 || true
    fi
}

# Browser deps are optional for the menu: install them when this host has
# wheels, otherwise let the menu open with core commands (check/format/config).
try_full_venv() {
    local req="$SRC_DIR/requirements.txt"
    local sum marker
    # Browser lanes need desktop wheels; skip the attempt on Android (bionic).
    if "$PY" -c 'import sysconfig,sys; sys.exit(0 if "android" in sysconfig.get_platform().lower() else 1)' 2>/dev/null; then
        return 0
    fi
    sum="$(md5sum "$req" 2>/dev/null | cut -d' ' -f1 || echo none)"
    marker="$APP_DIR/.deps-full-$sum"
    if [ -f "$marker" ]; then
        ensure_browser || true
        return 0
    fi
    if "$PY" -m pip install --quiet --timeout 15 --retries 1 -r "$req" >/dev/null 2>&1; then
        touch "$marker"
        ensure_browser || true
    fi
    return 0
}

run_module() {
    PYTHONPATH="$SRC_DIR${PYTHONPATH:+:$PYTHONPATH}" exec "$PY" -m tiktokforge "$@"
}

cmd="${1:-menu}"
case "$cmd" in
    help|-h|--help)
        cat <<'EOF'
tiktokforge launcher — self-bootstrapping.
Usage: ./tiktokforge.sh [run|check|format|config|test|menu] [args...]
       ./tiktokforge.sh setup      install full runtime + browser
       ./tiktokforge.sh update     refresh source from the latest release

run needs desktop Linux (Playwright Chromium). check/format/config/test
also run on Android/Termux.
EOF
        exit 0
        ;;
    setup)
        ensure_source
        ensure_venv 1
        ensure_browser
        say "ready    run: $0 menu"
        exit 0
        ;;
    update)
        UPDATE=1
        ensure_source
        ensure_venv 0
        say "updated  $SRC_DIR"
        exit 0
        ;;
    check|format|config|test)
        ensure_source
        ensure_venv 0
        run_module "$@"
        ;;
    menu)
        ensure_source
        ensure_venv 0
        try_full_venv
        run_module "$@"
        ;;
    *)
        ensure_source
        ensure_venv 1
        ensure_browser
        run_module "$@"
        ;;
esac
