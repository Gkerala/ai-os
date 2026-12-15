"""할 일 진행 단계 (요청 → 진행 → 검토 → 완료)와 개요 카드 집계.

- "답장 필요" 메일은 할 일로 자동 등록된다. 메일에 답장하면(replied=1) 자동 완료.
- 단계 이동·직접 추가는 ai-os DB에만 저장한다. 메일·일정에는 아무것도 쓰지 않는다.
"""
from __future__ import annotations

import datetime as dt
import re
import sqlite3

from .brief import missed

STATUSES = ("todo", "doing", "review", "done")
STATUS_KO = {"todo": "요청", "doing": "진행", "review": "검토", "done": "완료"}
STATUS_DESC = {
    "todo": "해야 하지만 아직 손대지 않은 일. 답장 필요 메일도 여기로 들어와요.",
    "doing": "지금 하고 있는 일.",
    "review": "내 몫은 끝냈고 확인이나 회신을 기다리는 일. 예: 답장을 보내고 상대 회신 대기, 만든 결과물 점검 대기.",
    "done": "사용자가 끝낸 일. 분야별로 묶어 보여 주고, 메일에서 생긴 완료(답장·확인)는 '메일 처리'로 접어 둬요.",
}
# 분야 태그(할 일마다 1개, F37). 순서 = 화면 순서. 색은 base.html의 CSS 변수 이름(blue·red·purple·accent·yellow·green·muted).
# 설정 task_areas로 바꾼다: [{"key": "work", "label": "일", "color": "accent"}, ...]. 'mail'(메일에서 온 할 일)과 'etc'는 늘 있다.
DEFAULT_AREAS = [
    {"key": "work", "label": "일", "color": "accent"},
    {"key": "study", "label": "학업", "color": "yellow"},
    {"key": "life", "label": "생활", "color": "green"},
]
AREAS: tuple = ()
AREA_KO: dict = {}
AREA_COLOR: dict = {}
_COLORS = ("blue", "red", "purple", "accent", "yellow", "green", "muted")


def set_areas(spec: list[dict] | None = None) -> None:
    """분야 목록을 정한다(설정 task_areas, 없으면 DEFAULT_AREAS). 끝에 etc·mail을 붙인다."""
    global AREAS, AREA_KO, AREA_COLOR
    items = [dict(a) for a in (spec or DEFAULT_AREAS) if a.get("key") not in ("etc", "mail")]
    for a in items:
        if not isinstance(a.get("key"), str) or not a["key"]:
            raise ValueError(f"task_areas 항목에 key가 없어요: {a!r}")
        if a.get("color", "muted") not in _COLORS:
            raise ValueError(f"task_areas 색은 {', '.join(_COLORS)} 중 하나: {a!r}")
    items += [{"key": "etc", "label": "기타", "color": "muted"}, {"key": "mail", "label": "메일", "color": "blue"}]
    AREAS = tuple(a["key"] for a in items)
    AREA_KO = {a["key"]: a.get("label") or a["key"] for a in items}
    AREA_COLOR = {a["key"]: f"var(--{a.get('color', 'muted')})" for a in items}


set_areas()
MAX_TAG = 30
DONE_RECENT_DAYS = 7  # 할 일 화면의 완료 칸은 최근 7일치, 그 전은 '더 보기'(/tasks/done)
PERIODS = {"today": 1, "7d": 7, "30d": 30}
PERIOD_KO = {"today": "오늘", "7d": "7일", "30d": "30일"}


def _now(now: dt.datetime | None) -> dt.datetime:
    return now or dt.datetime.now().astimezone()


def sync_from_mail(conn: sqlite3.Connection, now: dt.datetime | None = None) -> dict:
    """답장 필요·확인 필요 메일 → 할 일. 이미 있는 건 건드리지 않고, 답장한 메일의 할 일만 완료로 바꾼다."""
    ts = _now(now).isoformat(timespec="seconds")
    with conn:
        added = conn.execute(
            "INSERT INTO tasks(title, status, due, source, account, email_id, created_at, updated_at, area) "
            "SELECT COALESCE(NULLIF(subject_ko, ''), NULLIF(subject, ''), '(제목 없음)'), "
            "       CASE WHEN replied THEN 'done' ELSE 'todo' END, due, 'mail', account, id, received_at, ?, 'mail' "
            "FROM emails WHERE label IN ('reply_needed', 'action_needed') "
            "ON CONFLICT(account, email_id) DO NOTHING", (ts,)).rowcount
        closed = conn.execute(
            "UPDATE tasks SET status = 'done', updated_at = ? WHERE source = 'mail' AND status != 'done' "
            "AND EXISTS (SELECT 1 FROM emails e WHERE e.account = tasks.account AND e.id = tasks.email_id AND e.replied = 1)",
            (ts,)).rowcount
    return {"added": added, "closed": closed}


def add(conn: sqlite3.Connection, title: str, due: str | None = None, now: dt.datetime | None = None,
        area: str = "etc", tags: list[str] | None = None) -> int:
    title = title.strip()
    if not title:
        raise ValueError("제목이 비었어요")
    if area not in AREA_KO:
        raise ValueError("분야는 " + ", ".join(AREA_KO.values()) + " 중 하나")
    if due:
        due = dt.date.fromisoformat(due).isoformat()  # 형식 오류면 ValueError
    ts = _now(now).isoformat(timespec="seconds")
    with conn:
        cur = conn.execute("INSERT INTO tasks(title, status, due, source, created_at, updated_at, area) "
                           "VALUES (?, 'todo', ?, 'manual', ?, ?, ?)", (title, due or None, ts, ts, area))
    if tags:
        set_tags(conn, cur.lastrowid, area, tags)
    return cur.lastrowid


# ---------- 태그 (F37): 분야 1개(고정) + 자유 태그 여러 개 ----------
def parse_tags(text: str) -> list[str]:
    """'영상, #썸네일 급함' → ['영상', '썸네일', '급함']. 보관함 기록 태그와 같은 규칙: 쉼표·공백으로 나누고 '#'을 뗀다."""
    out: list[str] = []
    for raw in re.split(r"[,\s]+", text or ""):
        tag = raw.strip().lstrip("#").strip()[:MAX_TAG]
        if tag and tag not in out:
            out.append(tag)
    return out


def set_tags(conn: sqlite3.Connection, task_id: int, area: str, tags: list[str]) -> bool:
    """분야와 자유 태그를 통째로 바꾼다. 할 일이 없으면 False."""
    if area not in AREA_KO:
        raise ValueError("분야는 " + ", ".join(AREA_KO.values()) + " 중 하나")
    with conn:
        if conn.execute("UPDATE tasks SET area = ? WHERE id = ?", (area, task_id)).rowcount != 1:
            return False
        conn.execute("DELETE FROM task_tags WHERE task_id = ?", (task_id,))
        conn.executemany("INSERT OR IGNORE INTO task_tags(task_id, tag) VALUES (?, ?)", [(task_id, t) for t in tags])
    return True


def tag_counts(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    return [tuple(r) for r in conn.execute("SELECT tag, count(*) n FROM task_tags GROUP BY tag ORDER BY n DESC, tag")]


def filter_tasks(rows: list[dict], area: str | None = None, tag: str | None = None) -> list[dict]:
    """할 일 화면 위쪽 필터: 모든 칸에 똑같이."""
    if area in AREA_KO:
        rows = [t for t in rows if t["area"] == area]
    if tag:
        rows = [t for t in rows if tag in t["tags"]]
    return rows


def group_done(done: list[dict], now: dt.datetime | None = None, recent_days: int | None = DONE_RECENT_DAYS) -> dict:
    """완료 칸: 분야별 묶음(AREAS 순서, 메일은 맨 뒤에 접어 둠). recent_days가 있으면 그 안에 완료한 것만, 나머지 수는 older.
    반환 {'groups':[{area, label, color, items, fold}], 'older': int, 'shown': int}."""
    done = sorted(done, key=lambda t: t["updated_at"], reverse=True)
    older = 0
    if recent_days:
        since = (_now(now).date() - dt.timedelta(days=recent_days - 1)).isoformat()
        older = sum(t["updated_at"][:10] < since for t in done)
        done = [t for t in done if t["updated_at"][:10] >= since]
    groups = []
    for a in AREAS:
        items = [t for t in done if t["area"] == a]
        if items:
            groups.append({"area": a, "label": AREA_KO[a], "color": AREA_COLOR[a], "items": items, "fold": a == "mail"})
    return {"groups": groups, "older": older, "shown": len(done)}


def move(conn: sqlite3.Connection, task_id: int, status: str, now: dt.datetime | None = None) -> bool:
    if status not in STATUSES:
        raise ValueError(f"단계는 {', '.join(STATUSES)} 중 하나")
    with conn:
        n = conn.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                         (status, _now(now).isoformat(timespec="seconds"), task_id)).rowcount
    return n == 1


def edit(conn: sqlite3.Connection, task_id: int, title: str, due: str | None = None,
         now: dt.datetime | None = None) -> bool:
    """제목·마감 고치기. 메일 할 일도 됨(메일 동기화는 이미 있는 할 일을 덮어쓰지 않는다). 마감을 비우면 없앰.
    할 일이 없으면 False, 제목이 비었거나 마감 형식이 틀리면 ValueError."""
    title = title.strip()
    if not title:
        raise ValueError("제목이 비었어요")
    if due:
        due = dt.date.fromisoformat(due).isoformat()
    with conn:
        n = conn.execute("UPDATE tasks SET title = ?, due = ?, updated_at = CASE WHEN status = 'done' THEN updated_at ELSE ? END "
                         "WHERE id = ?", (title, due or None, _now(now).isoformat(timespec="seconds"), task_id)).rowcount
    return n == 1


def delete(conn: sqlite3.Connection, task_id: int) -> bool:
    """할 일을 지운다(세부 항목·태그도 함께). 직접 넣은 할 일(source=manual)만 — 메일 할 일은
    메일 동기화가 다시 만들기 때문에 지우지 않고 메일 화면의 답장함/확인함이나 완료로 처리한다."""
    with conn:
        n = conn.execute("DELETE FROM tasks WHERE id = ? AND source = 'manual'", (task_id,)).rowcount
    return n == 1


def board_bucket(t: dict, today: dt.date) -> str:
    """안 끝난 할 일을 오늘 / 이번 주 / 나중에로 나눈다.
    오늘: 마감이 오늘이거나 지남, 또는 마감 없이 3일 넘게 답장 못 한 메일. 이번 주: 마감이 6일 안. 나머지는 나중에."""
    if t["due"]:
        d = dt.date.fromisoformat(t["due"])
        if d <= today:
            return "today"
        if d <= today + dt.timedelta(days=6):
            return "week"
        return "later"
    if t["source"] == "mail":
        created = dt.datetime.fromisoformat(t["created_at"]).date()
        if (today - created).days > missed.UNANSWERED_DAYS:
            return "today"
    return "later"


def all_tasks(conn: sqlite3.Connection) -> list[dict]:
    """할 일 전부. 각 할 일에 세부 항목 목록(`items`)을 붙인다."""
    items: dict[int, list[dict]] = {}
    for r in conn.execute("SELECT * FROM task_items ORDER BY id"):
        items.setdefault(r["task_id"], []).append(dict(r))
    rows = [dict(r) for r in conn.execute(
        "SELECT t.*, e.sender FROM tasks t LEFT JOIN emails e ON e.account = t.account AND e.id = t.email_id "
        "ORDER BY CASE WHEN t.due IS NULL THEN 1 ELSE 0 END, t.due, t.created_at DESC")]
    tags: dict[int, list[str]] = {}
    for r in conn.execute("SELECT task_id, tag FROM task_tags ORDER BY rowid"):
        tags.setdefault(r["task_id"], []).append(r["tag"])
    for t in rows:
        t["items"] = items.get(t["id"], [])
        t["tags"] = tags.get(t["id"], [])
    return rows


# ---------- 세부 항목 (진행도) ----------
def add_item(conn: sqlite3.Connection, task_id: int, title: str, now: dt.datetime | None = None) -> int:
    title = title.strip()
    if not title:
        raise ValueError("세부 항목이 비었어요")
    if not conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone():
        raise LookupError("할 일 없음")
    with conn:
        cur = conn.execute("INSERT INTO task_items(task_id, title, created_at) VALUES (?, ?, ?)",
                           (task_id, title, _now(now).isoformat(timespec="seconds")))
    return cur.lastrowid


def toggle_item(conn: sqlite3.Connection, item_id: int) -> int | None:
    """체크 ↔ 해제. 바뀐 항목의 task_id를 돌려준다 (없으면 None). 밖에서 동기화한 항목(source != manual)은 못 바꾼다."""
    with conn:
        row = conn.execute("UPDATE task_items SET done = 1 - done WHERE id = ? AND source = 'manual' RETURNING task_id", (item_id,)).fetchone()
    return row[0] if row else None


def delete_item(conn: sqlite3.Connection, item_id: int) -> int | None:
    with conn:
        row = conn.execute("DELETE FROM task_items WHERE id = ? AND source = 'manual' RETURNING task_id", (item_id,)).fetchone()
    return row[0] if row else None


def item_progress(items: list[dict]) -> dict:
    total, done = len(items), sum(bool(i["done"]) for i in items)
    return {"done": done, "total": total, "left": total - done, "pct": round(100 * done / total) if total else 0}


def progress_cards(doing: list[dict], links: dict[int, dict]) -> list[dict]:
    """개요 '진행도' 카드: 진행 중 할 일마다 진행도. 근거는 세부 항목(task_items) 하나뿐 (PRD v2 F14).
    플러그인이 밖 목록을 세부 항목(source != 'manual')으로 옮겨 둔 할 일은 그 항목만으로 계산하고(손으로 넣은 항목은 뺌),
    links(플러그인 progress_links)에 그 할 일이 있으면 도넛이 그 href로 간다.
    세부 항목이 없으면 progress=None (화면에서 '추가' 안내)."""
    out = []
    for t in doing:
        card = {"task_id": t["id"], "title": t["title"], "href": f"/tasks/doing#task-{t['id']}"}
        items = t.get("items") or []
        synced = [i for i in items if i.get("source") not in (None, "manual")]
        link = links.get(t["id"])
        if synced:
            card.update(source="synced", progress=item_progress(synced), label=(link or {}).get("label"),
                        next=(link or {}).get("next") or [i["title"] for i in synced if not i["done"]][:2])
            if link and link.get("href"):
                card.update(href=link["href"], link=link["href"], short=link.get("short"))
        elif items:
            card.update(source="items", progress=item_progress(items),
                        next=[i["title"] for i in items if not i["done"]][:2])
        else:
            card.update(source=None, progress=None, next=[])
        out.append(card)
    return out


def stats_lists(conn: sqlite3.Connection, period: str = "7d", now: dt.datetime | None = None) -> dict:
    """처리율·보드·진행 단계 페이지(F33)용 전체 목록: 보드 칸별 안 끝난 할 일, 기간 안에 완료한 할 일, 단계별 할 일."""
    if period not in PERIODS:
        period = "7d"
    now = _now(now)
    today = now.date()
    since = (today - dt.timedelta(days=PERIODS[period] - 1)).isoformat()
    rows = all_tasks(conn)
    board = {"today": [], "week": [], "later": []}
    for t in rows:
        if t["status"] != "done":
            board[board_bucket(t, today)].append(t)
    for v in board.values():
        v.sort(key=lambda t: (t["due"] or "9999", t["created_at"]))
    done = sorted((t for t in rows if t["status"] == "done" and t["updated_at"][:10] >= since),
                  key=lambda t: t["updated_at"], reverse=True)
    return {"board": board, "done": done}


def overview(conn: sqlite3.Connection, period: str = "7d", now: dt.datetime | None = None) -> dict:
    """개요 카드 4개.
    범위 = 아직 안 끝난 할 일 전부 + 기간 안에 완료한 할 일. 처리율 = 기간 안 완료 / 범위 전체."""
    if period not in PERIODS:
        period = "7d"
    now = _now(now)
    today = now.date()
    since = (today - dt.timedelta(days=PERIODS[period] - 1)).isoformat()
    rows = all_tasks(conn)
    open_ = [t for t in rows if t["status"] != "done"]
    done = [t for t in rows if t["status"] == "done" and t["updated_at"][:10] >= since]
    scope = open_ + done
    total = len(scope)
    board = {"today": 0, "week": 0, "later": 0}
    for t in open_:
        board[board_bucket(t, today)] += 1
    pipeline = {s: 0 for s in STATUSES}
    for t in scope:
        pipeline[t["status"]] += 1
    miss = missed.find(conn, now)
    missed_items = ([{"title": m.get("subject_ko") or m["subject"] or "(제목 없음)", "days": m["days_over"], "kind": "마감 지남", "account": m["account"],
                      "id": m["id"], "label": m["label"]}
                     for m in miss["overdue"]] +
                    [{"title": m.get("subject_ko") or m["subject"] or "(제목 없음)", "days": m["days"], "kind": "확인 안 함" if m["label"] == "action_needed" else "답장 안 함", "account": m["account"],
                      "id": m["id"], "label": m["label"]}
                     for m in miss["unanswered"]])
    missed_items.sort(key=lambda m: -m["days"])
    return {
        "period": period,
        "completion": {"done": len(done), "left": len(open_), "pct": round(100 * len(done) / total) if total else 0},
        "board": board, "board_total": len(open_),
        "pipeline": pipeline, "pipeline_review": pipeline["review"],
        "missed": missed_items,
    }
