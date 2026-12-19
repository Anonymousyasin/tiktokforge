"""Console logging. Flat lines, lane-tagged, no decoration beyond timestamps."""

import sys
import time

_USE_COLOR = sys.stdout.isatty()

_C = {
    "dim": "\033[2m",
    "ok": "\033[32m",
    "warn": "\033[33m",
    "err": "\033[31m",
    "cyan": "\033[36m",
    "reset": "\033[0m",
}


def _paint(text: str, color: str) -> str:
    if not _USE_COLOR:
        return text
    return f"{_C[color]}{text}{_C['reset']}"


def _stamp() -> str:
    return time.strftime("%H:%M:%S")


def say(msg: str, lane: int | None = None, level: str = "info") -> None:
    tag = f"lane {lane}" if lane is not None else "run"
    color = {"ok": "ok", "warn": "warn", "err": "err", "info": "dim"}.get(level, "dim")
    line = f"{_paint(_stamp(), 'dim')}  {_paint(f'[{tag}]', color)}  {msg}"
    print(line, flush=True)


def banner(text: str) -> None:
    print(_paint(text, "cyan"), flush=True)
