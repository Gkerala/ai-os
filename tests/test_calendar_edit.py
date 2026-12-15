"""일정 수정 (사용자 요청 2026-12-14): 화면에서 고친 일정만 patch(sendUpdates="none")하고 DB도 바로 갱신. 합성 데이터."""
import datetime as dt
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from aios import db
from aios.collect import calendar
from aios.google_auth import NeedsLogin
from aios.modules import brief
from aios.web.app import create_app

D = (dt.date.today() + dt.timedelta(days=2)).isoformat()
EID = "cal-a@example.com:ev1"


class _Req:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


class FakeWriter:
    def __init__(self, fail=None):
        self.patched = []
        self.fail = fail

    def events(self):
        outer = self

        class E:
            def patch(self, calendarId, eventId, body, sendUpdates):
                if outer.fail:
                    raise outer.fail
                outer.patched.append((calendarId, eventId, body, sendUpdates))
                return _Req({"id": eventId, "summary": body["summary"], "start": body.get("start"), "end": body.get("end"),
                             "location": body.get("location") or None})

            def delete(self, *a, **k):  # 지우기는 부르면 안 된다
                raise AssertionError("delete called")
        return E()


def _seed(path, start=f"{D}T15:30:00+09:00", end=f"{D}T16:30:00+09:00"):
    c = db.connect(path)
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    c.execute("INSERT INTO events(account, id, title, start_at, end_at, location, calendar) VALUES (?, ?, ?, ?, ?, ?, ?)",
              ("personal", EID, "테스트 일정", start, end, "회의실", "기본"))
    c.commit()
    return c


def test_split_event_id_uses_rightmost_colon():
    assert calendar.split_event_id("a:b:c") == ("a:b", "c")
    assert calendar.split_event_id(EID) == ("cal-a@example.com", "ev1")
    for bad in ("", "nocolon", ":x", "x:"):
        with pytest.raises(ValueError):
            calendar.split_event_id(bad)


def test_update_event_patches_without_invites_and_updates_db(tmp_path):
    c = _seed(tmp_path / "c.db")
    try:
        w = FakeWriter()
        calendar.update_event(c, "personal", w, "cal-a@example.com", "ev1",
                              calendar.event_body("바뀐 일정", D, "15:00", "16:00"))
        cal_id, ev_id, body, send = w.patched[0]
        assert (cal_id, ev_id, send) == ("cal-a@example.com", "ev1", "none")
        assert body["start"]["date"] is None and body["end"]["date"] is None  # 종일 칸은 비움
        assert body["location"] == ""  # 장소를 비우면 지운다
        r = dict(c.execute("SELECT * FROM events WHERE id = ?", (EID,)).fetchone())
        assert r["title"] == "바뀐 일정" and r["start_at"][11:16] == "15:00" and r["end_at"][11:16] == "16:00"
        assert r["location"] is None and r["calendar"] == "기본"
        assert c.execute("SELECT count(*) FROM events").fetchone()[0] == 1
        # 종일로 바꾸면 dateTime·timeZone을 비운다
        calendar.update_event(c, "personal", w, "cal-a@example.com", "ev1", calendar.event_body("종일", D, location="집"))
        b = w.patched[1][2]
        assert b["start"] == {"date": D, "dateTime": None, "timeZone": None} and b["location"] == "집"
        r = dict(c.execute("SELECT * FROM events WHERE id = ?", (EID,)).fetchone())
        assert r["start_at"] == D and r["location"] == "집"
    finally:
        c.close()


def client(tmp_path, writer, monkeypatch):
    monkeypatch.setattr(brief, "_google_roles", lambda: ["personal"])
    return TestClient(create_app(tmp_path / "w.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none",
                                 calendar_writer=writer), follow_redirects=False)


def _form(**kw):
    f = {"id": EID, "account": "personal", "title": "바뀐 일정", "date": D, "start": "15:00", "end": "", "location": "", "days": "7"}
    f.update(kw)
    return f


def test_web_edit_event(tmp_path, monkeypatch):
    _seed(tmp_path / "w.db").close()
    fw = FakeWriter()
    c = client(tmp_path, lambda role: fw, monkeypatch)
    page = c.get("/calendar").text
    assert 'action="/calendar/events/edit"' in page and f'value="{EID}"' in page and 'value="15:30"' in page
    r = c.post("/calendar/events/edit", data=_form())
    assert r.status_code == 303 and "edited=" in r.headers["location"] and r.headers["location"].startswith("/calendar?days=7")
    assert len(fw.patched) == 1 and fw.patched[0][3] == "none"
    page = c.get("/calendar").text
    assert "바뀐 일정" in page and "15:00" in page


def test_web_edit_bad_input_400_and_missing_404(tmp_path, monkeypatch):
    _seed(tmp_path / "w.db").close()
    fw = FakeWriter()
    c = client(tmp_path, lambda role: fw, monkeypatch)
    for bad in (_form(title=""), _form(date="2026-13-01"), _form(start="", end="10:00"), _form(start="25:00")):
        assert c.post("/calendar/events/edit", data=bad).status_code == 400
    assert c.post("/calendar/events/edit", data=_form(id="cal-a@example.com:nope")).status_code == 404
    assert c.post("/calendar/events/edit", data=_form(id="")).status_code == 404
    assert c.post("/calendar/events/edit", data=_form(account="work")).status_code == 404
    assert c.post("/calendar/events/edit", data=_form(account="")).status_code == 404
    assert fw.patched == []


def test_web_edit_needs_login_and_api_error(tmp_path, monkeypatch):
    _seed(tmp_path / "w.db").close()

    def needs_login(role):
        raise NeedsLogin(role, "토큰 없음")
    r = client(tmp_path, needs_login, monkeypatch).post("/calendar/events/edit", data=_form())
    assert r.status_code == 303 and "login.py" in unquote(r.headers["location"])
    r = client(tmp_path, lambda role: FakeWriter(fail=RuntimeError("403")), monkeypatch).post("/calendar/events/edit", data=_form())
    assert r.status_code == 303 and "고치지 못했어요" in unquote(r.headers["location"])
    c = db.connect(tmp_path / "w.db")
    try:
        assert c.execute("SELECT title FROM events WHERE id = ?", (EID,)).fetchone()[0] == "테스트 일정"  # 실패 땐 그대로
    finally:
        c.close()


def test_edit_defaults_local_time_and_multi_day():
    utc = dt.datetime(2026, 12, 16, 6, 30, tzinfo=dt.timezone.utc)
    d = calendar.edit_defaults({"start_at": "2026-12-16T06:30:00Z", "end_at": "2026-12-16T07:30:00Z"})
    loc = utc.astimezone()
    assert d["date"] == loc.date().isoformat() and d["start"] == loc.strftime("%H:%M") and not d["multi_day"]
    assert calendar.edit_defaults({"start_at": "2026-12-16", "end_at": "2026-12-19"})["multi_day"]
    assert not calendar.edit_defaults({"start_at": "2026-12-16", "end_at": "2026-12-17"})["multi_day"]
    assert calendar.edit_defaults({"start_at": "2026-12-16T10:00:00+09:00", "end_at": "2026-12-18T09:00:00+09:00"})["multi_day"]
    assert not calendar.edit_defaults({"start_at": "2026-12-16T23:00:00+09:00", "end_at": "2026-12-17T01:00:00+09:00"})["multi_day"]


def test_web_edit_title_only_keeps_times(tmp_path, monkeypatch):
    s, e = f"{D}T10:00:00+09:00", (dt.date.fromisoformat(D) + dt.timedelta(days=2)).isoformat() + "T09:00:00+09:00"
    _seed(tmp_path / "w.db", start=s, end=e).close()
    fw = FakeWriter()
    c = client(tmp_path, lambda role: fw, monkeypatch)
    d = calendar.edit_defaults({"start_at": s, "end_at": e})
    assert d["multi_day"] and "readonly" in c.get("/calendar").text
    same = _form(title="제목만", location="새 장소", date=d["date"], start=d["start"], end=d["end"])
    assert c.post("/calendar/events/edit", data=same).status_code == 303
    body = fw.patched[0][2]
    assert "start" not in body and "end" not in body and body["summary"] == "제목만" and body["location"] == "새 장소"
    cn = db.connect(tmp_path / "w.db")
    try:
        r = dict(cn.execute("SELECT * FROM events WHERE id = ?", (EID,)).fetchone())
        assert (r["start_at"], r["end_at"], r["title"], r["location"]) == (s, e, "제목만", "새 장소")
    finally:
        cn.close()
    # 여러 날 일정의 시각을 바꿔 보내면 하루짜리로 줄이지 않고 400
    assert c.post("/calendar/events/edit", data={**same, "start": "11:00"}).status_code == 400
    assert len(fw.patched) == 1
