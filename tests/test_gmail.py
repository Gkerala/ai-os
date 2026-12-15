import pytest

from aios import db
from aios.collect import gmail
from aios.google_auth import Account, AccountsConfig, NeedsLogin
from tests.fakes import FakeGmail, HttpErr, msg


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def rows(conn):
    return conn.execute("SELECT * FROM emails ORDER BY id").fetchall()


def test_first_run_lists_recent_and_saves_history(conn):
    g = FakeGmail([msg("a"), msg("b"), msg("c")], profile_history="50")
    r = gmail.collect(conn, "personal", "me@example.com", g)
    assert r == {"new": 3, "dup": 0, "sent": 0, "skip": 0, "gone": 0, "mode": "first"}
    assert g.list_queries == ["newer_than:7d"] * 2  # 페이지 2개
    assert [x["id"] for x in rows(conn)] == ["a", "b", "c"]
    assert all(x["account"] == "personal" for x in rows(conn))  # 계정 표시
    assert db.get_state(conn, "gmail_history_id:personal") == "50"


def test_incremental_uses_history_no_missing_no_duplicate(conn):
    g = FakeGmail([msg("a"), msg("b")], profile_history="50")
    gmail.collect(conn, "personal", "me@example.com", g)
    g.msgs.update({"c": msg("c"), "d": msg("d")})
    g.hist = [("40", ["a"]), ("51", ["c"]), ("52", ["d", "c"])]  # 40은 이미 처리한 지점 이전
    g.profile_history = "52"
    r = gmail.collect(conn, "personal", "me@example.com", g)
    assert r["mode"] == "history" and r["new"] == 2 and r["dup"] == 0
    assert [x["id"] for x in rows(conn)] == ["a", "b", "c", "d"]
    assert db.get_state(conn, "gmail_history_id:personal") == "52"
    # 같은 history를 다시 받아도 중복 저장 안 됨
    db.set_state(conn, "gmail_history_id:personal", "50")
    r = gmail.collect(conn, "personal", "me@example.com", g)
    assert r["new"] == 0 and r["dup"] == 2 and len(rows(conn)) == 4


def test_history_expired_falls_back_to_list(conn):
    g = FakeGmail([msg("a")], profile_history="50")
    gmail.collect(conn, "personal", "me@example.com", g)
    g.history_gone = True
    g.msgs["b"] = msg("b")
    r = gmail.collect(conn, "personal", "me@example.com", g)
    assert r["mode"] == "relist" and r["new"] == 1 and r["dup"] == 1
    assert g.list_queries[-1] == "newer_than:1d"


def test_failure_mid_fetch_does_not_move_history(conn):
    g = FakeGmail([msg("a")], profile_history="50")
    gmail.collect(conn, "personal", "me@example.com", g)
    g.msgs["b"] = msg("b")
    g.hist = [("51", ["b"])]
    g.profile_history = "51"
    real_get = g.messages().get

    class Broken:
        def get(self, **kw):
            raise HttpErr(500)  # 404가 아닌 실패는 멈추고 지점을 안 옮긴다
    g.messages = lambda: Broken()
    with pytest.raises(HttpErr):
        gmail.collect(conn, "personal", "me@example.com", g)
    assert db.get_state(conn, "gmail_history_id:personal") == "50"  # 다음 실행에 다시 가져옴
    assert real_get


def test_deleted_message_skipped_and_history_moves(conn):
    # 2026-12-12 운영: history에 잡힌 메일이 가져오기 전에 지워져 404 → 매일 같은 곳에서 실패하던 버그
    g = FakeGmail([msg("a")], profile_history="50")
    gmail.collect(conn, "personal", "me@example.com", g)
    g.msgs["c"] = msg("c")
    g.hist = [("51", ["gone", "c"])]
    g.profile_history = "51"
    r = gmail.collect(conn, "personal", "me@example.com", g)
    assert r["gone"] == 1 and r["new"] == 1
    assert [x["id"] for x in rows(conn)] == ["a", "c"]
    assert db.get_state(conn, "gmail_history_id:personal") == "51"


def test_sent_marks_thread_replied_and_skips_drafts_spam(conn):
    g = FakeGmail([msg("a", thread="T", t=1), msg("s", thread="T", t=2, labels=("SENT",)),
                   msg("d", labels=("DRAFT",)), msg("x", labels=("SPAM",)), msg("z", thread="T", t=3)])
    r = gmail.collect(conn, "personal", "me@example.com", g)
    assert r["new"] == 2 and r["sent"] == 1 and r["skip"] == 2
    got = {x["id"]: x["replied"] for x in rows(conn)}
    assert got == {"a": 1, "z": 0}  # 답장 뒤에 온 메일은 아직 안 답함


def test_snippet_truncated_and_headers(conn):
    g = FakeGmail([msg("a", subject="협업 제안", frm="X <x@example.com>", snippet="가" * 1000)])
    gmail.collect(conn, "personal", "me@example.com", g)
    r = rows(conn)[0]
    assert r["subject"] == "협업 제안" and r["sender"] == "X <x@example.com>"
    assert len(r["snippet"]) == gmail.SNIPPET_MAX


def test_collect_all_one_account_failure_keeps_others(conn):
    cfg = AccountsConfig(None, (Account("personal", "me@example.com"), Account("youtube", "yt@example.com"),
                                Account("work", "w@example.com")))

    def factory(role):
        if role == "youtube":
            raise NeedsLogin(role, "토큰 없음")
        if role == "work":
            g = FakeGmail()
            g.history_gone = True
            raise HttpErr(500)
        return FakeGmail([msg("a")])

    out = gmail.collect_all(conn, cfg, factory)
    assert out["personal"]["new"] == 1
    assert out["youtube"]["needs_login"] is True
    assert out["work"]["needs_login"] is False and "HttpErr" in out["work"]["error"]
    assert len(rows(conn)) == 1
