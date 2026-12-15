"""메일 칸을 사람이 직접 고침 (F36 보강, v0.11.1). 데이터는 합성."""
import datetime as dt

from fastapi.testclient import TestClient

from aios import db, tasks, weekly
from aios.brief import classify, mailview
from aios.web.app import create_app

NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))


def seed(path):
    c = db.connect(path)
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    for mid, lab in (("m1", "reply_needed"), ("m2", "reply_needed"), ("m3", None)):
        c.execute("INSERT INTO emails(account, id, thread_id, subject, received_at, label) VALUES ('personal', ?, ?, ?, ?, ?)",
                  (mid, mid, "합성 제목 " + mid, "2026-12-09T09:00:00+09:00", lab))
    c.commit()
    tasks.sync_from_mail(c, NOW)
    return c


def test_relabel_marks_user_and_keeps_model_label(tmp_path):
    c = seed(tmp_path / "t.db")
    res = mailview.relabel(c, "personal", "m1", "action_needed", NOW)
    assert res == {"from": "reply_needed", "to": "action_needed", "task": "kept"}
    r = c.execute("SELECT label, label_by, label_model FROM emails WHERE id = 'm1'").fetchone()
    assert tuple(r) == ("action_needed", "user", "reply_needed")
    mailview.relabel(c, "personal", "m1", "read_only", NOW)  # 두 번 고쳐도 처음 모델 라벨은 그대로
    assert c.execute("SELECT label_model FROM emails WHERE id = 'm1'").fetchone()[0] == "reply_needed"
    assert c.execute("SELECT status FROM tasks WHERE email_id = 'm1'").fetchone()[0] == "done"  # 할 일 칸 밖 → 완료
    assert mailview.user_fixes(c) == [{"model": "reply_needed", "user": "read_only", "n": 1}]


def test_relabel_to_pending_adds_task_and_bad_input(tmp_path):
    c = seed(tmp_path / "t.db")
    assert mailview.relabel(c, "personal", "m3", "action_needed", NOW)["task"] == "added"
    assert c.execute("SELECT area FROM tasks WHERE email_id = 'm3'").fetchone()[0] == "mail"
    import pytest
    with pytest.raises(ValueError):
        mailview.relabel(c, "personal", "m3", "promo", NOW)
    with pytest.raises(LookupError):
        mailview.relabel(c, "personal", "nope", "read_only", NOW)


def test_classify_does_not_overwrite_user_label(tmp_path):
    import json
    c = seed(tmp_path / "t.db")
    mailview.relabel(c, "personal", "m2", "action_needed", NOW)
    c.execute("UPDATE emails SET label = NULL WHERE id IN ('m2', 'm3')")  # 어떤 이유로 다시 분류 대상이 되어도
    c.commit()
    seen = []

    def runner(prompt, instruction, purpose):
        items = json.loads(prompt.split("메일 목록(JSON):\n", 1)[1])
        seen.extend(i["id"] for i in items)
        return json.dumps({"emails": [{"id": i["id"], "label": "reply_needed", "reason": "r", "due": None} for i in items]})
    classify.classify_pending(c, runner)
    assert seen == ["personal:m3"]  # 사람이 고친 m2는 모델에 보내지도 덮어쓰지도 않는다
    assert c.execute("SELECT label FROM emails WHERE id = 'm3'").fetchone()[0] == "reply_needed"


def test_rules_have_account_security_example():
    assert "정기 비밀번호 변경" in classify.RULES and "답장할 상대가 없으므로" in classify.RULES


def test_mail_page_relabel_form(tmp_path):
    path = tmp_path / "t.db"
    seed(path).close()
    cl = TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path), follow_redirects=False)
    page = cl.get("/mail?label=reply_needed&period=all").text
    assert page.count('action="/mail/label"') == 2 and "칸 바꾸기" in page
    r = cl.post("/mail/label", data={"account": "personal", "id": "m1", "label": "action_needed",
                                     "tab": "reply_needed", "period": "all", "acc": ""})
    assert r.status_code == 303 and r.headers["location"] == "/mail?label=reply_needed&period=all&moved=action_needed"
    page = cl.get(r.headers["location"]).text
    assert "확인 필요" in page and "옮겼어요" in page and page.count('action="/mail/label"') == 1
    page = cl.get("/mail?label=action_needed&period=all").text
    assert "직접 고침" in page
    assert cl.post("/mail/label", data={"account": "personal", "id": "m1", "label": "x"}).status_code == 400
    assert cl.post("/mail/label", data={"account": "personal", "id": "zz", "label": "read_only"}).status_code == 404


def test_weekly_counts_user_fixes(tmp_path):
    c = seed(tmp_path / "t.db")
    mailview.relabel(c, "personal", "m1", "action_needed", NOW)
    r = weekly.report(c, tmp_path, NOW.date())
    assert r["label_fixes"] == [{"model": "reply_needed", "user": "action_needed", "n": 1}]
    assert "사람이 고친 메일 칸" in weekly.to_markdown(r) and "reply_needed→action_needed 1" in weekly.to_markdown(r)
