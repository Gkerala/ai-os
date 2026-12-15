"""개요·메일 화면이 지금 DB 라벨을 따른다 + '답장함'·'확인함' (v0.11.2). 데이터는 합성."""
import datetime as dt

from fastapi.testclient import TestClient

from aios import db, tasks
from aios.brief import build, mailview, missed
from aios.web.app import create_app

NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))


def seed(path, now=NOW):
    c = db.connect(path)
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    for mid, lab, days in (("a", "reply_needed", 5), ("b", "reply_needed", 1), ("c", "read_only", 1)):
        c.execute("INSERT INTO emails(account, id, thread_id, subject, received_at, label) VALUES ('personal', ?, ?, ?, ?, ?)",
                  (mid, mid, "합성 메일 " + mid, (now - dt.timedelta(days=days)).isoformat(), lab))
    c.commit()
    tasks.sync_from_mail(c, now)
    build.save(c, build.build(c, now, status={"accounts": {"personal": "ok"}}))  # 아침 스냅샷
    return c


def test_live_follows_db_not_snapshot(tmp_path):
    c = seed(tmp_path / "t.db")
    mailview.relabel(c, "personal", "a", "action_needed", NOW)
    snap = build.latest(c)
    assert [m["id"] for m in snap["reply_needed"]] == ["b", "a"]  # 스냅샷은 그대로
    b = build.live(c, NOW)
    assert [m["id"] for m in b["reply_needed"]] == ["b"] and [m["id"] for m in b["action_needed"]] == ["a"]
    assert b["generated_at"] == snap["generated_at"] and b["status"] == snap["status"] and b["live"]
    mailview.mark_replied(c, "personal", "b", NOW)
    assert build.live(c, NOW)["reply_needed"] == []


def test_mark_replied_closes_task_and_missed(tmp_path):
    c = seed(tmp_path / "t.db")
    assert any(m["id"] == "a" for m in missed.find(c, NOW)["unanswered"])
    mailview.mark_replied(c, "personal", "a", NOW)
    assert not any(m["id"] == "a" for m in missed.find(c, NOW)["unanswered"])
    assert c.execute("SELECT status FROM tasks WHERE email_id = 'a'").fetchone()[0] == "done"
    assert c.execute("SELECT replied FROM emails WHERE id = 'a'").fetchone()[0] == 1
    import pytest
    with pytest.raises(LookupError):
        mailview.mark_replied(c, "personal", "zz", NOW)


def test_mail_page_folds_replied_and_counts_open(tmp_path):
    c = seed(tmp_path / "t.db")
    mailview.mark_replied(c, "personal", "a", NOW)
    m = mailview.page(c, "reply_needed", "all", None, NOW)
    assert m["counts"]["reply_needed"] == 1 and [r["id"] for r in m["rows"]] == ["b", "a"]


def client(tmp_path):
    path = tmp_path / "t.db"
    # 화면은 실제 지금 기준으로 다시 센다 — 날짜가 바뀌어도 깨지지 않게 오늘 기준으로 넣는다
    seed(path, dt.datetime.now().astimezone()).close()
    return path, TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path), follow_redirects=False)


def test_overview_reflects_relabel_and_replied_button(tmp_path):
    """'오늘' 큐(v0.16.0): 5일 지난 메일 a는 맨 위 놓친 일 묶음, 새 메일 b는 답장 필요 묶음 — 둘 다 처리 버튼."""
    path, cl = client(tmp_path)
    home = cl.get("/").text
    sec = home[home.index('id="missed"'):home.index('id="events"')]
    missed_g, mail_g = sec.split('id="reply"', 1)
    assert "합성 메일 a" in missed_g and "합성 메일 b" in mail_g and sec.count('action="/mail/replied"') == 2
    cl.post("/mail/label", data={"account": "personal", "id": "a", "label": "action_needed", "tab": "reply_needed", "period": "all"})
    home = cl.get("/").text
    missed_g = home[home.index('id="missed"'):home.index('id="reply"')]
    assert "합성 메일 a" in missed_g and "확인 안 함" in missed_g and ">확인함</button>" in missed_g
    r = cl.post("/mail/replied", data={"account": "personal", "id": "b", "back": "/"})
    assert r.status_code == 303 and r.headers["location"] == "/#reply"
    home = cl.get("/").text
    assert "합성 메일 b" not in home[home.index('id="missed"'):home.index('id="events"')]


def test_mail_page_replied_button_and_fold(tmp_path):
    path, cl = client(tmp_path)
    page = cl.get("/mail?label=reply_needed&period=all").text
    assert page.count(">답장함</button>") == 2
    r = cl.post("/mail/replied", data={"account": "personal", "id": "a", "tab": "reply_needed", "period": "all", "acc": ""})
    assert r.headers["location"] == "/mail?label=reply_needed&period=all"
    page = cl.get(r.headers["location"]).text
    assert page.count(">답장함</button>") == 1 and "답장한 메일 1건" in page
    assert cl.post("/mail/replied", data={"account": "personal", "id": "zz"}).status_code == 404
    assert cl.post("/mail/replied", data={"account": "personal", "id": "b", "back": "https://evil.example"}).headers["location"].startswith("/mail?")
