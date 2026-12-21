import datetime as dt
import json

import pytest

from aios import db
from aios.brief import build
from aios.claude import ClaudeUnavailable
from aios.google_auth import Account, AccountsConfig, NeedsLogin
from aios.pipeline import run
from tests.fakes import FakeCalendar, FakeGmail, msg

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 12, 10, 10, 0, tzinfo=KST)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    yield c
    c.close()


def add(conn, i, days_ago, label, due=None, replied=0, subject=None):
    conn.execute("INSERT INTO emails(account, id, thread_id, sender, subject, received_at, label, reason, due, replied) "
                 "VALUES ('personal', ?, ?, '보낸이 <a@example.com>', ?, ?, ?, '이유', ?, ?)",
                 (i, i, subject or f"제목{i}", (NOW - dt.timedelta(days=days_ago)).isoformat(), label, due, replied))
    conn.commit()


def test_build_has_five_areas_and_top3_order(conn):
    add(conn, "overdue", 5, "reply_needed", due="2026-12-08")
    add(conn, "soon", 1, "reply_needed", due="2026-12-12")
    add(conn, "old", 4, "reply_needed")
    add(conn, "fresh", 0, "reply_needed")
    add(conn, "ad", 0, "newsletter")
    add(conn, "receipt", 1, "read_only")
    add(conn, "ancient_ad", 9, "newsletter")
    add(conn, "pending", 0, None)
    conn.execute("INSERT INTO projects VALUES ('C:/projects/ai-os', '3 구현', 'T12', '2026-12-10')")
    conn.execute("INSERT INTO events VALUES ('personal', 'e1', '미팅', '2026-12-10T15:00:00+09:00', NULL, NULL, '개인')")
    conn.commit()
    b = build.build(conn, NOW, {"classify": "ok"})
    assert b["generated_at"].startswith("2026-12-10T10:00")
    assert [t["ref"].split(":")[-1] for t in b["top3"]] == ["overdue", "soon", "old"]
    assert {m["id"] for m in b["reply_needed"]} == {"overdue", "soon", "old", "fresh"}
    assert [e["title"] for e in b["events"]["today"]] == ["미팅"]
    assert [m["id"] for m in b["missed"]["overdue"]] == ["overdue"]
    assert [m["id"] for m in b["missed"]["unanswered"]] == ["old"]
    assert b["projects"][0]["name"] == "ai-os"
    assert {m["id"] for m in b["others"]} == {"ad", "receipt"}  # 최근 2일만
    assert [m["id"] for m in b["unclassified"]] == ["pending"]


def test_top3_falls_back_to_events_and_projects(conn):
    conn.execute("INSERT INTO projects VALUES ('D:/x/app', '2 설계', 'PRD 쓰기', '2026-12-10')")
    conn.execute("INSERT INTO events VALUES ('personal', 'e1', '촬영', '2026-12-10', NULL, NULL, '개인')")
    conn.commit()
    b = build.build(conn, NOW)
    assert [t["title"] for t in b["top3"]] == ["일정: 촬영", "app: PRD 쓰기"]


def test_save_persists_and_replaces_same_day_record(conn, tmp_path):
    add(conn, "a", 0, "reply_needed", subject="협업 제안")
    build.save(conn, build.build(conn, NOW))
    build.save(conn, build.build(conn, NOW + dt.timedelta(hours=1)))
    assert conn.execute("SELECT count(*) FROM briefs").fetchone()[0] == 1
    recs = conn.execute("SELECT * FROM records WHERE kind = 'brief'").fetchall()
    assert len(recs) == 1 and recs[0]["source_ref"] == "brief:2026-12-10" and "협업 제안" in recs[0]["body"]
    conn.close()
    again = db.connect(tmp_path / "t.db")  # 다시 열어도 남아 있음
    assert build.latest(again)["generated_at"].startswith("2026-12-10T11:00")
    assert db.search_records(again, "협업 제안")[0]["kind"] == "brief"
    again.close()


def _cfg():
    return AccountsConfig(None, (Account("personal", "p@example.com"), Account("youtube", "y@example.com")))


def _gm(role):
    if role == "youtube":
        raise NeedsLogin(role, "토큰 없음")
    return FakeGmail([msg("m1", subject="질문 있어요"), msg("m2", subject="광고")])


def _cal(role):
    if role == "youtube":
        raise NeedsLogin(role, "토큰 없음")
    return FakeCalendar({"c": ("개인", [])})


def test_pipeline_full_run(conn, tmp_path):
    def runner(prompt, *_):
        return json.dumps({"emails": [{"id": "personal:m1", "label": "reply_needed", "reason": "질문", "due": None},
                                      {"id": "personal:m2", "label": "newsletter", "reason": "광고", "due": None}]})
    log = tmp_path / "runs.jsonl"
    proj = tmp_path / "proj" / "docs" / "dev-flow"
    proj.mkdir(parents=True)
    (proj / "STATE.md").write_text("- 현재 단계: 3 구현\n", encoding="utf-8")
    b = run(conn, _cfg(), {"projects_root": str(tmp_path)}, _gm, _cal, runner, NOW, log)
    assert b["status"]["accounts"] == {"personal": "ok", "youtube": "needs_login"}
    assert b["status"]["classify"] == "ok"
    assert [m["subject"] for m in b["reply_needed"]] == ["질문 있어요"]
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["classify"]["classified"] == 2 and rec["reply_needed"] == 1
    assert rec["projects"] == 1  # 플러그인 collect 훅으로 채워짐


def test_pipeline_limit_gives_reduced_brief_then_reclassifies(conn, tmp_path):
    def limited(*_):
        raise ClaudeUnavailable("usage limit", limit=True)
    b = run(conn, _cfg(), {"projects_root": str(tmp_path)}, _gm, _cal, limited, NOW, tmp_path / "r.jsonl")
    assert b["status"]["classify"] == "limited"
    assert len(b["unclassified"]) == 2 and b["reply_needed"] == []

    def ok(prompt, *_):
        return json.dumps({"emails": [{"id": "personal:m1", "label": "reply_needed", "reason": "질문", "due": None},
                                      {"id": "personal:m2", "label": "newsletter", "reason": "광고", "due": None}]})
    b = run(conn, _cfg(), {"projects_root": str(tmp_path)}, _gm, _cal, ok, NOW + dt.timedelta(days=1), tmp_path / "r.jsonl")
    assert b["unclassified"] == [] and len(b["reply_needed"]) == 1
