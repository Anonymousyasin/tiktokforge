"""Accounts.xlsx read/write. Same sheet shape as LiteForge:
columns UID - Pass - 2Fa - Cookies, dedupe by UID, atomic rewrite.
"""

from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

from openpyxl import Workbook, load_workbook

HEADER = ["UID", "Pass", "2Fa", "Cookies"]
_LOCK = threading.RLock()


def _as_path(target) -> Path:
    return target if isinstance(target, Path) else Path(str(target))


def _normalize_cookies(value: str) -> str:
    return (value or "").strip()


def _open(path: Path):
    if path.exists() and path.stat().st_size > 0:
        wb = load_workbook(path)
        ws = wb.active
    else:
        wb = Workbook()
        ws = wb.active
        ws.title = "Accounts"
        ws.append(HEADER)
    if ws.max_row == 1 and ws.cell(1, 1).value in (None, ""):
        ws.append(HEADER)
    return wb, ws


def _rows(ws) -> list[list[str]]:
    out: list[list[str]] = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        cells = ["" if c is None else str(c).strip() for c in row[:4]]
        while len(cells) < 4:
            cells.append("")
        if any(cells):
            out.append(cells)
    return out


def _write_atomic(path: Path, rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Accounts"
    ws.append(HEADER)
    for row in rows:
        ws.append(row)
    fd, tmp = tempfile.mkstemp(prefix=".accounts-", suffix=".xlsx", dir=str(path.parent))
    os.close(fd)
    try:
        wb.save(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read(target) -> list[list[str]]:
    path = _as_path(target)
    with _LOCK:
        if not path.exists():
            return []
        wb, ws = _open(path)
        try:
            return _rows(ws)
        finally:
            wb.close()


def upsert(target, uid: str, password: str, secret: str, cookies: str) -> bool:
    """Insert or update one row. Returns True when a new row was added."""
    path = _as_path(target)
    uid = str(uid).strip()
    with _LOCK:
        wb, ws = _open(path)
        try:
            rows = _rows(ws)
        finally:
            wb.close()
        added = True
        for row in rows:
            if row[0] == uid:
                row[1] = password
                row[2] = secret
                row[3] = _normalize_cookies(cookies)
                added = False
                break
        if added:
            rows.append([uid, password, secret, _normalize_cookies(cookies)])
        _write_atomic(path, rows)
        return added


def append(target, rows: list[list[str]]) -> int:
    """Append formatted rows, deduping by UID. Returns count added."""
    path = _as_path(target)
    with _LOCK:
        wb, ws = _open(path)
        try:
            existing = _rows(ws)
        finally:
            wb.close()
        index = {r[0]: r for r in existing}
        added = 0
        for row in rows:
            uid = row[0].strip()
            if not uid:
                continue
            if uid in index:
                index[uid][1] = row[1]
                index[uid][2] = row[2]
                index[uid][3] = _normalize_cookies(row[3])
            else:
                index[uid] = [uid, row[1], row[2], _normalize_cookies(row[3])]
                added += 1
        _write_atomic(path, list(index.values()))
        return added


def remove(target, uids: set[str]) -> int:
    """Drop rows whose UID is in `uids`. Returns count removed."""
    path = _as_path(target)
    with _LOCK:
        if not path.exists():
            return 0
        wb, ws = _open(path)
        try:
            rows = _rows(ws)
        finally:
            wb.close()
        keep = [r for r in rows if r[0] not in uids]
        removed = len(rows) - len(keep)
        if removed:
            _write_atomic(path, keep)
        return removed
