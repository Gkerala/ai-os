import datetime as dt

import pytest

from aios import db, tasks, vault
from aios.brief import build, missed

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 12, 10, 10, 0, tzinfo=KST)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    c.commit()
    yield c
    c.close()


def mail(c, i, days_ago, label="reply_needed", replied=0, due=None, subject="제목"):
    c.execute("INSERT INTO emails(account, id, thread_id, subject, received_at, label, replied, due) "
              "VALUES ('personal', ?, ?, ?, ?, ?, ?, ?)",
              (i, i, subject, (NOW - dt.timedelta(days=days_ago)).isoformat(), label, replied, due))
    c.commit()


def test_migration_2_tables(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"tasks", "record_tags"} <= names and db.schema_version(conn) >= 2


def test_migration_3_task_items(tmp_path):
    """v2 DB(운영 DB가 이 상태)에 3번만 더해지고 기존 할 일은 그대로."""
    import sqlite3
    raw = sqlite3.connect(tmp_path / "old.db")
    for v, sql in enumerate(db.MIGRATIONS[:2], start=1):
        raw.executescript(f"BEGIN; {sql} PRAGMA user_version = {v}; COMMIT;")
    raw.execute("INSERT INTO tasks(title, created_at, updated_at) VALUES ('옛 할 일', 'x', 'x')")
    raw.commit()
    raw.close()
    c = db.connect(tmp_path / "old.db")
    assert db.schema_version(c) == len(db.MIGRATIONS) >= 3
    cols = [r[1] for r in c.execute("PRAGMA table_info(task_items)")]
    assert cols[:5] == ["id", "task_id", "title", "done", "created_at"]
    assert [t["title"] for t in tasks.all_tasks(c)] == ["옛 할 일"]
    c.close()


def test_task_items_progress(conn):
    tid = tasks.add(conn, "모임 점검", now=NOW)
    assert tasks.all_tasks(conn)[0]["items"] == []
    ids = [tasks.add_item(conn, tid, t, now=NOW) for t in ("a", "b", "c")]
    with pytest.raises(ValueError):
        tasks.add_item(conn, tid, "  ")
    with pytest.raises(LookupError):
        tasks.add_item(conn, 999, "x")
    assert tasks.toggle_item(conn, ids[0]) == tid
    items = tasks.all_tasks(conn)[0]["items"]
    assert [i["done"] for i in items] == [1, 0, 0]
    assert tasks.item_progress(items) == {"done": 1, "total": 3, "left": 2, "pct": 33}
    assert tasks.toggle_item(conn, ids[0]) == tid  # 해제
    assert tasks.item_progress(tasks.all_tasks(conn)[0]["items"])["done"] == 0
    assert tasks.delete_item(conn, ids[2]) == tid and tasks.delete_item(conn, ids[2]) is None
    assert tasks.toggle_item(conn, 999) is None
    assert tasks.item_progress([]) == {"done": 0, "total": 0, "left": 0, "pct": 0}
    conn.execute("DELETE FROM tasks WHERE id = ?", (tid,))  # 할 일을 지우면 세부 항목도
    assert conn.execute("SELECT count(*) FROM task_items").fetchone()[0] == 0


def test_item_routes_and_back(tmp_path):
    from fastapi.testclient import TestClient
    from aios.web.app import create_app
    c = TestClient(create_app(tmp_path / "t.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none"),
                   follow_redirects=False)
    c.post("/tasks", data={"title": "모임 점검", "due": "", "status": "doing"})
    r = c.post("/tasks/1/items", data={"title": "업로드 확인", "back": "/tasks/doing"})
    assert r.status_code == 303 and r.headers["location"] == "/tasks/doing#task-1"
    r = c.post("/tasks/items/1/toggle", data={"back": "https://evil.example"})
    assert r.headers["location"] == "/tasks#task-1"  # 외부 주소로는 안 보냄
    page = c.get("/tasks/doing").text
    assert "업로드 확인" in page and "세부 1/1" in page and 'aria-pressed="true"' in page
    assert "세부 항목 추가" in page and 'action="/tasks/items/1/delete"' in page
    assert "업로드 확인" in c.get("/tasks").text
    assert c.post("/tasks/items/1/rename", data={}).status_code == 404
    assert c.post("/tasks/9/items", data={"title": "x"}).status_code == 404
    assert c.post("/tasks/1/items", data={"title": " "}).status_code == 400
    assert c.post("/tasks/items/1/delete", data={}).headers["location"] == "/tasks#task-1"
    assert c.post("/tasks/items/1/toggle", data={}).status_code == 404


def test_sync_adds_reply_needed_once_and_closes_replied(conn):
    mail(conn, "a", 1)
    mail(conn, "b", 2, replied=1)
    mail(conn, "c", 1, label="newsletter")
    assert tasks.sync_from_mail(conn, NOW) == {"added": 2, "closed": 0}
    assert tasks.sync_from_mail(conn, NOW) == {"added": 0, "closed": 0}  # 다시 돌려도 중복 없음
    st = dict(conn.execute("SELECT email_id, status FROM tasks").fetchall())
    assert st == {"a": "todo", "b": "done"}
    conn.execute("UPDATE emails SET replied = 1 WHERE id = 'a'")
    conn.commit()
    assert tasks.sync_from_mail(conn, NOW)["closed"] == 1


def test_user_status_is_kept_on_resync(conn):
    mail(conn, "a", 1)
    tasks.sync_from_mail(conn, NOW)
    tid = conn.execute("SELECT id FROM tasks").fetchone()[0]
    assert tasks.move(conn, tid, "review", NOW)
    tasks.sync_from_mail(conn, NOW)
    assert conn.execute("SELECT status FROM tasks").fetchone()[0] == "review"


def test_move_and_add_validation(conn):
    with pytest.raises(ValueError):
        tasks.move(conn, 1, "archived")
    assert tasks.move(conn, 999, "done") is False
    with pytest.raises(ValueError):
        tasks.add(conn, "  ")
    with pytest.raises(ValueError):
        tasks.add(conn, "x", "12/01")
    tid = tasks.add(conn, "썸네일 만들기", "2026-12-12", NOW)
    assert conn.execute("SELECT source, status, due FROM tasks WHERE id = ?", (tid,)).fetchone()[:] == ("manual", "todo", "2026-12-12")


def test_done_task_leaves_missed_and_reply_list(conn):
    mail(conn, "old", 5, subject="오래된 요청")
    tasks.sync_from_mail(conn, NOW)
    assert len(missed.find(conn, NOW)["unanswered"]) == 1
    tasks.move(conn, conn.execute("SELECT id FROM tasks").fetchone()[0], "done", NOW)
    assert missed.find(conn, NOW)["unanswered"] == []
    assert build.build(conn, NOW)["reply_needed"] == []


def test_board_buckets():
    today = dt.date(2026, 12, 10)
    t = lambda due=None, source="manual", created="2026-12-10T09:00:00+09:00": {"due": due, "source": source, "created_at": created}
    assert tasks.board_bucket(t("2026-12-09"), today) == "today"
    assert tasks.board_bucket(t("2026-12-10"), today) == "today"
    assert tasks.board_bucket(t("2026-12-16"), today) == "week"
    assert tasks.board_bucket(t("2026-12-17"), today) == "later"
    assert tasks.board_bucket(t(), today) == "later"
    assert tasks.board_bucket(t(source="mail", created="2026-12-06T09:00:00+09:00"), today) == "today"
    assert tasks.board_bucket(t(source="mail", created="2026-12-07T09:00:00+09:00"), today) == "later"


def test_overview_counts_and_period(conn):
    mail(conn, "old", 5, subject="오래된 요청")
    mail(conn, "new", 1)
    tasks.sync_from_mail(conn, NOW)
    tasks.add(conn, "이번 주 마감", "2026-12-14", NOW)
    done_id = tasks.add(conn, "끝낸 일", None, NOW)
    tasks.move(conn, done_id, "done", NOW - dt.timedelta(days=3))
    ov = tasks.overview(conn, "today", NOW)
    assert ov["completion"] == {"done": 0, "left": 3, "pct": 0}  # 3일 전에 끝낸 건 '오늘'에 안 들어감
    ov = tasks.overview(conn, "7d", NOW)
    assert ov["completion"] == {"done": 1, "left": 3, "pct": 25}
    assert ov["board"] == {"today": 1, "week": 1, "later": 1}
    assert ov["pipeline"] == {"todo": 3, "doing": 0, "review": 0, "done": 1}
    assert [m["title"] for m in ov["missed"]] == ["오래된 요청"] and ov["missed"][0]["days"] == 5
    assert tasks.overview(conn, "nonsense", NOW)["period"] == "7d"


def test_parse_tags():
    assert vault.parse_tags("취미, #독서  모임,취미") == ["취미", "독서", "모임"]
    assert vault.parse_tags("") == []
    assert len(vault.parse_tags("가" * 50)[0]) == vault.MAX_TAG


def test_vault_tags_notes_related_graph(conn):
    def rec(kind, title):
        cur = conn.execute("INSERT INTO records(kind, date, title) VALUES (?, '2026-12-08', ?)", (kind, title))
        conn.commit()
        return cur.lastrowid
    a, b, c = rec("decision", "독서 중단"), rec("memo", "독서 아이디어"), rec("brief", "브리핑")
    vault.set_tags(conn, a, ["취미", "독서"])
    vault.set_tags(conn, b, ["독서"])
    assert vault.tags_of(conn, a) == ["취미", "독서"]
    assert vault.folders(conn) == {"decision": 1, "memo": 1, "brief": 1}
    assert vault.tag_counts(conn) == [("독서", 2), ("취미", 1)]
    assert [n["title"] for n in vault.notes(conn, tag="독서")] == ["독서 아이디어", "독서 중단"] or \
           {n["title"] for n in vault.notes(conn, tag="독서")} == {"독서 아이디어", "독서 중단"}
    assert [n["title"] for n in vault.notes(conn, kind="brief")] == ["브리핑"]
    assert [r["title"] for r in vault.related(conn, a)] == ["독서 아이디어"]
    g = vault.graph(conn)
    assert len(g["nodes"]) == 5 and len(g["links"]) == 3
    vault.set_tags(conn, a, [])  # 태그 비우기
    conn.execute("DELETE FROM records WHERE id = ?", (b,))  # 기록을 지우면 태그도 같이
    conn.commit()
    assert vault.tag_counts(conn) == []
