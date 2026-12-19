"""Config load/save. JSON file, env overrides, sane defaults."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

HOME = Path(os.environ.get("TIKTOKFORGE_HOME", Path.home() / ".tiktokforge"))
CONFIG_PATH = HOME / "config.json"

DEFAULTS: dict[str, Any] = {
    "target": 100,
    "lanes": 4,
    "sheet": "Accounts/Accounts.xlsx",
    "password": "",
    "mailbox": {
        "provider": "mail.tm",
        "poll_seconds": 5,
        "code_timeout": 240,
    },
    "captcha": {
        "mode": "auto",          # auto | manual | off
        "max_attempts": 3,
    },
    "browser": {
        "headless": None,        # None = auto (headless unless DISPLAY present)
        "locale": "en-US",
        "timezone": "America/New_York",
        "proxy_file": "",
        "slow_mo": 0,
    },
    "checker": {
        "workers": 16,
        "remove_dead": True,
        "watch_seconds": 0,      # 0 = one shot
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load() -> dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULTS))
    if CONFIG_PATH.exists():
        try:
            cfg = _merge(cfg, json.loads(CONFIG_PATH.read_text()))
        except (OSError, ValueError):
            pass
    env_sheet = os.environ.get("TIKTOKFORGE_SHEET")
    if env_sheet:
        cfg["sheet"] = env_sheet
    env_lanes = os.environ.get("TIKTOKFORGE_LANES")
    if env_lanes and env_lanes.isdigit():
        cfg["lanes"] = int(env_lanes)
    return cfg


def save(cfg: dict[str, Any]) -> Path:
    HOME.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2) + "\n")
    return CONFIG_PATH


def set_value(cfg: dict[str, Any], dotted: str, raw: str) -> dict[str, Any]:
    """Set cfg[a][b] from `a.b=value`, coercing bool/int/float where possible."""
    node: Any = cfg
    parts = dotted.split(".")
    for key in parts[:-1]:
        node = node.setdefault(key, {})
    value: Any = raw
    low = raw.strip().lower()
    if low in ("true", "false"):
        value = low == "true"
    elif low in ("none", "null", ""):
        value = None
    else:
        try:
            value = int(raw)
        except ValueError:
            try:
                value = float(raw)
            except ValueError:
                value = raw
    node[parts[-1]] = value
    return cfg
