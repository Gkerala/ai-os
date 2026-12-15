"""일정 추가 (사용자 승인 2026-12-14): 폼에서 넣은 일정만 기본 캘린더에 만들고 DB에도 바로 넣는다. 합성 데이터."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from aios import db
from aios.collect import calendar
from aios.google_auth import AuthError
from aios.modules import brief
from aios.web.app import create_app

D = (dt.date.today() + dt.timedelta(days=3)).isoformat()


class _Req:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


class FakeWriter:
    def __init__(self):
        self.inserted = []

    def events(self):
        outer = self

        class E:
            def insert(self, calendarId, body, sendUpdates):
                outer.inserted.append((calendarId, body, sendUpdates))
                return _Req({"id": f"ev{len(outer.inserted)}", "summary": body["summary"], "start": body["start"],
                             "end": body["end"], "organizer": {"email": "cal-a"}})
        return E()


def test_event_body_timed_allday_and_rejects():
    b = calendar.event_body("치과", D, "14:00", "", "역 앞")
    s, e = dt.datetime.fromisoformat(b["start"]["dateTime"]), dt.datetime.fromisoformat(b["end"]["dateTime"])
    assert b["summary"] == "치과" and b["location"] == "역 앞" and e - s == dt.timedelta(hours=1) and s.tzinfo
    late = calendar.event_body("야간", D, "23:00", "01:00")
    assert dt.datetime.fromisoformat(late["end"]["dateTime"]).date() > dt.date.fromisoformat(D)
    a = calendar.event_body("휴가", D)
    assert a["start"] == {"date": D} and a["end"]["date"] > D
    for args in (("", D), ("x", "2026-13-01"), ("x", D, "", "10:00"), ("x", D, "25:00"), ("x", "1999-01-01")):
        with pytest.raises(ValueError):
            calendar.event_body(*args)


def test_add_event_inserts_primary_without_invites_and_saves(tmp_path):
    c = db.connect(tmp_path / "c.db")
    try:
        w = FakeWriter()
        with pytest.raises(ValueError):  # 모은 적 없는 계정이면 Google에 만들기 전에 멈춤
            calendar.add_event(c, "personal", w, calendar.event_body("치과", D))
        assert w.inserted == []
        c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')"); c.commit()
        calendar.add_event(c, "personal", w, calendar.event_body("치과", D, "14:00"))
        assert w.inserted[0][0] == "primary" and w.inserted[0][2] == "none"
        rows = calendar.upcoming(c, days=7)
        assert rows[0]["date"] == D and rows[0]["items"][0]["title"] == "치과" and rows[0]["items"][0]["id"] == "cal-a:ev1"
    finally:
        c.close()


def client(tmp_path, writer, monkeypatch, roles=("personal",)):
    monkeypatch.setattr(brief, "_google_roles", lambda: list(roles))
    return TestClient(create_app(tmp_path / "w.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none",
                                 calendar_writer=writer), follow_redirects=False)


def test_web_add_event(tmp_path, monkeypatch):
    fw = FakeWriter()
    cn = db.connect(tmp_path / "w.db"); cn.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')"); cn.commit(); cn.close()
    c = client(tmp_path, lambda role: fw, monkeypatch)
    assert 'action="/calendar/events"' in c.get("/calendar").text
    r = c.post("/calendar/events", data={"title": "치과", "date": D, "start": "14:00", "role": "personal", "days": "7"})
    assert r.status_code == 303 and "added=" in r.headers["location"] and len(fw.inserted) == 1
    assert "치과" in c.get("/calendar").text
    r = c.post("/calendar/events", data={"title": "", "date": D})
    assert "error=" in r.headers["location"] and len(fw.inserted) == 1


def test_web_add_event_needs_relogin_message(tmp_path, monkeypatch):
    def no_scope(role):
        raise AuthError("일정 추가 권한이 아직 없어요")
    c = client(tmp_path, no_scope, monkeypatch)
    r = c.post("/calendar/events", data={"title": "치과", "date": D})
    assert r.status_code == 303 and "error=" in r.headers["location"]
    c2 = client(tmp_path, no_scope, monkeypatch, roles=())
    assert "error=" in c2.post("/calendar/events", data={"title": "치과", "date": D}).headers["location"]
