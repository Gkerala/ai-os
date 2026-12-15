"""메일 6칸 분류 (PRD F35): 6번 마이그레이션, 놓친 일·할 일·브리핑·주간 점검이 새 라벨을 쓰는지."""
import datetime as dt
import json
import sqlite3

import pytest

from aios import db, tasks
from aios.brief import build, classify, missed
from aios.web.common import LABEL_KO

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 12, 10, 10, 0, tzinfo=KST)
LABELS = ["reply_needed", "action_needed", "read_only", "newsletter", "notification", "spam_suspect"]


def test_label_lists_agree():
    assert list(LABEL_KO) == LABELS
    assert classify.SCHEMA["properties"]["emails"]["items"]["properties"]["label"]["enum"] == LABELS
    assert all(lab in classify.RULES for lab in LABELS) and "애매하면 위쪽 칸" in classify.RULES


def test_migration_6_maps_old_labels(tmp_path):
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    for v, sql in enumerate(db.MIGRATIONS[:5], start=1):
        c.executescript(f"BEGIN; {sql} PRAGMA user_version = {v}; COMMIT;")
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    for i, lab in enumerate(["reply_needed", "read_only", "promo", None]):
        c.execute("INSERT INTO emails(account, id, thread_id, received_at, label, reason, due, replied) "
                  "VALUES ('personal', ?, ?, '2026-12-01T09:00:00+09:00', ?, '이유', '2026-12-20', 1)", (str(i), str(i), lab))
    c.commit()
    c.close()
    c = db.connect(path)
    got = {r["id"]: r["label"] for r in c.execute("SELECT id, label FROM emails")}
    assert got == {"0": "reply_needed", "1": "read_only", "2": "newsletter", "3": None}
    r = c.execute("SELECT reason, due, replied FROM emails WHERE id = '2'").fetchone()
    assert tuple(r) == ("이유", "2026-12-20", 1)
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO emails(account, id, thread_id, received_at, label) VALUES ('personal', 'x', 'x', 't', 'promo')")
    for lab in LABELS:
        c.execute("INSERT INTO emails(account, id, thread_id, received_at, label) VALUES ('personal', ?, ?, 't', ?)", (lab, lab, lab))
    idx = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'emails'")}
    assert {"emails_unclassified", "emails_received"} <= idx
    c.close()


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    yield c
    c.close()


def add(conn, i, days_ago, label, due=None, replied=0):
    conn.execute("INSERT INTO emails(account, id, thread_id, sender, subject, received_at, label, due, replied) "
                 "VALUES ('personal', ?, ?, '보낸이 <a@example.com>', ?, ?, ?, ?, ?)",
                 (i, i, f"제목{i}", (NOW - dt.timedelta(days=days_ago)).isoformat(), label, due, replied))
    conn.commit()


def test_missed_catches_action_needed_and_skips_spam_deadline(conn):
    add(conn, "payfail", 4, "action_needed")                 # 결제 실패 같은 확인 필요 → 놓친 일
    add(conn, "receipt", 5, "read_only")
    add(conn, "notice", 5, "notification")
    add(conn, "phish", 1, "spam_suspect", due="2026-12-08")  # 가짜 기한 → 놓친 일 아님
    add(conn, "renew", 1, "action_needed", due="2026-12-09")  # 기한 지난 확인 필요 → overdue
    m = missed.find(conn, NOW)
    assert [r["id"] for r in m["unanswered"]] == ["payfail"]
    assert [r["id"] for r in m["overdue"]] == ["renew"]


def test_action_needed_becomes_task_and_done_removes_from_missed(conn):
    add(conn, "payfail", 4, "action_needed")
    add(conn, "ad", 4, "newsletter")
    tasks.sync_from_mail(conn, NOW)
    rows = conn.execute("SELECT id, email_id FROM tasks WHERE source = 'mail'").fetchall()
    assert [r["email_id"] for r in rows] == ["payfail"]
    tasks.move(conn, rows[0]["id"], "done", NOW)
    assert missed.find(conn, NOW)["unanswered"] == []


def test_brief_lists_action_needed_and_others(conn):
    add(conn, "q", 0, "reply_needed")
    add(conn, "pay", 0, "action_needed", due="2026-12-12")
    for i, lab in enumerate(["read_only", "newsletter", "notification", "spam_suspect"]):
        add(conn, f"o{i}", 0, lab)
    b = build.build(conn, NOW)
    assert [m["id"] for m in b["reply_needed"]] == ["q"]
    assert [m["id"] for m in b["action_needed"]] == ["pay"]
    assert {m["id"] for m in b["others"]} == {"o0", "o1", "o2", "o3"}
    assert any(t["title"] == "확인: 제목pay" for t in b["top3"])
    assert "확인 필요 1건" in build.summary_text(b)
    json.dumps(b, ensure_ascii=False)


# ---------- 메일 화면 /mail (F36) ----------
from fastapi.testclient import TestClient  # noqa: E402

from aios.brief import mailview  # noqa: E402
from aios.web.app import create_app  # noqa: E402


def test_defang_hides_links_and_addresses():
    t = mailview.defang("지금 https://evil.example/login 또는 www.bad.top 접속, 문의 x@phish.kr, bank-secure.com/verify")
    assert "http" not in t and "www." not in t and "@" not in t and ".com" not in t and t.count("[링크 가림]") == 3


def mail_client(tmp_path):
    path = tmp_path / "w.db"
    c = db.connect(path)
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com'), ('youtube', 'y@example.com')")
    recent = dt.datetime.now().astimezone() - dt.timedelta(days=1)
    old = recent - dt.timedelta(days=20)
    rows = [("personal", "a", "reply_needed", "질문 있어요", "보낸이 <a@example.com>", "내용", recent),
            ("personal", "b", "action_needed", "결제 실패", "결제 <p@example.com>", "결제 수단 갱신", recent),
            ("youtube", "c", "newsletter", "할인", "광고 <n@example.com>", "세일", recent),
            ("personal", "d", "spam_suspect", "계정 정지 www.bad.top", "은행 <x@phish.kr>",
             "<a href='https://evil.example'>여기</a> https://evil.example/login 에서 로그인", recent),
            ("personal", "e", "read_only", "옛 영수증", "상점 <s@example.com>", "영수증", old),
            ("personal", "f", None, "미분류 메일", "누군가 <z@example.com>", "", recent)]
    for acc, i, lab, subj, snd, snip, t in rows:
        c.execute("INSERT INTO emails(account, id, thread_id, sender, subject, snippet, received_at, label, reason) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '이유')", (acc, i, i, snd, subj, snip, t.isoformat(), lab))
    c.commit()
    c.close()
    return TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path / "no-root", env="prod"))


def test_mail_page_tabs_counts_and_filters(tmp_path):
    cl = mail_client(tmp_path)
    t = cl.get("/mail").text
    assert "질문 있어요" in t and "결제 실패" not in t            # 기본 탭 = 답장 필요
    for ko in LABEL_KO.values():
        assert ko in t
    assert "미분류" in t and 'href="/mail"' in t                 # 미분류 탭(있을 때), 메뉴에 메일
    assert "결제 실패" in cl.get("/mail?label=action_needed").text
    assert "옛 영수증" not in cl.get("/mail?label=read_only").text          # 7일 밖
    assert "옛 영수증" in cl.get("/mail?label=read_only&period=30d").text
    assert "할인" not in cl.get("/mail?label=newsletter&account=personal").text
    assert "할인" in cl.get("/mail?label=newsletter&account=youtube").text
    assert cl.get("/mail?label=bogus&period=bogus&account=nobody").status_code == 200


def test_mail_spam_tab_has_no_clickable_links(tmp_path):
    t = mail_client(tmp_path).get("/mail?label=spam_suspect").text
    body = t.split('id="mail-list"', 1)[1]
    assert "evil.example" not in body and "phish.kr" not in body and "bad.top" not in body
    assert "<a href='https" not in body and '<a href="http' not in body
    assert "[링크 가림]" in body and "링크를 열거나 답장하지 마세요" in t
