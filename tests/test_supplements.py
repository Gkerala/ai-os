"""영양제: 남은 수(모름 포함)·습관 체크로 줄이기 (합성 데이터)."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from aios import db, prefs
from aios_health import habits, supplements
from aios.web.app import create_app

T = dt.date(2026, 12, 9)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "s.db")
    yield c
    c.close()


def test_add_validate_and_unknown(conn):
    sid = supplements.add(conn, " 합성알약A ", "브랜드X", 2, "", None)
    s = supplements.get(conn, sid)
    assert (s["name"], s["brand"], s["per_dose"], s["unit"], s["remaining"]) == ("합성알약A", "브랜드X", 2.0, "알", None)
    assert supplements.parse_remaining("", False) is None and supplements.parse_remaining("30", True) is None
    assert supplements.parse_remaining("30") == 30.0
    for bad in [dict(name=""), dict(name="x", per_dose=0), dict(name="x", remaining=-1), dict(name="x", habit_id=999)]:
        with pytest.raises(ValueError):
            supplements.add(conn, **bad)
    with pytest.raises(ValueError):
        supplements.parse_remaining("abc")


def test_habit_check_deducts_once_and_undo(conn):
    hid = habits.add(conn, "합성습관")
    a = supplements.add(conn, "A", per_dose=1, remaining=10, habit_id=hid)
    b = supplements.add(conn, "B", per_dose=3, remaining=None, habit_id=hid)  # 모름
    c = supplements.add(conn, "C", per_dose=3, remaining=2, habit_id=hid)     # 1회분보다 적게 남음
    habits.log(conn, hid, today=T)                     # 체크
    assert supplements.get(conn, a)["remaining"] == 9
    assert supplements.get(conn, b)["remaining"] is None
    assert supplements.get(conn, c)["remaining"] == 0
    habits.log(conn, hid, value="1", today=T)          # 이미 체크된 날 다시 '했음' → 두 번 빼지 않음
    assert supplements.get(conn, a)["remaining"] == 9
    habits.log(conn, hid, today=T)                     # 풀기 → 되돌림
    assert supplements.get(conn, a)["remaining"] == 10 and supplements.get(conn, c)["remaining"] == 2
    habits.log(conn, hid, day=(T - dt.timedelta(days=2)).isoformat(), value="1", today=T)  # 지난날 고치기도 반영
    assert supplements.get(conn, a)["remaining"] == 9


def test_set_remaining_bakes_in_past_takes(conn):
    hid = habits.add(conn, "합성습관")
    a = supplements.add(conn, "A", remaining=10, habit_id=hid)
    habits.log(conn, hid, today=T)
    supplements.set_remaining(conn, a, 50)            # 세어 보니 50
    habits.log(conn, hid, today=T)                    # 체크를 풀어도 50에 더하지 않음
    assert supplements.get(conn, a)["remaining"] == 50
    supplements.set_remaining(conn, a, None)
    assert supplements.get(conn, a)["remaining"] is None


def test_refill_needs_known_count(conn):
    a = supplements.add(conn, "A", remaining=None)
    with pytest.raises(ValueError):
        supplements.refill(conn, a, 60)
    supplements.set_remaining(conn, a, 5)
    assert supplements.refill(conn, a, 60) == 65
    with pytest.raises(LookupError):
        supplements.refill(conn, 999, 1)


def test_status_days_and_low_count(conn):
    daily = habits.add(conn, "매일습관")
    weekly = habits.add(conn, "격일습관", days=habits.parse_days(["0", "2", "4"]))  # 주 3일
    supplements.add(conn, "넉넉", per_dose=1, remaining=100, habit_id=daily)
    supplements.add(conn, "곧", per_dose=3, remaining=15, habit_id=daily)      # 5회 = 5일
    supplements.add(conn, "주3", per_dose=1, remaining=3, habit_id=weekly)     # 3회 = 7일
    supplements.add(conn, "빈통", remaining=0)
    supplements.add(conn, "모름", remaining=None)
    rows = {s["name"]: s for s in supplements.all_supplements(conn, T)}
    assert (rows["넉넉"]["state"], rows["넉넉"]["days"]) == ("ok", 100)
    assert (rows["곧"]["state"], rows["곧"]["doses"], rows["곧"]["days"]) == ("low", 5, 5)
    assert (rows["주3"]["state"], rows["주3"]["days"]) == ("low", 7)
    assert rows["빈통"]["state"] == "empty" and rows["모름"]["state"] == "unknown" and rows["모름"]["days"] is None
    assert supplements.low_count(conn) == 3


def test_delete_cascades_takes(conn):
    hid = habits.add(conn, "합성습관")
    a = supplements.add(conn, "A", remaining=5, habit_id=hid)
    habits.log(conn, hid, today=T)
    assert supplements.delete(conn, a) and not supplements.delete(conn, a)
    assert conn.execute("SELECT count(*) FROM supplement_takes").fetchone()[0] == 0


# ---------- 웹 ----------
def client(tmp_path):
    return TestClient(create_app(tmp_path / "w.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none"),
                      follow_redirects=False)


def test_page_add_check_count_and_badge(tmp_path):
    c = client(tmp_path)
    assert "아직 영양제가 없어요" in c.get("/supplements").text
    c.post("/habits", data={"title": "합성습관", "kind": "check"})
    r = c.post("/supplements", data={"name": "합성알약", "per_dose": "3", "unit": "알", "remaining": "", "unknown": "1", "habit_id": "1"})
    assert r.status_code == 303
    page = c.get("/supplements").text
    assert "합성알약" in page and "모름" in page and "오늘 먹음" in page and 'action="/habits/1/log"' in page
    r = c.post("/habits/1/log", data={"back": "/supplements"})
    assert r.headers["location"] == "/supplements#habit-1"
    assert "오늘 먹었어요" in c.get("/supplements").text
    assert c.post("/supplements/1/refill", data={"amount": "10"}).status_code == 400   # 모름이면 더하기 불가
    assert c.post("/supplements/1/count", data={"remaining": "9"}).status_code == 303
    page = c.get("/supplements").text
    assert "곧 떨어짐" in page and "약 3일분" in page
    aside = page.split("<aside>")[1].split("</aside>")[0]
    assert 'href="/supplements" class="on"' in aside and '<span class="n red"' in aside
    assert c.post("/supplements/1/edit", data={"name": "", "per_dose": "1"}).status_code == 400
    assert c.post("/supplements/1/nope").status_code == 404
    assert c.post("/supplements/9/delete").status_code == 404
    assert c.post("/supplements/1/delete").status_code == 303
    assert "아직 영양제가 없어요" in c.get("/supplements").text


def test_module_off_and_remote_hidden(tmp_path):
    c = client(tmp_path)
    conn = db.connect(tmp_path / "w.db")
    prefs.set_pref(conn, "supplements", "remote", False)
    assert c.get("/supplements", headers={"host": "phone.tail1234.ts.net"}).status_code == 404
    assert c.get("/supplements").status_code == 200
    prefs.set_pref(conn, "supplements", "enabled", False)
    conn.close()
    assert c.get("/supplements").status_code == 404
    assert 'href="/supplements"' not in c.get("/habits").text


def test_timing_note(conn, tmp_path):
    sid = supplements.add(conn, "A", timing="  점심 식후  ")
    assert supplements.get(conn, sid)["timing"] == "점심 식후"
    assert supplements.update(conn, sid, "A", None, 1, "알", None, "")
    assert supplements.get(conn, sid)["timing"] is None
    c = client(tmp_path)
    c.post("/supplements", data={"name": "합성B", "unknown": "1", "timing": "자기 전, 물 한 컵"})
    assert "자기 전, 물 한 컵" in c.get("/supplements").text


def test_habits_page_lists_linked_supplements(tmp_path):
    c = client(tmp_path)
    c.post("/habits", data={"title": "합성습관", "kind": "check"})
    c.post("/supplements", data={"name": "합성알약", "per_dose": "2", "remaining": "20", "habit_id": "1", "timing": "합성 식후"})
    page = c.get("/habits").text
    box = page.split('class="hsupp xw"')[1].split("</ul>")[0]
    assert "합성알약" in box and "20알 · 약 10일분" in box and "합성 식후" in box and 'href="/supplements#habit-1"' in box
    conn = db.connect(tmp_path / "w.db")
    prefs.set_pref(conn, "supplements", "enabled", False)
    conn.close()
    assert 'class="hsupp' not in c.get("/habits").text
