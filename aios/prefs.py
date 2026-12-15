"""설정(prefs 테이블): 모듈·도구를 켜고 끄기, 원격(폰) 접속에서 보이기.

키: '<항목>.enabled', '<항목>.remote' → '1' | '0'. 값이 없으면 ITEMS의 기본값.
"""
from __future__ import annotations

import datetime as dt
import sqlite3

# 항목: (이름, 묶음, 기본 켜짐, 원격 기본 보임, 끌 수 있음)
ITEMS: dict[str, tuple[str, str, bool, bool, bool]] = {
    "brief":    ("브리핑·놓친 일", "모듈", True, True, False),
    "tasks":    ("할 일",          "모듈", True, True, False),
    "habits":   ("습관",           "모듈", True, True, True),
    "diet":     ("식단",           "모듈", True, True, True),    # 건강 데이터 — 원격 보임을 끌 수 있어야 함 (CLAUDE.md 2절)
    "supplements": ("영양제",      "모듈", True, True, True),    # 건강 데이터 — 원격 보임을 끌 수 있음
    "record":   ("세컨드 브레인",  "모듈", True, True, False),
    "sysmon":   ("시스템 모니터",  "도구", True, False, True),   # 원격 기본 숨김 (PRD v2 F24)
}


def _get(c: sqlite3.Connection, key: str) -> str | None:
    try:
        r = c.execute("SELECT value FROM prefs WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:  # 마이그레이션 전 DB
        return None
    return r[0] if r else None


def enabled(c: sqlite3.Connection, item: str) -> bool:
    name, group, on, remote, can_off = ITEMS[item]
    if not can_off:
        return True
    v = _get(c, f"{item}.enabled")
    return on if v is None else v == "1"


def remote_ok(c: sqlite3.Connection, item: str) -> bool:
    v = _get(c, f"{item}.remote")
    return ITEMS[item][3] if v is None else v == "1"


def visible(c: sqlite3.Connection, item: str, remote: bool) -> bool:
    if item not in ITEMS:
        return True
    return enabled(c, item) and (not remote or remote_ok(c, item))


def set_pref(c: sqlite3.Connection, item: str, what: str, on: bool) -> None:
    if item not in ITEMS or what not in ("enabled", "remote"):
        raise ValueError("없는 설정")
    if what == "enabled" and not ITEMS[item][4]:
        raise ValueError("끌 수 없는 모듈")
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    with c:
        c.execute("INSERT INTO prefs(key, value, updated_at) VALUES (?, ?, ?) "
                  "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                  (f"{item}.{what}", "1" if on else "0", now))


def table(c: sqlite3.Connection) -> list[dict]:
    """설정 화면용 목록."""
    return [{"id": k, "name": v[0], "group": v[1], "enabled": enabled(c, k), "remote": remote_ok(c, k), "can_off": v[4]}
            for k, v in ITEMS.items()]
