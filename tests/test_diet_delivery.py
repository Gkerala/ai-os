"""배달음식 칼로리 찾기 (사용자 요청 2026-12-13): 이름만 가짜 검색기로 보내고, 확인 뒤 개인 영양표 + 식사로 저장.
모든 값은 합성 데이터다(CLAUDE.md 2절)."""
import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from aios import db
from aios_health import diet
from aios.web.app import create_app

PC = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
ANS = json.dumps({"found": True, "name": "테스트치킨 반반", "serving_g": 500,
                  "per100g": {"kcal": 250, "carb": 15, "protein": 18, "fat": 12, "sugar": 3}, "basis": "합성 값"})


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "d.db")
    yield c
    c.close()


class Spy:
    def __init__(self, ans=ANS):
        self.ans, self.calls = ans, []

    def __call__(self, name):
        self.calls.append(name)
        return self.ans


def test_parse_lookup_ok_and_rejects():
    f = diet.parse_lookup("설명\n" + ANS, "반반")
    assert f["name"] == "테스트치킨 반반" and f["serving_g"] == 500 and f["kcal"] == 250 and f["sugar"] == 3
    with pytest.raises(diet.LookupFailed):
        diet.parse_lookup('{"found": false}', "x")
    with pytest.raises(diet.LookupFailed):
        diet.parse_lookup("모르겠어요", "x")
    with pytest.raises(diet.LookupFailed):  # 100 g당 kcal 범위 밖
        diet.parse_lookup('{"found":true,"serving_g":100,"per100g":{"kcal":5000}}', "x")


def test_lookup_sends_only_name_and_skips_known(conn):
    spy = Spy()
    res = diet.lookup_delivery(conn, "반반", runner=spy)
    assert spy.calls == ["반반"] and res["food"] is None and res["found"]["kcal"] == 250
    known = diet.lookup_delivery(conn, "쌀밥", runner=spy)  # 내장 영양표에 있으면 Claude를 안 부름
    assert known["food"]["name_ko"] == "쌀밥" and spy.calls == ["반반"]
    with pytest.raises(diet.LookupFailed):
        diet.lookup_delivery(conn, "  ", runner=spy)


def test_add_ai_food_is_personal_approx_and_reusable(conn):
    fid = diet.add_ai_food(conn, "테스트치킨 반반", 250, 15, 18, 12, 3, 500, alias="반반")
    f = diet.get_food(conn, fid)
    assert f["source"] == "custom" and f["source_id"] == f"user:ai:{fid}" and f["approx"] == 1 and f["aliases"] == "반반"
    assert diet.add_ai_food(conn, "테스트치킨 반반", 1, 1, 1, 1, 1, 1) == fid  # 같은 이름은 다시 안 넣음
    spy = Spy()
    assert diet.lookup_delivery(conn, "반반", runner=spy)["food"]["id"] == fid and spy.calls == []  # 별칭으로 바로 찾음
    # 사진 분석 프롬프트에는 개인 음식 이름을 보내지 않는다
    sent = []
    diet.analyze_photo(conn, b"x", "image/png", runner=lambda img, mt, text: sent.append(text) or '{"items":[]}')
    assert "테스트치킨 반반" not in sent[0]


def client(tmp_path, runner):
    return TestClient(create_app(tmp_path / "w.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none",
                                 delivery_runner=runner), follow_redirects=False)


def test_web_delivery_flow(tmp_path):
    spy = Spy()
    c = client(tmp_path, spy)
    today = dt.date.today().isoformat()
    assert 'action="/diet/delivery"' in c.get("/diet", headers=PC).text
    r = c.post("/diet/delivery", data={"date": today, "meal": "dinner", "name": "반반", "amount": "0.5"})
    assert r.status_code == 200 and "테스트치킨 반반" in r.text and 'value="0.5"' in r.text and spy.calls == ["반반"]
    r = c.post("/diet/delivery/save", data={"date": today, "meal": "dinner", "name": "테스트치킨 반반", "asked": "반반",
                                            "kcal": "250", "carb": "15", "protein": "18", "fat": "12", "sugar": "3",
                                            "serving_g": "500", "amount": "0.5", "mode": "eaten"})
    assert r.status_code == 303 and r.headers["location"].endswith("#meal-dinner")
    cn = db.connect(tmp_path / "w.db")
    try:
        m = cn.execute("SELECT name, grams, kcal, eaten FROM meals").fetchall()
        assert [tuple(x) for x in m] == [("테스트치킨 반반", 250.0, 625.0, 1)]
    finally:
        cn.close()
    # 두 번째부터는 검색 없이 바로 식사로
    r = c.post("/diet/delivery", data={"date": today, "meal": "lunch", "name": "반반", "amount": "1"})
    assert r.status_code == 303 and r.headers["location"].endswith("#meal-lunch") and spy.calls == ["반반"]


def test_web_delivery_not_found_redirects_with_error(tmp_path):
    c = client(tmp_path, Spy('{"found": false}'))
    r = c.post("/diet/delivery", data={"meal": "lunch", "name": "없는메뉴", "amount": "1"})
    assert r.status_code == 303 and "error=" in r.headers["location"]


def test_update_personal_food_recalculates_meals(conn):
    fid = diet.add_ai_food(conn, "테스트버거 세트", 250, 20, 10, 12, 4, 400)
    mid = diet.add_meal(conn, dt.date.today().isoformat(), "snack", fid, 200, "g")
    assert diet.day_meals(conn, dt.date.today().isoformat())["snack"][0]["personal"] is True
    assert diet.update_personal_food(conn, fid, "테스트버거", 300, 30, 12, 14, 5, 350) == 1
    m = conn.execute("SELECT name, grams, kcal, carb FROM meals WHERE id = ?", (mid,)).fetchone()
    assert tuple(m) == ("테스트버거", 200.0, 600.0, 60.0)
    rice = diet.find_food(conn, "쌀밥")
    with pytest.raises(ValueError):  # 내장 영양표는 못 고침
        diet.update_personal_food(conn, rice["id"], "쌀밥", 1, 1, 1, 1)
    with pytest.raises(ValueError):  # 다른 음식 이름과 겹침
        diet.update_personal_food(conn, fid, "쌀밥", 1, 1, 1, 1)
    assert [f["id"] for f in diet.personal_foods(conn)] == [fid]


def test_web_meal_edit_button_and_food_edit(tmp_path):
    c = client(tmp_path, Spy())
    today = dt.date.today().isoformat()
    c.post("/diet/delivery/save", data={"date": today, "meal": "snack", "name": "테스트치킨 반반", "asked": "반반", "kcal": "250",
                                        "serving_g": "500", "amount": "1", "mode": "eaten"})
    c.post("/diet/meals", data={"date": today, "meal": "lunch", "food_name": "쌀밥", "amount": "1", "unit": "serving"})
    page = c.get("/diet", headers=PC).text
    assert page.count('class="eb"') == 2 and ">수정</summary>" in page
    assert page.count('href="/diet/foods/') == 2  # 개인 음식 식사 줄 1 + '내 음식 고치기' 1 (쌀밥은 없음)
    fid = page.split('href="/diet/foods/')[1].split("?")[0]
    assert "고친 값 저장" in c.get(f"/diet/foods/{fid}").text
    r = c.post(f"/diet/foods/{fid}", data={"date": today, "name": "테스트치킨", "kcal": "200", "serving_g": "500"})
    assert r.status_code == 303
    assert "테스트치킨</span>" in c.get("/diet", headers=PC).text or "테스트치킨" in c.get("/diet", headers=PC).text
    r = c.post(f"/diet/foods/{fid}", data={"date": today, "name": "", "kcal": "200"})
    assert r.status_code == 303 and "error=" in r.headers["location"]


# ---------- 마시는 음식은 알아서 ml (2026-12-14) ----------
def test_is_liquid_words():
    assert diet.is_liquid("우유") and diet.is_liquid("테스트 바나나우유") and diet.is_liquid("", "black coffee")
    assert diet.is_liquid("테스트카페 아이스 라떼") and diet.is_liquid("식혜")
    assert not diet.is_liquid("테스트 커피믹스") and not diet.is_liquid("우유식빵") and not diet.is_liquid("미역국")
    assert not diet.is_liquid("쌀밥")


def test_builtin_liquid_meals_are_ml(conn):
    T = dt.date(2026, 12, 10)
    milk, rice = diet.find_food(conn, "우유"), diet.find_food(conn, "쌀밥")
    assert milk["liquid"] == 1 and rice["liquid"] == 0 and diet.find_food(conn, "아메리카노")["liquid"] == 1
    a = diet.add_meal(conn, T.isoformat(), "breakfast", milk["id"], 1, "serving", today=T)
    b = diet.add_meal(conn, T.isoformat(), "breakfast", milk["id"], 250, "g", today=T)
    c = diet.add_meal(conn, T.isoformat(), "lunch", rice["id"], 200, "g", today=T)
    units = dict(conn.execute("SELECT id, unit FROM meals").fetchall())
    assert units == {a: "ml", b: "ml", c: "g"}


def test_custom_food_liquid_and_edit_toggle(conn):
    T = dt.date(2026, 12, 10)
    f1 = diet.add_custom_food(conn, "테스트 딸기우유", 70, 10, 3, 2, 9, 200)          # 이름으로
    f2 = diet.add_custom_food(conn, "테스트 수제 음료X", 50, 12, 0, 0, 10, 300, liquid=True)  # 체크로
    f3 = diet.add_custom_food(conn, "테스트 단백질바", 400, 30, 35, 12, 5, 50)
    assert [diet.get_food(conn, f)["liquid"] for f in (f1, f2, f3)] == [1, 1, 0]
    mid = diet.add_meal(conn, T.isoformat(), "snack", f3, 1, "serving", today=T)
    diet.update_personal_food(conn, f3, "테스트 단백질바", 400, 30, 35, 12, 5, 50, liquid=True)
    assert conn.execute("SELECT unit FROM meals WHERE id = ?", (mid,)).fetchone()[0] == "ml"
    diet.update_personal_food(conn, f3, "테스트 단백질바", 400, 30, 35, 12, 5, 50, liquid=False)
    assert conn.execute("SELECT unit FROM meals WHERE id = ?", (mid,)).fetchone()[0] == "g"


def test_lookup_liquid_flag_and_web_flow(tmp_path):
    ans = json.dumps({"found": True, "name": "테스트카페 아이스티", "liquid": True, "serving_g": 355,
                      "per100g": {"kcal": 30, "carb": 7, "protein": 0, "fat": 0, "sugar": 7}, "basis": "합성 값"})
    assert diet.parse_lookup(ans, "아이스티")["liquid"] is True
    assert diet.parse_lookup(ANS, "반반")["liquid"] is False  # liquid 없고 이름도 음료 아님
    c = client(tmp_path, Spy(ans))
    today = dt.date.today().isoformat()
    page = c.get("/diet", headers=PC).text
    assert "음식 찾기" in page and "배달음식" not in page and 'data-liquid="1"' in page
    r = c.post("/diet/delivery", data={"date": today, "meal": "snack", "name": "아이스티", "amount": "1"})
    assert r.status_code == 200 and 'id="d-liq" checked' in r.text and "음식 찾기" in r.text
    r = c.post("/diet/delivery/save", data={"date": today, "meal": "snack", "name": "테스트카페 아이스티", "asked": "아이스티",
                                            "kcal": "30", "carb": "7", "protein": "0", "fat": "0", "sugar": "7",
                                            "serving_g": "355", "amount": "1", "mode": "eaten", "liquid": "1"})
    assert r.status_code == 303
    assert "355 ml" in c.get(f"/diet?date={today}", headers=PC).text


def test_migration_marks_old_milk_meals_ml(tmp_path):
    """마이그레이션 17까지인 DB의 우유 식사(g)가 18 뒤 ml로 보인다."""
    import sqlite3
    p = tmp_path / "old.db"
    raw = sqlite3.connect(p)
    for v, sql in enumerate(db.MIGRATIONS[:17], start=1):
        raw.executescript(f"BEGIN; {sql} PRAGMA user_version = {v}; COMMIT;")
    raw.execute("INSERT INTO foods(name_ko, kcal, serving_g, source, source_id, created_at) VALUES ('우유', 61, 200, 'custom', 'std:milk', 'x')")
    raw.execute("INSERT INTO foods(name_ko, kcal, serving_g, source, source_id, created_at) VALUES ('쌀밥', 130, 210, 'custom', 'std:rice', 'x')")
    raw.execute("INSERT INTO meals(date, meal, food_id, name, grams, kcal, created_at) VALUES ('2026-12-10', 'lunch', 1, '우유', 300, 183, 'x')")
    raw.execute("INSERT INTO meals(date, meal, food_id, name, grams, kcal, created_at) VALUES ('2026-12-10', 'lunch', 2, '쌀밥', 210, 273, 'x')")
    raw.commit(); raw.close()
    c = db.connect(p)
    try:
        assert [r[0] for r in c.execute("SELECT unit FROM meals ORDER BY id")] == ["ml", "g"]
    finally:
        c.close()
