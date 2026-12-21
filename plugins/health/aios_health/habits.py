"""습관 트래커 (PRD v2 F20~F23): 정해진 요일마다 다시 오는 일. 일회성 일은 tasks(칸반).

- 종류: check(했다/안 했다), count(목표값 이상이면 달성, 예: 물 2 L·운동 30분)
- 기록: 날짜별 한 줄(habit_logs). 오늘부터 지난 7일까지만 고칠 수 있다.
- 연속 일수·달성률은 저장하지 않고 기록에서 계산한다. 하는 날(days)이 아닌 날은 건너뛴다.
- 칸반 처리율·보드 집계에는 들어가지 않는다.
"""
from __future__ import annotations

import datetime as dt
import sqlite3

KINDS = ("check", "count")
EDIT_DAYS = 7
DAY_KO = "월화수목금토일"


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _today(today: dt.date | None) -> dt.date:
    return today or dt.date.today()


def parse_days(values) -> str:
    """폼의 요일 체크(0~6) → '1111100'. 하나도 없으면 매일."""
    picked = {int(v) for v in values if str(v).isdigit() and 0 <= int(v) <= 6}
    return "".join("1" if i in picked else "0" for i in range(7)) if picked else "1111111"


EVERY_MAX = 60


def parse_every(value) -> int | None:
    """폼의 'N일마다' → 2~60 또는 None(요일대로). 1이나 빈칸은 None."""
    v = str(value or "").strip()
    if not v:
        return None
    try:
        n = int(float(v))
    except ValueError:
        raise ValueError("며칠마다는 숫자로 넣어 주세요") from None
    if n <= 1:
        return None
    if n > EVERY_MAX:
        raise ValueError(f"며칠마다는 {EVERY_MAX}일까지예요")
    return n


def _start(start_on, every: int | None, today: dt.date | None = None) -> str | None:
    if not every:
        return None
    if start_on:
        try:
            return dt.date.fromisoformat(str(start_on)).isoformat()
        except ValueError:
            raise ValueError("시작일은 YYYY-MM-DD") from None
    return _today(today).isoformat()


def days_label(days: str, every: int | None = None) -> str:
    if every:
        return f"{every}일마다"
    if days == "1111111":
        return "매일"
    if days == "1111100":
        return "평일"
    if days == "0000011":
        return "주말"
    return "·".join(DAY_KO[i] for i, d in enumerate(days) if d == "1")


def _clean(title: str, kind: str, unit: str | None, target) -> tuple[str, str, str | None, float | None]:
    title = (title or "").strip()
    if not title:
        raise ValueError("습관 이름이 비었어요")
    if kind not in KINDS:
        raise ValueError("종류는 체크형 또는 수치형")
    if kind == "count":
        try:
            t = float(target)
        except (TypeError, ValueError):
            raise ValueError("수치형은 목표값(숫자)이 필요해요") from None
        if t <= 0:
            raise ValueError("목표값은 0보다 커야 해요")
        return title, kind, (unit or "").strip() or None, t
    return title, kind, None, None


def add(conn: sqlite3.Connection, title: str, kind: str = "check", unit: str | None = None, target=None,
        days: str = "1111111", from_task_id: int | None = None, every: int | None = None, start_on: str | None = None,
        today: dt.date | None = None) -> int:
    title, kind, unit, target = _clean(title, kind, unit, target)
    start = _start(start_on, every, today)
    sort = conn.execute("SELECT coalesce(max(sort), 0) + 1 FROM habits").fetchone()[0]
    with conn:
        cur = conn.execute("INSERT INTO habits(title, kind, unit, target, days, sort, from_task_id, created_at, every, start_on) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (title, kind, unit, target, "1111111" if every else days, sort, from_task_id, _now(), every, start))
    return cur.lastrowid


def update(conn: sqlite3.Connection, hid: int, title: str, kind: str, unit: str | None, target, days: str,
           every: int | None = None, start_on: str | None = None, today: dt.date | None = None) -> bool:
    title, kind, unit, target = _clean(title, kind, unit, target)
    start = _start(start_on, every, today)
    with conn:
        cur = conn.execute("UPDATE habits SET title = ?, kind = ?, unit = ?, target = ?, days = ?, every = ?, start_on = ? "
                           "WHERE id = ? AND source = 'manual'",
                           (title, kind, unit, target, "1111111" if every else days, every, start, hid))
        # 목표가 바뀌면 지난 기록의 달성 여부도 다시 계산
        if cur.rowcount and kind == "count":
            conn.execute("UPDATE habit_logs SET done = CASE WHEN value >= ? THEN 1 ELSE 0 END WHERE habit_id = ?", (target, hid))
    return bool(cur.rowcount)


def set_archived(conn: sqlite3.Connection, hid: int, archived: bool) -> bool:
    with conn:
        cur = conn.execute("UPDATE habits SET archived_at = ? WHERE id = ?", (_now() if archived else None, hid))
    return bool(cur.rowcount)


def move(conn: sqlite3.Connection, hid: int, step: int) -> None:
    """순서 위/아래로 한 칸."""
    rows = [r[0] for r in conn.execute("SELECT id FROM habits WHERE archived_at IS NULL ORDER BY sort, id")]
    if hid not in rows:
        return
    i = rows.index(hid)
    j = max(0, min(len(rows) - 1, i + step))
    rows[i], rows[j] = rows[j], rows[i]
    with conn:
        for n, r in enumerate(rows, start=1):
            conn.execute("UPDATE habits SET sort = ? WHERE id = ?", (n, r))


def get(conn: sqlite3.Connection, hid: int) -> dict | None:
    r = conn.execute("SELECT * FROM habits WHERE id = ?", (hid,)).fetchone()
    return dict(r) if r else None


def log(conn: sqlite3.Connection, hid: int, day: str | None = None, value=None, today: dt.date | None = None) -> dict:
    """기록 남기기. check는 value 없이 부르면 뒤집기, count는 value(숫자). 반환: 저장된 기록."""
    h = get(conn, hid)
    if not h:
        raise LookupError("습관 없음")
    if h["source"] != "manual":
        raise PermissionError("자동으로 채워지는 습관이에요")
    t = _today(today)
    try:
        d = dt.date.fromisoformat(day) if day else t
    except ValueError:
        raise ValueError("날짜는 YYYY-MM-DD") from None
    if not (t - dt.timedelta(days=EDIT_DAYS) <= d <= t):
        raise ValueError(f"오늘부터 지난 {EDIT_DAYS}일까지만 고칠 수 있어요")
    old = conn.execute("SELECT value FROM habit_logs WHERE habit_id = ? AND date = ?", (hid, d.isoformat())).fetchone()
    if h["kind"] == "check":
        if value is None or value == "":
            v = 0.0 if (old and old[0]) else 1.0
        else:
            v = 1.0 if str(value) in ("1", "1.0", "true", "on") else 0.0
        done = int(v >= 1)
    else:
        try:
            v = float(value)
        except (TypeError, ValueError):
            raise ValueError("숫자를 넣어 주세요") from None
        if v < 0:
            raise ValueError("0 이상으로 넣어 주세요")
        done = int(v >= (h["target"] or 0))
    with conn:
        conn.execute("INSERT INTO habit_logs(habit_id, date, value, done, updated_at) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT(habit_id, date) DO UPDATE SET value = excluded.value, done = excluded.done, "
                     "updated_at = excluded.updated_at", (hid, d.isoformat(), v, done, _now()))
    from . import supplements  # 연결된 영양제의 남은 수를 맞춘다
    supplements.on_habit_log(conn, hid, d.isoformat(), bool(done))
    return {"date": d.isoformat(), "value": v, "done": done}


def due_on(h: dict, d: dt.date) -> bool:
    """하는 날인가. N일마다(every)면 시작일부터 N일 간격, 아니면 요일."""
    every = h.get("every")
    if every:
        start = dt.date.fromisoformat(h.get("start_on") or h["created_at"][:10])
        return d >= start and (d - start).days % every == 0
    return h["days"][d.weekday()] == "1"


def next_due(h: dict, today: dt.date | None = None) -> str | None:
    """N일마다 습관의 오늘 이후 다음 하는 날(오늘 포함). 요일 습관은 None."""
    if not h.get("every"):
        return None
    t = _today(today)
    for k in range(h["every"] + 1):
        d = t + dt.timedelta(days=k)
        if due_on(h, d):
            return d.isoformat()
    return None


def _logs(conn: sqlite3.Connection, hid: int, since: dt.date) -> dict[str, dict]:
    return {r["date"]: dict(r) for r in conn.execute(
        "SELECT date, value, done FROM habit_logs WHERE habit_id = ? AND date >= ?", (hid, since.isoformat()))}


def stats(conn: sqlite3.Connection, h: dict, today: dt.date | None = None) -> dict:
    """연속 일수, 7일·30일 달성률, 최근 30일 격자.
    - 연속: 오늘부터 거꾸로, 하는 날 중 달성한 날이 이어진 수. 오늘이 아직 안 됐으면 어제부터 센다.
    - 달성률: (기간 안 하는 날 중 달성한 날) / (기간 안 하는 날). 만든 날 이전은 빼고, 오늘은 달성했을 때만 센다."""
    t = _today(today)
    created = dt.date.fromisoformat(h["created_at"][:10])
    logs = _logs(conn, h["id"], t - dt.timedelta(days=400))
    done = lambda d: bool((logs.get(d.isoformat()) or {}).get("done"))  # noqa: E731

    streak, d = 0, t
    if due_on(h, t) and not done(t):
        d = t - dt.timedelta(days=1)
    while d >= created:
        if due_on(h, d):
            if not done(d):
                break
            streak += 1
        d -= dt.timedelta(days=1)

    def rate(n: int) -> dict:
        due = hit = 0
        for k in range(n):
            day = t - dt.timedelta(days=k)
            if day < created or not due_on(h, day):
                continue
            if day == t and not done(day):
                continue
            due += 1
            hit += done(day)
        return {"hit": hit, "due": due, "pct": round(100 * hit / due) if due else None}

    grid = []
    for k in range(29, -1, -1):
        day = t - dt.timedelta(days=k)
        lg = logs.get(day.isoformat())
        state = ("before" if day < created else "off" if not due_on(h, day) else
                 "done" if lg and lg["done"] else "part" if lg and (lg["value"] or 0) > 0 else
                 "today" if day == t else "miss")
        grid.append({"date": day.isoformat(), "state": state, "value": lg["value"] if lg else None})
    return {"streak": streak, "r7": rate(7), "r30": rate(30), "grid": grid}


def all_habits(conn: sqlite3.Connection, archived: bool = False) -> list[dict]:
    q = "SELECT * FROM habits WHERE archived_at IS " + ("NOT NULL" if archived else "NULL") + " ORDER BY sort, id"
    return [dict(r) for r in conn.execute(q)]


def today_list(conn: sqlite3.Connection, today: dt.date | None = None) -> list[dict]:
    """오늘 하는 날인 습관과 오늘 기록. 남은 것 먼저(순서 유지)."""
    t = _today(today)
    out = []
    for h in all_habits(conn):
        if not due_on(h, t):
            continue
        lg = conn.execute("SELECT value, done FROM habit_logs WHERE habit_id = ? AND date = ?", (h["id"], t.isoformat())).fetchone()
        h["value"] = lg["value"] if lg else None
        h["done"] = bool(lg and lg["done"])
        out.append(h)
    return sorted(out, key=lambda h: h["done"])


def left_today(conn: sqlite3.Connection, today: dt.date | None = None) -> int:
    try:
        return sum(not h["done"] for h in today_list(conn, today))
    except sqlite3.OperationalError:  # 마이그레이션 전
        return 0


def checked_days(conn: sqlite3.Connection, since: dt.date, until: dt.date) -> int:
    """도그푸딩 지표: 기간 안에 습관 기록(체크·수치)을 하나라도 남긴 날 수."""
    return conn.execute("SELECT count(DISTINCT date) FROM habit_logs WHERE date BETWEEN ? AND ? AND (done = 1 OR value > 0)",
                        (since.isoformat(), until.isoformat())).fetchone()[0]


AUTO = {"diet_meals": ("식단 기록", "끼", 2.0)}  # 식단 모듈이 채우는 습관: 이름, 단위, 기본 목표


def auto_habit(conn: sqlite3.Connection, source: str) -> dict | None:
    """자동 습관(보관 안 한 것) 하나. 없으면 None."""
    r = conn.execute("SELECT * FROM habits WHERE source = ? AND archived_at IS NULL ORDER BY id LIMIT 1", (source,)).fetchone()
    return dict(r) if r else None


def add_auto(conn: sqlite3.Connection, source: str) -> int:
    """식단 → 습관 연결 (F31). 이미 있으면 그 id. 사용자는 이 습관에 손으로 기록하지 못한다."""
    if source not in AUTO:
        raise ValueError("없는 자동 습관")
    h = auto_habit(conn, source)
    if h:
        return h["id"]
    title, unit, target = AUTO[source]
    sort = conn.execute("SELECT coalesce(max(sort), 0) + 1 FROM habits").fetchone()[0]
    with conn:
        cur = conn.execute("INSERT INTO habits(title, kind, unit, target, days, source, sort, created_at) "
                           "VALUES (?, 'count', ?, ?, '1111111', ?, ?, ?)", (title, unit, target, source, sort, _now()))
    return cur.lastrowid


def set_auto_log(conn: sqlite3.Connection, source: str, day: str, value: float) -> None:
    """자동 습관의 그날 값을 덮어쓴다(식단 기록이 바뀔 때마다). 습관이 없으면 아무것도 안 한다."""
    h = auto_habit(conn, source)
    if not h:
        return
    done = int(value >= (h["target"] or 0) and value > 0)
    with conn:
        conn.execute("INSERT INTO habit_logs(habit_id, date, value, done, updated_at) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT(habit_id, date) DO UPDATE SET value = excluded.value, done = excluded.done, "
                     "updated_at = excluded.updated_at", (h["id"], day, float(value), done, _now()))


WEIGHT_WORDS = ("체중", "몸무게")  # 이 말이 이름에 든 체크 습관은 체중을 넣으면 그날 체크 (사용자 지시 2026-12-14)


def check_by_words(conn: sqlite3.Connection, words, day: str) -> list[int]:
    """이름에 words 중 하나가 든 손 체크 습관(보관 안 한 것)을 그날 '했음'으로. 이미 했으면 그대로. 반환: 체크한 습관 id."""
    done = []
    for h in all_habits(conn):
        if h["source"] != "manual" or h["kind"] != "check" or not any(w in h["title"] for w in words):
            continue
        old = conn.execute("SELECT done FROM habit_logs WHERE habit_id = ? AND date = ?", (h["id"], day)).fetchone()
        if old and old[0]:
            continue
        with conn:
            conn.execute("INSERT INTO habit_logs(habit_id, date, value, done, updated_at) VALUES (?, ?, 1, 1, ?) "
                         "ON CONFLICT(habit_id, date) DO UPDATE SET value = 1, done = 1, updated_at = excluded.updated_at",
                         (h["id"], day, _now()))
        from . import supplements  # log()와 같이: 연결된 영양제가 있으면 남은 수를 맞춘다
        supplements.on_habit_log(conn, h["id"], day, True)
        done.append(h["id"])
    return done


def from_task(conn: sqlite3.Connection, tid: int) -> int:
    """칸반 카드 → 같은 제목의 체크형 습관(매일). 카드는 완료로 옮긴다 (F23)."""
    from aios import tasks
    r = conn.execute("SELECT title, status FROM tasks WHERE id = ?", (tid,)).fetchone()
    if not r:
        raise LookupError("할 일 없음")
    hid = add(conn, r["title"], "check", from_task_id=tid)
    with conn:  # 습관과 연결된 할 일은 '생활' 분야 (F37)
        conn.execute("UPDATE tasks SET area = 'life' WHERE id = ?", (tid,))
    if r["status"] != "done":
        tasks.move(conn, tid, "done")
    return hid
