"""영양제: 알약별 남은 수와 습관 연결 (사용자 지시 2026-12-10).

- 남은 수(remaining)는 모를 수 있다: NULL = 모름. 모르면 빼지 않고, 남은 날도 계산하지 않는다.
- 습관(habits)에 연결하면 그 습관을 체크한 날 연결된 알약마다 1회분(per_dose)을 뺀다.
  체크를 풀면 그날 뺀 만큼 되돌린다. supplement_takes가 하루 한 번만 빼게 막는다.
- 남은 수를 직접 정하면 그 전까지 먹은 기록은 새 값에 들어간 것으로 본다(그 뒤 체크를 풀어도 되돌리지 않음).
- timing: '언제 먹나' 메모(자유 글, 예: 점심·저녁 식후). 계산에는 쓰지 않고 보여 주기만 한다.
- 남은 날 = 남은 회분 ÷ (연결된 습관의 주당 하는 날 / 7). 연결이 없으면 매일 먹는다고 본다.
"""
from __future__ import annotations

import datetime as dt
import math
import sqlite3

LOW_DAYS = 7  # 이 일수 이하로 남으면 '곧 떨어짐'
MAX_COUNT = 100000


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _num(v, what: str, lo: float, hi: float) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what}는 숫자로 넣어 주세요") from None
    if not (lo <= x <= hi) or math.isnan(x):
        raise ValueError(f"{what}는 {lo:g}~{hi:g} 사이로 넣어 주세요")
    return x


def parse_remaining(value, unknown: bool = False) -> float | None:
    """폼 값 → 남은 수. '모름'을 골랐거나 빈칸이면 None."""
    if unknown or value is None or str(value).strip() == "":
        return None
    return _num(value, "남은 수", 0, MAX_COUNT)


def _timing(v) -> str | None:
    return (v or "").strip()[:120] or None


def _clean(conn, name, brand, per_dose, unit, habit_id):
    name = (name or "").strip()
    if not name:
        raise ValueError("영양제 이름이 비었어요")
    brand = (brand or "").strip() or None
    unit = (unit or "").strip() or "알"
    per = _num(per_dose if per_dose not in (None, "") else 1, "한 번에 먹는 수", 0.01, 100)
    hid = None
    if habit_id not in (None, "", "0", 0):
        try:
            hid = int(habit_id)
        except (TypeError, ValueError):
            raise ValueError("없는 습관") from None
        if not conn.execute("SELECT 1 FROM habits WHERE id = ?", (hid,)).fetchone():
            raise ValueError("없는 습관")
    return name[:80], (brand or None) and brand[:60], unit[:10], per, hid


def add(conn: sqlite3.Connection, name: str, brand: str | None = None, per_dose=1, unit: str = "알",
        remaining: float | None = None, habit_id=None, timing: str | None = None) -> int:
    name, brand, unit, per, hid = _clean(conn, name, brand, per_dose, unit, habit_id)
    if remaining is not None:
        remaining = _num(remaining, "남은 수", 0, MAX_COUNT)
    sort = conn.execute("SELECT coalesce(max(sort), 0) + 1 FROM supplements").fetchone()[0]
    now = _now()
    with conn:
        cur = conn.execute("INSERT INTO supplements(name, brand, unit, per_dose, remaining, habit_id, timing, sort, created_at, updated_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (name, brand, unit, per, remaining, hid, _timing(timing), sort, now, now))
    return cur.lastrowid


def update(conn: sqlite3.Connection, sid: int, name: str, brand: str | None, per_dose, unit: str, habit_id,
           timing: str | None = None) -> bool:
    """이름·브랜드·1회분·단위·연결 습관·언제 먹나 고치기. 남은 수는 set_remaining으로."""
    name, brand, unit, per, hid = _clean(conn, name, brand, per_dose, unit, habit_id)
    with conn:
        cur = conn.execute("UPDATE supplements SET name = ?, brand = ?, unit = ?, per_dose = ?, habit_id = ?, timing = ?, "
                           "updated_at = ? WHERE id = ?", (name, brand, unit, per, hid, _timing(timing), _now(), sid))
    return bool(cur.rowcount)


def set_remaining(conn: sqlite3.Connection, sid: int, remaining: float | None) -> bool:
    """지금 남은 수를 직접 정한다(None = 모름). 지난 먹은 기록은 이 값에 들어간 것으로 본다."""
    if remaining is not None:
        remaining = _num(remaining, "남은 수", 0, MAX_COUNT)
    with conn:
        cur = conn.execute("UPDATE supplements SET remaining = ?, updated_at = ? WHERE id = ?", (remaining, _now(), sid))
        if cur.rowcount:
            conn.execute("UPDATE supplement_takes SET deducted = 0 WHERE supplement_id = ?", (sid,))
    return bool(cur.rowcount)


def refill(conn: sqlite3.Connection, sid: int, amount) -> float:
    """새 통을 열었을 때 더하기. 남은 수를 모르면 먼저 정해야 한다."""
    s = get(conn, sid)
    if not s:
        raise LookupError("영양제 없음")
    if s["remaining"] is None:
        raise ValueError("남은 수를 모르면 더할 수 없어요. 먼저 지금 남은 수를 정해 주세요")
    add_n = _num(amount, "더할 수", 0.01, MAX_COUNT)
    new = min(MAX_COUNT, s["remaining"] + add_n)
    with conn:
        conn.execute("UPDATE supplements SET remaining = ?, updated_at = ? WHERE id = ?", (new, _now(), sid))
    return new


def delete(conn: sqlite3.Connection, sid: int) -> bool:
    with conn:
        cur = conn.execute("DELETE FROM supplements WHERE id = ?", (sid,))
    return bool(cur.rowcount)


def get(conn: sqlite3.Connection, sid: int) -> dict | None:
    r = conn.execute("SELECT * FROM supplements WHERE id = ?", (sid,)).fetchone()
    return dict(r) if r else None


def _take(conn: sqlite3.Connection, s: dict, day: str, done: bool) -> None:
    old = conn.execute("SELECT deducted FROM supplement_takes WHERE supplement_id = ? AND date = ?", (s["id"], day)).fetchone()
    if done and not old:
        if s["remaining"] is not None and s["remaining"] <= 0:
            return  # 다 떨어진 알약은 체크해도 먹은 게 아님 → 영양소 섭취에 '안 먹음'으로 남는다 (v0.20.0)
        cut = min(s["per_dose"], s["remaining"]) if s["remaining"] is not None else 0.0
        conn.execute("INSERT INTO supplement_takes(supplement_id, date, deducted, created_at) VALUES (?, ?, ?, ?)",
                     (s["id"], day, cut, _now()))
        if cut:
            conn.execute("UPDATE supplements SET remaining = remaining - ?, updated_at = ? WHERE id = ?", (cut, _now(), s["id"]))
    elif not done and old:
        conn.execute("DELETE FROM supplement_takes WHERE supplement_id = ? AND date = ?", (s["id"], day))
        if old[0] and s["remaining"] is not None:
            conn.execute("UPDATE supplements SET remaining = min(?, remaining + ?), updated_at = ? WHERE id = ?",
                         (MAX_COUNT, old[0], _now(), s["id"]))


def on_habit_log(conn: sqlite3.Connection, habit_id: int, day: str, done: bool) -> None:
    """습관 기록이 바뀌면 부른다(habits.log). 연결된 알약의 남은 수를 맞춘다."""
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM supplements WHERE habit_id = ?", (habit_id,))]
    except sqlite3.OperationalError:  # 마이그레이션 전
        return
    if not rows:
        return
    with conn:
        for s in rows:
            _take(conn, s, day, done)


def _status(s: dict, due_per_week: int) -> dict:
    if s["remaining"] is None:
        return {"state": "unknown", "doses": None, "days": None}
    doses = int(s["remaining"] // s["per_dose"]) if s["per_dose"] else 0
    days = int(doses * 7 / due_per_week) if due_per_week else None
    state = "empty" if doses <= 0 else "low" if days is not None and days <= LOW_DAYS else "ok"
    return {"state": state, "doses": doses, "days": days}


def all_supplements(conn: sqlite3.Connection, today: dt.date | None = None) -> list[dict]:
    """목록 + 연결 습관 이름·오늘 체크 여부·남은 회분·남은 날·상태(unknown/empty/low/ok)."""
    t = (today or dt.date.today()).isoformat()
    out = []
    for r in conn.execute("SELECT s.*, h.title AS habit_title, h.days AS habit_days, h.archived_at AS habit_archived, "
                          "h.kind AS habit_kind, h.every AS habit_every FROM supplements s LEFT JOIN habits h ON h.id = s.habit_id "
                          "ORDER BY s.habit_id IS NULL, s.habit_id, s.sort, s.id"):
        s = dict(r)
        due = (7 / s["habit_every"] if s.get("habit_every") else s["habit_days"].count("1")) if s["habit_days"] else 7
        s.update(_status(s, due))
        s["taken_today"] = bool(conn.execute("SELECT 1 FROM supplement_takes WHERE supplement_id = ? AND date = ?",
                                             (s["id"], t)).fetchone())
        out.append(s)
    return out


def low_count(conn: sqlite3.Connection) -> int:
    """메뉴 배지: 다 떨어졌거나 곧 떨어지는(LOW_DAYS 이하) 알약 수. 모름은 세지 않는다."""
    try:
        return sum(s["state"] in ("empty", "low") for s in all_supplements(conn))
    except sqlite3.OperationalError:
        return 0
