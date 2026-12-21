"""습관 트래커 (PRD v2 F20~F23, T24~T26)."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from aios import db, tasks, weekly
from aios_health import habits
from aios.web.app import create_app

T = dt.date(2026, 12, 9)  # 수요일


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "h.db")
    yield c
    c.close()


def made(conn, hid, day):
    conn.execute("UPDATE habits SET created_at = ? WHERE id = ?", (f"{day}T09:00:00+09:00", hid))
    conn.commit()


def test_add_validate_and_days(conn):
    hid = habits.add(conn, " 운동 ", "count", "분", "30", habits.parse_days(["0", "2", "4"]))
    h = habits.get(conn, hid)
    assert (h["title"], h["kind"], h["unit"], h["target"], h["days"]) == ("운동", "count", "분", 30.0, "1010100")
    assert habits.days_label(h["days"]) == "월·수·금" and habits.days_label("1111111") == "매일"
    assert habits.parse_days([]) == "1111111" and habits.days_label("1111100") == "평일"
    for bad in [("", "check", None, None), ("물", "count", "L", None), ("물", "count", "L", "-1"), ("x", "nope", None, None)]:
        with pytest.raises(ValueError):
            habits.add(conn, *bad)
    assert habits.get(conn, habits.add(conn, "영양제"))["target"] is None


def test_log_check_toggle_count_and_window(conn):
    c1 = habits.add(conn, "영양제")
    c2 = habits.add(conn, "물", "count", "L", 2)
    assert habits.log(conn, c1, today=T)["done"] == 1
    assert habits.log(conn, c1, today=T)["done"] == 0  # 다시 누르면 해제
    assert habits.log(conn, c1, value="1", today=T)["done"] == 1
    assert habits.log(conn, c2, value="1.5", today=T)["done"] == 0
    assert habits.log(conn, c2, value="2", today=T)["done"] == 1
    assert habits.log(conn, c2, day="2026-12-02", value="3", today=T)["date"] == "2026-12-02"  # 7일 전까지
    with pytest.raises(ValueError):
        habits.log(conn, c2, day="2026-12-01", value="3", today=T)  # 8일 전
    with pytest.raises(ValueError):
        habits.log(conn, c2, day="2026-12-10", value="3", today=T)  # 내일
    with pytest.raises(ValueError):
        habits.log(conn, c2, value="많이", today=T)
    with pytest.raises(LookupError):
        habits.log(conn, 99, today=T)
    # 목표를 바꾸면 지난 기록 달성도 다시 계산
    habits.update(conn, c2, "물", "count", "L", 1, "1111111")
    assert conn.execute("SELECT done FROM habit_logs WHERE habit_id = ? AND date = '2026-12-09'", (c2,)).fetchone()[0] == 1


def test_streak_and_rates_skip_off_days(conn):
    hid = habits.add(conn, "운동", days="1111100")  # 평일만
    made(conn, hid, "2026-12-01")  # 화요일에 만듦
    for d in ("2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"):  # 목 금 (토일 쉼) 월 화
        habits.log(conn, hid, day=d, value="1", today=dt.date.fromisoformat(d))
    s = habits.stats(conn, habits.get(conn, hid), T)
    assert s["streak"] == 4  # 오늘(수)은 아직 → 어제부터, 주말은 건너뜀
    assert s["r7"] == {"hit": 4, "due": 4, "pct": 100}  # 12/3~12/9 평일 5일 중 오늘 미완은 빼고 4일
    assert s["r30"] == {"hit": 4, "due": 6, "pct": 67}  # 만든 날(12/1) 이후 평일 6일(오늘 빼고), 12/1·2 놓침
    habits.log(conn, hid, value="1", today=T)
    s = habits.stats(conn, habits.get(conn, hid), T)
    assert s["streak"] == 5 and s["r7"]["due"] == 5
    states = {g["date"]: g["state"] for g in s["grid"]}
    assert states["2026-12-06"] == "off" and states["2026-12-02"] == "miss" and states["2026-11-30"] == "before"


def test_today_list_left_and_archive(conn):
    a = habits.add(conn, "A")
    b = habits.add(conn, "B", days="0000011")  # 주말만 → 수요일엔 없음
    habits.add(conn, "C")
    habits.log(conn, a, today=T)
    lst = habits.today_list(conn, T)
    assert [h["title"] for h in lst] == ["C", "A"]  # 남은 것 먼저
    assert habits.left_today(conn, T) == 1
    habits.set_archived(conn, a, True)
    assert [h["title"] for h in habits.today_list(conn, T)] == ["C"]
    assert [h["title"] for h in habits.all_habits(conn, archived=True)] == ["A"]
    assert conn.execute("SELECT count(*) FROM habit_logs WHERE habit_id = ?", (a,)).fetchone()[0] == 1  # 기록은 남음
    habits.move(conn, b, -1)
    assert [h["title"] for h in habits.all_habits(conn)] == ["B", "C"]


def test_habits_not_in_kanban_counts(conn):
    tasks.add(conn, "일회성 일")
    before = tasks.overview(conn, "7d")
    for i in range(5):
        habits.log(conn, habits.add(conn, f"습관 {i}"), today=dt.date.today())
    after = tasks.overview(conn, "7d")
    assert before["completion"] == after["completion"] and before["board"] == after["board"]


def test_from_task_creates_habit_and_completes_card(conn):
    tid = tasks.add(conn, "매일 스트레칭")
    hid = habits.from_task(conn, tid)
    h = habits.get(conn, hid)
    assert (h["title"], h["kind"], h["from_task_id"]) == ("매일 스트레칭", "check", tid)
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (tid,)).fetchone()[0] == "done"


def test_weekly_reports_habit_days(tmp_path, conn):
    hid = habits.add(conn, "물", "count", "L", 2)
    for d in ("2026-12-07", "2026-12-08", "2026-12-09"):
        habits.log(conn, hid, day=d, value="0.5", today=T)
    r = weekly.report(conn, tmp_path, T)
    assert r["habit_days"] == 3 and "습관 기록을 남긴 날 | 주 5일 이상 | 3/7일" in weekly.to_markdown(r)


def client(tmp_path):
    return TestClient(create_app(tmp_path / "w.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none"),
                      follow_redirects=False)


def test_habit_pages_and_overview_card(tmp_path):
    c = client(tmp_path)
    assert "아직 습관이 없어요" in c.get("/habits").text
    assert c.post("/habits", data={"title": "영양제", "kind": "check"}).status_code == 303
    assert c.post("/habits", data={"title": "물", "kind": "count", "target": "2", "unit": "L", "days": ["0", "1"]}).status_code == 303
    assert c.post("/habits", data={"title": "", "kind": "check"}).status_code == 400
    home = c.get("/").text
    card = home.split('id="habits"')[1].split("</section>")[0]
    assert "영양제" in card and "오늘 습관" in home and 'action="/habits/1/log"' in card
    r = c.post("/habits/1/log", data={"back": "/"})
    assert r.status_code == 303 and r.headers["location"] == "/#habits"
    assert 'aria-pressed="true"' in c.get("/").text.split('id="habits"')[1].split("</section>")[0]
    r = c.post("/habits/2/log", data={"value": "1", "back": "https://evil.example"})
    assert r.headers["location"] == "/habits#habit-2"
    page = c.get("/habits").text
    assert 'id="habit-1"' in page and "연속" in page and "지난 7일 고치기" in page
    assert c.post("/habits/1/archive").status_code == 303 and "보관한 습관" in c.get("/habits").text
    assert c.post("/habits/9/archive").status_code == 404 and c.post("/habits/1/nope").status_code == 404
    assert c.post("/habits/2/log", data={"date": "2000-01-01", "value": "1"}).status_code == 400
    assert c.post("/habits/1/edit", data={"title": "영양제 2", "kind": "check"}).status_code == 303


def test_menu_badge_and_mobile_tab(tmp_path):
    c = client(tmp_path)
    c.post("/habits", data={"title": "A", "kind": "check"})
    aside = c.get("/tasks").text.split("<aside>")[1].split("</aside>")[0]
    assert 'href="/habits" class="m ' in aside and '<span class="n">1</span>' in aside.split('href="/habits"')[1][:200]


def test_task_to_habit_route(tmp_path):
    c = client(tmp_path)
    c.post("/tasks", data={"title": "물 마시기", "due": ""})
    assert "습관으로" in c.get("/tasks").text
    r = c.post("/tasks/1/to-habit")
    assert r.status_code == 303 and r.headers["location"] == "/habits?edit=1#habit-1"
    assert c.post("/tasks/9/to-habit").status_code == 404


def test_disabled_habits_module(tmp_path):
    from aios import prefs
    c = client(tmp_path)
    conn = db.connect(tmp_path / "w.db")
    prefs.set_pref(conn, "habits", "enabled", False)
    conn.close()
    assert c.get("/habits").status_code == 404
    t = c.get("/").text
    assert 'id="habits"' not in t and 'href="/habits"' not in t


def test_home_splits_habits_and_events(tmp_path):
    """v0.36.0: 습관과 일정은 '지금' 큐에서 빠져 각자 제목·링크가 있는 두 칸(페어)에 따로 나온다."""
    c = client(tmp_path)
    assert c.post("/habits", data={"title": "스트레칭", "kind": "check"}).status_code == 303
    t = c.get("/").text
    now = t.split('id="now"', 1)[1].split("</section>", 1)[0]
    assert "스트레칭" not in now and 'id="habits"' not in now and 'id="events"' not in now
    pair = t.split('class="pair"', 1)[1]
    hb = pair.split('id="habits"', 1)[1].split("</section>", 1)[0]
    assert "오늘 습관" in hb and 'href="/habits"' in hb and "스트레칭" in hb and "0 / 1" in hb
    ev = pair.split('id="events"', 1)[1].split("</section>", 1)[0]
    assert "오늘 일정" in ev and 'href="/calendar"' in ev and "오늘 일정이 없어요" in ev
    assert pair.index('id="habits"') < pair.index('id="events"')


def test_every_n_days_schedule_stats_and_form(conn, tmp_path):
    hid = habits.add(conn, "베개 수건", "check", every=2, start_on=T.isoformat(), today=T)
    h = habits.get(conn, hid)
    assert habits.days_label(h["days"], h["every"]) == "2일마다" and h["days"] == "1111111"
    assert [habits.due_on(h, T + dt.timedelta(days=k)) for k in range(5)] == [True, False, True, False, True]
    assert not habits.due_on(h, T - dt.timedelta(days=2))  # 시작일 전은 안 함
    assert habits.next_due(h, T + dt.timedelta(days=1)) == (T + dt.timedelta(days=2)).isoformat()
    # 연속: 하는 날(격일)만 센다
    conn.execute("UPDATE habits SET created_at = ? WHERE id = ?", ((T - dt.timedelta(days=10)).isoformat(), hid))
    for k in (0, 2, 4):
        habits.log(conn, hid, (T + dt.timedelta(days=k)).isoformat(), today=T + dt.timedelta(days=4))
    st = habits.stats(conn, habits.get(conn, hid), T + dt.timedelta(days=5))
    assert st["streak"] == 3 and st["r7"]["due"] == 3 and st["r7"]["hit"] == 3
    assert sum(g["state"] == "off" for g in st["grid"][-6:]) == 3
    # 시작일 비우면 오늘, 1이나 빈칸은 요일대로, 범위 밖은 오류
    assert habits.get(conn, habits.add(conn, "x", every=3, today=T))["start_on"] == T.isoformat()
    assert habits.parse_every("") is None and habits.parse_every("1") is None and habits.parse_every("2") == 2
    with pytest.raises(ValueError):
        habits.parse_every("61")
    # 요일로 되돌리기
    habits.update(conn, hid, "베개 수건", "check", None, None, "1010100")
    h = habits.get(conn, hid)
    assert h["every"] is None and h["start_on"] is None and habits.days_label(h["days"]) == "월·수·금"


def test_every_n_days_web(tmp_path):
    c = client(tmp_path)
    assert c.post("/habits", data={"title": "베개 수건", "kind": "check", "every": "2"}).status_code == 303
    page = c.get("/habits").text
    assert "2일마다" in page and 'name="every"' in page and 'name="start_on"' in page
    assert c.post("/habits/1/edit", data={"title": "베개 수건", "kind": "check", "every": "3",
                                          "start_on": "2026-12-01"}).status_code == 303
    assert "3일마다" in c.get("/habits").text
    assert c.post("/habits", data={"title": "y", "kind": "check", "every": "abc"}).status_code == 400
