"""할 일 분야 태그 + 자유 태그, 완료 칸 분야별 묶음 (F37, v0.11.0). 데이터는 합성."""
import datetime as dt
import sqlite3

import pytest
from fastapi.testclient import TestClient

from aios import db, tasks
from aios_health import habits
from aios.web.app import create_app

NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))


def test_migration_7_areas_mail_life_else_etc(tmp_path):
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    for v, sql in enumerate(db.MIGRATIONS[:6], start=1):
        c.executescript(f"BEGIN; {sql} PRAGMA user_version = {v}; COMMIT;")
    rows = [  # (title, source, account, email_id)
        ("알림 메일", "mail", "personal", "m1"),
        ("과제 제출", "manual", None, None),
        ("물 마시기", "manual", None, None),
    ]
    for i, (t, s, a, e) in enumerate(rows, start=1):
        c.execute("INSERT INTO tasks(id, title, source, account, email_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 't', 't')",
                  (i, t, s, a, e))
    c.execute("INSERT INTO habits(title, kind, from_task_id, created_at) VALUES ('물 마시기', 'check', 3, 't')")
    c.commit()
    c.close()
    c = db.connect(path)
    got = {r["title"]: r["area"] for r in c.execute("SELECT title, area FROM tasks")}
    assert got == {"알림 메일": "mail", "과제 제출": "etc", "물 마시기": "life"}
    c.close()


def test_areas_from_settings():
    try:
        tasks.set_areas([{"key": "proj", "label": "프로젝트", "color": "purple"}])
        assert tasks.AREAS == ("proj", "etc", "mail") and tasks.AREA_COLOR["proj"] == "var(--purple)"
        with pytest.raises(ValueError):
            tasks.set_areas([{"key": "x", "color": "pink"}])
    finally:
        tasks.set_areas()
    assert tasks.AREAS == ("work", "study", "life", "etc", "mail")


def test_new_tasks_get_area(tmp_path):
    c = db.connect(tmp_path / "t.db")
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    c.execute("INSERT INTO emails(account, id, thread_id, received_at, label) VALUES ('personal', 'x', 'x', '2026-12-01T09:00:00+09:00', 'action_needed')")
    c.commit()
    tasks.sync_from_mail(c, NOW)
    assert c.execute("SELECT area FROM tasks WHERE source = 'mail'").fetchone()[0] == "mail"
    tid = tasks.add(c, "직접 만든 일", now=NOW)
    assert c.execute("SELECT area FROM tasks WHERE id = ?", (tid,)).fetchone()[0] == "etc"
    tid2 = tasks.add(c, "영상 편집", now=NOW, area="work", tags=tasks.parse_tags("#편집, 급함 편집"))
    t = next(t for t in tasks.all_tasks(c) if t["id"] == tid2)
    assert t["area"] == "work" and t["tags"] == ["편집", "급함"]
    with pytest.raises(ValueError):
        tasks.add(c, "x", area="nope")
    hid = habits.from_task(c, tid)
    assert hid and c.execute("SELECT area FROM tasks WHERE id = ?", (tid,)).fetchone()[0] == "life"


def _seed(c, base: dt.datetime = NOW):
    """base: 이 날짜를 NOW 자리로 보고 완료 시각을 옮긴다. 화면 테스트는 실제 오늘을 넘긴다
    (완료 칸이 실제 시계로 최근 7일만 보여서, 고정 날짜면 날이 지나면 깨진다 — 2026-12-16에 깨짐)."""
    shift = base - NOW
    ids = {}
    for title, area, status, upd in [
        ("영상 A", "work", "todo", "2026-12-10T10:00:00+09:00"),
        ("영상 B", "work", "done", "2026-12-09T10:00:00+09:00"),
        ("복원 C", "life", "done", "2026-12-05T10:00:00+09:00"),
        ("오래된 D", "etc", "done", "2026-11-01T10:00:00+09:00"),
        ("메일 E", "mail", "done", "2026-12-08T10:00:00+09:00"),
        ("메일 F", "mail", "done", "2026-12-07T10:00:00+09:00"),
    ]:
        tid = tasks.add(c, title, now=NOW, area=area)
        upd = (dt.datetime.fromisoformat(upd) + shift).isoformat(timespec="seconds")
        c.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?", (status, upd, tid))
        ids[title] = tid
    c.commit()
    tasks.set_tags(c, ids["영상 A"], "work", ["급함"])
    tasks.set_tags(c, ids["복원 C"], "life", ["급함"])
    return ids


def test_group_done_recent_and_mail_folded(tmp_path):
    c = db.connect(tmp_path / "t.db")
    _seed(c)
    done = [t for t in tasks.all_tasks(c) if t["status"] == "done"]
    g = tasks.group_done(done, NOW)
    assert [(x["area"], len(x["items"]), x["fold"]) for x in g["groups"]] == [
        ("work", 1, False), ("life", 1, False), ("mail", 2, True)]
    assert g["older"] == 1
    allg = tasks.group_done(done, NOW, recent_days=None)
    assert allg["older"] == 0 and any(x["area"] == "etc" for x in allg["groups"])


def client(tmp_path):
    path = tmp_path / "t.db"
    return path, TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path), follow_redirects=False)


def test_board_filters_apply_to_all_columns(tmp_path):
    path, c = client(tmp_path)
    conn = db.connect(path)
    _seed(conn, dt.datetime.now(NOW.tzinfo))
    conn.close()
    page = c.get("/tasks?tag=급함").text
    assert "영상 A" in page and "영상 B" not in page and "메일 E" not in page
    page = c.get("/tasks?area=work").text
    assert "영상 A" in page and "영상 B" in page and "복원 C" not in page
    page = c.get("/tasks/done?area=life").text
    assert "복원 C" in page and "영상 B" not in page
    assert 'href="/tasks/todo?area=life"' in page  # 단계 탭도 필터 유지


def test_done_column_groups_and_more_link(tmp_path, monkeypatch):
    path, c = client(tmp_path)
    conn = db.connect(path)
    _seed(conn)
    conn.close()
    monkeypatch.setattr(tasks, "_now", lambda now=None: now or NOW)
    page = c.get("/tasks").text
    col = page[page.index('id="col-done"'):]
    assert "메일 처리 <b>2</b>건" in col and "<details class=\"dgroup fold\">" in col
    assert "오래된 D" not in col and 'href="/tasks/done">더 보기' in col
    stage = c.get("/tasks/done").text
    assert "오래된 D" in stage and "메일 처리 <b>2</b>건" in stage


def test_change_tags_on_card_keeps_filter(tmp_path):
    path, c = client(tmp_path)
    r = c.post("/tasks", data={"title": "새 일", "due": "", "area": "study", "tags": "#시험 정리",
                               "back": "/tasks?area=study"})
    assert r.status_code == 303 and r.headers["location"] == "/tasks?area=study"
    conn = db.connect(path)
    t = tasks.all_tasks(conn)[0]
    assert t["area"] == "study" and t["tags"] == ["시험", "정리"]
    conn.close()
    r = c.post(f"/tasks/{t['id']}/tags", data={"area": "life", "tags": "건강", "back": "/tasks?area=study&x=1"})
    assert r.headers["location"] == f"/tasks?area=study#task-{t['id']}"
    conn = db.connect(path)
    t = tasks.all_tasks(conn)[0]
    assert t["area"] == "life" and t["tags"] == ["건강"]
    conn.close()
    assert c.post(f"/tasks/{t['id']}/tags", data={"area": "nope"}).status_code == 400
    assert c.post("/tasks/999/tags", data={"area": "etc"}).status_code == 404
    assert c.post(f"/tasks/{t['id']}/tags", data={"area": "etc", "tags": "건강", "back": "//evil.example/tasks"}).headers["location"].startswith("/tasks#")
    page = c.get("/tasks").text
    assert "태그 바꾸기" in page and 'class="area"' in page and "#건강" in page


def test_mail_filter_form_defaults_to_etc_and_rejects_mail(tmp_path):
    path, c = client(tmp_path)
    page = c.get("/tasks?area=mail").text
    assert '<option value="etc" selected>' in page
    assert c.post("/tasks", data={"title": "x", "due": "", "area": "mail"}).status_code == 400


def test_delete_manual_task_only(tmp_path):
    """직접 넣은 할 일은 지워지고(세부 항목·태그도), 메일 할 일은 404로 남는다."""
    from fastapi.testclient import TestClient
    from aios import db
    from aios.web.app import create_app
    path = tmp_path / "t.db"
    c = TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path / "none"),
                   follow_redirects=False)
    c.post("/tasks", data={"title": "지울 일", "due": "", "tags": "임시"})
    c.post("/tasks/1/items", data={"title": "세부"})
    assert 'action="/tasks/1/delete"' in c.get("/tasks").text
    r = c.post("/tasks/1/delete", data={"back": "/tasks/todo"})
    assert r.status_code == 303 and r.headers["location"] == "/tasks/todo"
    conn = db.connect(path)
    try:
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM task_items").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM task_tags").fetchone()[0] == 0
        conn.execute("INSERT INTO tasks(title, status, source, account, email_id, created_at, updated_at) "
                     "VALUES ('메일 일', 'todo', 'mail', 'a', 'm1', '2026-12-01T00:00:00', '2026-12-01T00:00:00')")
        conn.commit()
        tid = conn.execute("SELECT id FROM tasks").fetchone()[0]
    finally:
        conn.close()
    assert c.post(f"/tasks/{tid}/delete", data={}).status_code == 404
    assert f'action="/tasks/{tid}/delete"' not in c.get("/tasks").text


def test_edit_task_title_and_due(tmp_path):
    """할 일 제목·마감 고치기(v0.26.0): 마감 비우면 없앰, 빈 제목·틀린 마감은 400, 없는 할 일은 404, 메일 할 일도 됨."""
    path, c = client(tmp_path)
    c.post("/tasks", data={"title": "옛 제목", "due": "2026-12-20"})
    assert 'action="/tasks/1/edit"' in c.get("/tasks").text
    r = c.post("/tasks/1/edit", data={"title": " 새 제목 ", "due": "2026-12-22", "back": "/tasks/todo"})
    assert r.status_code == 303 and r.headers["location"] == "/tasks/todo#task-1"
    conn = db.connect(path)
    try:
        assert tuple(conn.execute("SELECT title, due FROM tasks WHERE id = 1").fetchone()) == ("새 제목", "2026-12-22")
        assert c.post("/tasks/1/edit", data={"title": "새 제목", "due": ""}).status_code == 303
        assert conn.execute("SELECT due FROM tasks WHERE id = 1").fetchone()[0] is None
        assert c.post("/tasks/1/edit", data={"title": "  ", "due": ""}).status_code == 400
        assert c.post("/tasks/1/edit", data={"title": "x", "due": "12/22"}).status_code == 400
        assert c.post("/tasks/99/edit", data={"title": "x", "due": ""}).status_code == 404
        conn.execute("INSERT INTO tasks(title, status, source, account, email_id, created_at, updated_at) "
                     "VALUES ('메일 일', 'todo', 'mail', 'a', 'm1', '2026-12-01T00:00:00', '2026-12-01T00:00:00')")
        conn.commit()
        assert c.post("/tasks/2/edit", data={"title": "메일 일 고침", "due": ""}).status_code == 303
        tasks.sync_from_mail(conn)  # 동기화가 고친 제목을 덮어쓰지 않는다
        assert conn.execute("SELECT title FROM tasks WHERE id = 2").fetchone()[0] == "메일 일 고침"
    finally:
        conn.close()
