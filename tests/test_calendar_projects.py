import datetime as dt

import pytest

from aios import ROOT, db
from aios.collect import calendar, projects
from aios.google_auth import Account, AccountsConfig, NeedsLogin
from tests.fakes import FakeCalendar

TODAY = dt.date(2026, 12, 8)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def ev(i, start, end=None, title="일정"):
    key = "date" if len(start) == 10 else "dateTime"
    return {"id": i, "summary": title, "start": {key: start}, "end": {key: end or start}}


def test_calendar_merges_accounts_in_time_order(conn):
    cals = {
        "personal": FakeCalendar({"p1": ("개인", [ev("a", "2026-12-08T15:00:00+09:00", title="미팅"),
                                                   ev("b", "2026-12-09", "2026-12-10", title="종일")])}),
        "youtube": FakeCalendar({"y1": ("채널", [ev("c", "2026-12-08T09:30:00+09:00", title="촬영"),
                                                 ev("d", "2026-12-09T10:00:00+09:00", title="업로드"),
                                                 {**ev("x", "2026-12-08T11:00:00+09:00"), "status": "cancelled"}])}),
    }
    cfg = AccountsConfig(None, (Account("personal", "p@example.com"), Account("youtube", "y@example.com")))
    out = calendar.collect_all(conn, cfg, lambda r: cals[r], TODAY)
    assert out == {"personal": {"events": 2, "calendars": 1}, "youtube": {"events": 2, "calendars": 1}}
    m = calendar.merged(conn, TODAY)
    assert [(e["title"], e["account"]) for e in m["today"]] == [("촬영", "youtube"), ("미팅", "personal")]
    assert [e["title"] for e in m["tomorrow"]] == ["종일", "업로드"]
    assert m["tomorrow"][0]["all_day"] is True
    q = cals["personal"].queries[0]
    assert q[1].startswith("2026-12-08T00:00:00") and q[2].startswith("2026-12-10T00:00:00")


def test_calendar_refresh_removes_deleted_and_isolates_failure(conn):
    fake = FakeCalendar({"p1": ("개인", [ev("a", "2026-12-08T15:00:00+09:00")])})
    cfg = AccountsConfig(None, (Account("personal", "p@example.com"), Account("youtube", "y@example.com")))

    def factory(role):
        if role == "youtube":
            raise NeedsLogin(role, "토큰 없음")
        return fake

    calendar.collect_all(conn, cfg, factory, TODAY)
    fake.calendars["p1"] = ("개인", [])
    out = calendar.collect_all(conn, cfg, factory, TODAY)
    assert out["youtube"]["needs_login"] is True
    assert calendar.merged(conn, TODAY) == {"today": [], "tomorrow": []}


def test_parse_devflow_state():
    text = "# x\n\n- 현재 단계: 3 구현\n- 마지막 갱신: 2026-12-07\n- 다음 할 일: **T5** 메일 수집\n"
    assert projects.parse_state(text) == ("3 구현", "T5 메일 수집")


def test_parse_restore_state():
    text = ("# 복원\n\n## 현재 단계\n\n**5단계 — 개선 (대기)**. 복원 완료.\n\n## 게이트 기록\n\n"
            "## 다음 할 일\n\n- 다음 개선 후보 고르기\n- 둘째\n")
    assert projects.parse_state(text) == ("5단계 — 개선 (대기). 복원 완료.", "다음 개선 후보 고르기")


def test_empty_projects_root_reads_nothing(conn):
    assert projects.collect(conn, "") == [] and projects.collect(conn, None) == []


def test_collect_finds_both_kinds(conn, tmp_path):
    root = tmp_path / "solo"
    (root / "app1/docs/dev-flow").mkdir(parents=True)
    (root / "app1/docs/dev-flow/STATE.md").write_text("- 현재 단계: 2 설계\n- 다음 할 일: PRD\n", encoding="utf-8")
    (root / "restore/old/docs/restore").mkdir(parents=True)
    (root / "restore/old/docs/restore/STATE.md").write_text("## 현재 단계\n복원 중\n## 다음 할 일\n- 테스트\n", encoding="utf-8")
    (root / "app1/.venv/x/docs/dev-flow").mkdir(parents=True)
    (root / "app1/.venv/x/docs/dev-flow/STATE.md").write_text("- 현재 단계: 무시\n", encoding="utf-8")
    rows = projects.collect(conn, root)
    got = {r["path"].replace("\\", "/").split("solo/")[1]: (r["stage"], r["next_step"]) for r in rows}
    assert got == {"app1": ("2 설계", "PRD"), "restore/old": ("복원 중", "테스트")}
    assert conn.execute("SELECT count(*) FROM projects").fetchone()[0] == 2
