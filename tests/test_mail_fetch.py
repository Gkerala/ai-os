"""메일 화면 '새 메일 받기' 버튼: 뒤에서 받고(v0.33.0) 이어서 미분류 메일만 분류(v0.34.0), 하는 중에는 두 번 시작하지 않는다. 데이터는 합성."""
import json
import threading

from fastapi.testclient import TestClient

from aios import claude, db, jobs, pipeline
from aios.web.app import create_app

JSON = {"Accept": "application/json"}


def client(tmp_path, collector):
    return TestClient(create_app(tmp_path / "t.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none",
                                 mail_collector=collector), follow_redirects=False)


def wait():
    if jobs._mail_thread:
        jobs._mail_thread.join(5)
    assert not jobs._mail_lock.locked()


def test_page_shows_button_and_never_fetched(tmp_path):
    c = client(tmp_path, lambda conn: {})
    page = c.get("/mail").text
    assert 'action="/mail/fetch"' in page and "새 메일 받기" in page
    assert "매일 브리핑 때 받아요" in page


def add_mail(conn, mid, label=None):
    conn.execute("INSERT INTO accounts(role, email) VALUES ('personal', 'p@example.com') ON CONFLICT(role) DO NOTHING")
    conn.execute("INSERT INTO emails(account, id, thread_id, sender, subject, snippet, received_at, label) "
                 "VALUES ('personal', ?, ?, '합성 보낸이', ?, '합성 앞부분', '2026-12-14T09:00:00+09:00', ?)",
                 (mid, mid, "합성 제목 " + mid, label))
    conn.commit()


def label_runner(sent):
    def runner(prompt, *_):
        items = json.loads(prompt.split("메일 목록(JSON):\n", 1)[1])
        sent.extend(i["id"] for i in items)
        return json.dumps({"emails": [{"id": i["id"], "label": "read_only", "reason": "합성 이유", "due": None,
                                       "subject_ko": None} for i in items]}, ensure_ascii=False)
    return runner


def test_fetch_then_classifies_only_unlabeled(tmp_path):
    sent = []

    def collector(conn):
        add_mail(conn, "old", "newsletter")  # 이미 칸이 있는 메일 — 다시 보내지 않는다
        add_mail(conn, "n1")
        add_mail(conn, "n2")
        return {"personal": {"new": 2, "dup": 1}, "youtube": {"new": 1}}

    c = TestClient(create_app(tmp_path / "t.db", label_runner(sent), guard=False, projects_root=tmp_path / "none",
                              mail_collector=collector), follow_redirects=False)
    r = c.post("/mail/fetch", headers=JSON)
    assert r.status_code == 200 and r.json()["started"] is True
    wait()
    assert sorted(sent) == ["personal:n1", "personal:n2"]
    s = c.get("/mail/fetch/status").json()
    assert s["running"] is False and s["phase"] is None and s["new"] == 3 and s["classified"] == 2
    assert s["error"] is None and s["classify_error"] is None and s["errors"] == {}
    page = c.get("/mail").text
    assert "새 메일 3통을 받았어요" in page and "2통을 칸에 나눴어요" in page
    con = db.connect(tmp_path / "t.db")
    labels = dict(con.execute("SELECT id, label FROM emails").fetchall())
    assert labels == {"old": "newsletter", "n1": "read_only", "n2": "read_only"}


def test_classify_phase_shown_while_running(tmp_path):
    gate, entered = threading.Event(), threading.Event()

    def slow_runner(prompt, *a):
        entered.set()
        gate.wait(5)
        return label_runner([])(prompt, *a)

    def collector(conn):
        add_mail(conn, "n1")
        return {"personal": {"new": 1}}

    c = TestClient(create_app(tmp_path / "t.db", slow_runner, guard=False, projects_root=tmp_path / "none",
                              mail_collector=collector), follow_redirects=False)
    c.post("/mail/fetch", headers=JSON)
    assert entered.wait(5)
    s = c.get("/mail/fetch/status").json()
    assert s["running"] is True and s["phase"] == "classify" and s["new"] == 1
    page = c.get("/mail").text
    assert "분류 중…" in page and "칸을 나누는 중이에요" in page
    assert c.post("/mail/fetch", headers=JSON).json()["started"] is False  # 분류 중에도 두 번 시작 안 함
    gate.set()
    wait()
    assert c.get("/mail/fetch/status").json()["classified"] == 1


def test_classify_failure_keeps_mail_and_shows_one_line(tmp_path):
    def limited(*a, **k):
        raise claude.ClaudeUnavailable("한도 원문", limit=True)

    def collector(conn):
        add_mail(conn, "n1")
        return {"personal": {"new": 1}}

    c = TestClient(create_app(tmp_path / "t.db", limited, guard=False, projects_root=tmp_path / "none",
                              mail_collector=collector), follow_redirects=False)
    c.post("/mail/fetch", headers=JSON)
    wait()
    s = c.get("/mail/fetch/status").json()
    assert s["error"] is None and s["new"] == 1 and s["classified"] == 0
    assert "Claude 사용 한도" in s["classify_error"] and "한도 원문" not in s["classify_error"]
    page = c.get("/mail").text
    assert "새 메일 1통을 받았어요" in page and "분류하지 못했어요(Claude 사용 한도)" in page
    con = db.connect(tmp_path / "t.db")
    assert con.execute("SELECT label FROM emails WHERE id = 'n1'").fetchone()[0] is None  # 받은 메일은 남고 미분류
    assert not jobs._mail_lock.locked()


def test_bad_model_output_counts_failed(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect(path)

    def collector(conn):
        add_mail(conn, "n1")
        return {"personal": {"new": 1}}

    s = jobs.fetch_mail(path, collector, lambda conn: __import__("aios.brief.classify", fromlist=["x"]).classify_pending(
        conn, lambda *a: "형식 아님"))
    assert s["classified"] == 0 and "1통은 분류하지 못했어요" in s["classify_error"]
    c.close()


def test_second_press_while_running_does_not_start_again(tmp_path):
    gate, entered, calls = threading.Event(), threading.Event(), []

    def slow(conn):
        calls.append(1)
        entered.set()
        gate.wait(5)
        return {"personal": {"new": 0}}

    c = client(tmp_path, slow)
    assert c.post("/mail/fetch", headers=JSON).json()["started"] is True
    assert entered.wait(5)
    second = c.post("/mail/fetch", headers=JSON).json()
    assert second["started"] is False and second["running"] is True
    page = c.get("/mail").text
    assert "받는 중…" in page and "disabled" in page and "메일을 받는 중이에요" in page
    gate.set()
    wait()
    assert calls == [1]
    assert "새 메일이 없어요" in c.get("/mail").text


def test_form_post_without_script_redirects_to_mail(tmp_path):
    c = client(tmp_path, lambda conn: {})
    r = c.post("/mail/fetch")
    assert r.status_code == 303 and r.headers["location"] == "/mail"
    wait()


def test_account_error_and_total_failure_shown(tmp_path):
    c = client(tmp_path, lambda conn: {"personal": {"new": 1}, "naver": {"error": "로그인 실패", "needs_login": True}})
    c.post("/mail/fetch", headers=JSON)
    wait()
    s = c.get("/mail/fetch/status").json()
    assert s["new"] == 1 and s["error"] is None and s["errors"]["naver"]["needs_login"] is True
    assert "naver 계정: 다시 로그인이 필요해요" in c.get("/mail").text

    def boom(conn):
        raise RuntimeError("연결 끊김")

    (tmp_path / "b").mkdir()
    c2 = client(tmp_path / "b", boom)
    c2.post("/mail/fetch", headers=JSON)
    wait()
    s2 = c2.get("/mail/fetch/status").json()
    assert s2["running"] is False and "RuntimeError" in s2["error"]
    assert "받지 못했어요" in c2.get("/mail").text
    assert not jobs._mail_lock.locked()  # 실패해도 다음에 다시 누를 수 있다


def test_all_accounts_failed_is_error(tmp_path):
    path = tmp_path / "t.db"
    db.connect(path).close()
    summary = jobs.fetch_mail(path, lambda conn: {"personal": {"error": "x", "needs_login": False}})
    assert summary["new"] == 0
    c = db.connect(path)
    assert jobs.mail_fetch_status(c)["error"] == "모든 계정에서 받지 못했어요"


def test_collect_mail_uses_gmail_and_imap_without_classify(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(pipeline.gmail, "collect_all", lambda conn, cfg, f: seen.append("gmail") or {"a": {"new": 1}})
    monkeypatch.setattr(pipeline.imap, "collect_all", lambda conn, cfg, o: seen.append("imap") or {"b": {"new": 2}})
    monkeypatch.setattr(pipeline.classify, "classify_pending",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("분류 호출")))
    assert pipeline.collect_mail(None, object()) == {"a": {"new": 1}, "b": {"new": 2}}
    assert seen == ["gmail", "imap"]
