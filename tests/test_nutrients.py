"""영양소 합계: 식단 + 영양제 성분 → 하루·7일 평균, 1인 기준 대비 (합성 데이터)."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from aios import db
from aios_health import diet, habits, nutrients, supplements
from aios.web.app import create_app

T = dt.date.today()
D = T.isoformat()


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "n.db")
    yield c
    c.close()


def _meal(conn, day=D, kcal=500.0, protein=20.0, eaten=1):
    with conn:
        conn.execute("INSERT INTO meals(date, meal, name, grams, kcal, carb, protein, fat, sugar, eaten, created_at) "
                     "VALUES (?, 'lunch', '합성음식', 100, ?, 60, ?, 10, 5, ?, 'x')", (day, kcal, protein, eaten))


def _row(n, key):
    return next((r for g in n["groups"] for r in g["rows"] if r["key"] == key), None)


def test_reference_values():
    assert nutrients.reference("vit_c", "m") == 100
    assert nutrients.reference("iron", "f") == 14
    assert nutrients.reference("iron") == 12          # 남녀 평균
    assert nutrients.reference("carb", "m") == round(2500 * 0.6 / 4)
    assert nutrients.reference("fat", "f") == round(1900 * 0.25 / 9)
    assert nutrients.reference("omega3") is None


def test_parse_form():
    assert nutrients.parse_form({"n_vit_d": "25", "n_zinc": "", "n_iron": "0", "x": "1"}) == {"vit_d": 25.0}
    with pytest.raises(ValueError):
        nutrients.parse_form({"n_vit_c": "abc"})
    with pytest.raises(ValueError):
        nutrients.parse_form({"n_vit_c": "-1"})


def test_day_intake_combines_diet_and_taken_supplements(conn):
    _meal(conn)
    _meal(conn, eaten=0)                              # 계획은 안 셈
    hid = habits.add(conn, "합성습관")
    a = supplements.add(conn, "A", habit_id=hid)
    b = supplements.add(conn, "B", habit_id=hid)       # 성분 없음
    supplements.add(conn, "C")                         # 연결 없음 → 안 셈
    nutrients.set_supplement(conn, a, {"protein": 10, "vit_c": 2500, "vit_d": 5})
    n = nutrients.intake(conn, D, 1, "m")
    v = _row(n, "vit_c")                               # 아직 안 먹음 → 안 먹은 양으로만
    assert v["total"] == 0 and v["miss_supp"] == 2500 and v["pct_full"] == 2500
    assert _row(n, "protein")["total"] == 20 and _row(n, "protein")["miss"] == 10
    assert [x["name"] for x in n["missed"]] == ["A"]
    habits.log(conn, hid, today=T)
    n = nutrients.intake(conn, D, 1, "m")
    p = _row(n, "protein")
    assert (p["diet"], p["supp"], p["total"], p["ref"], p["pct"]) == (20, 10, 30, 65, 46)
    c = _row(n, "vit_c")
    assert c["diet"] is None and c["total"] == 2500 and c["over_ul"]
    assert _row(n, "vit_d")["pct"] == 50 and not _row(n, "vit_d")["over_ul"]
    assert [t["name"] for t in n["taken"]] == ["A", "B"] and n["missing"] == ["B"]
    assert _row(n, "kcal")["total"] == 500
    assert c["miss"] is None and n["missed"] == []


def test_seven_day_average(conn):
    hid = habits.add(conn, "합성습관")
    a = supplements.add(conn, "A", habit_id=hid)
    nutrients.set_supplement(conn, a, {"zinc": 7})
    for i in range(2):
        day = (T - dt.timedelta(days=i)).isoformat()
        _meal(conn, day=day, kcal=700)
        habits.log(conn, hid, day=day, value="1", today=T)
    n = nutrients.intake(conn, D, 7)
    assert _row(n, "kcal")["total"] == pytest.approx(200)
    assert _row(n, "zinc")["total"] == pytest.approx(2)


def test_set_supplement_replaces_and_cascades(conn):
    a = supplements.add(conn, "A")
    nutrients.set_supplement(conn, a, {"vit_c": 100, "iron": 5})
    nutrients.set_supplement(conn, a, {"iron": 6})
    assert nutrients.of_supplement(conn, a) == {"iron": 6}
    with pytest.raises(ValueError):
        nutrients.set_supplement(conn, a, {"kcal": 5})
    supplements.delete(conn, a)
    assert conn.execute("SELECT count(*) FROM supplement_nutrients").fetchone()[0] == 0


def test_fmt():
    assert nutrients.fmt(None) == "–"
    assert nutrients.fmt(1234.4) == "1,234"
    assert nutrients.fmt(12.0) == "12"
    assert nutrients.fmt(2.4) == "2.4"
    assert nutrients.fmt(0) == "0"


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path / "w.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none"),
                      base_url="http://127.0.0.1")


def test_web_supplement_nutrients_and_diet_table(client, tmp_path):
    hid_resp = client.post("/habits", data={"title": "합성습관"}, follow_redirects=False)
    assert hid_resp.status_code in (303, 302, 200)
    c = db.connect(tmp_path / "w.db")
    hid = c.execute("SELECT id FROM habits WHERE title = '합성습관'").fetchone()[0]
    c.close()
    r = client.post("/supplements", data={"name": "합성비타민", "habit_id": str(hid), "n_vit_c": "500", "n_zinc": "8"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert client.post("/supplements", data={"name": "틀림", "n_vit_c": "abc"}, follow_redirects=False).status_code == 400
    page = client.get("/supplements").text
    assert "비타민 C 500mg" in page and "틀림" not in page
    c = db.connect(tmp_path / "w.db")
    sid = c.execute("SELECT id FROM supplements WHERE name = '합성비타민'").fetchone()[0]
    c.close()
    r = client.post(f"/supplements/{sid}/edit", data={"name": "합성비타민", "per_dose": "1", "unit": "알",
                                                      "habit_id": str(hid), "n_vit_c": "250"}, follow_redirects=False)
    assert r.status_code == 303
    c = db.connect(tmp_path / "w.db")
    assert nutrients.of_supplement(c, sid) == {"vit_c": 250}
    habits.log(c, hid)
    c.close()
    html = client.get("/diet").text
    assert 'id="nutrients"' in html and "영양소 섭취" in html and "비타민 C" in html and "250" in html


def test_habit_food_milk_counts_on_checked_days(conn):
    diet.ensure_foods(conn)
    hid = habits.add(conn, "합성 우유")
    amounts = nutrients.set_habit_food(conn, hid, "우유", 300)
    assert amounts["kcal"] == pytest.approx(61 * 3) and amounts["calcium"] == pytest.approx(113 * 3)
    pre = _row(nutrients.intake(conn, D, 1), "calcium")            # 체크 전: 안 먹은 양만
    assert pre["total"] == 0 and pre["miss_habit"] == pytest.approx(339)
    habits.log(conn, hid, today=T)
    n = nutrients.intake(conn, D, 1, "m")
    assert _row(n, "kcal")["habit"] == pytest.approx(183) and _row(n, "kcal")["total"] == pytest.approx(183)
    assert _row(n, "calcium")["total"] == pytest.approx(339) and _row(n, "calcium")["pct"] == 42
    assert n["habit_eaten"] == [{"id": hid, "name": "합성 우유", "food": "우유", "grams": 300.0}]
    nutrients.set_habit_food(conn, hid, "우유", 200, {"calcium": 999})  # 직접 넣은 값이 우선
    assert nutrients.habit_foods(conn)[hid]["amounts"]["calcium"] == 999
    nutrients.clear_habit_food(conn, hid)
    assert _row(nutrients.intake(conn, D, 1), "calcium") is None


def test_habit_food_count_habit_scales_by_value_and_validation(conn):
    diet.ensure_foods(conn)
    hid = habits.add(conn, "합성 우유량", "count", "ml", 300)
    nutrients.set_habit_food(conn, hid, "우유", 300)
    habits.log(conn, hid, value="150", today=T)
    assert _row(nutrients.intake(conn, D, 1), "kcal")["habit"] == pytest.approx(61 * 1.5)
    with pytest.raises(ValueError):
        nutrients.set_habit_food(conn, hid, "없는합성음식", 100)          # 영양표에 없고 칸도 비었음
    assert nutrients.set_habit_food(conn, hid, "없는합성음식", 100, {"kcal": 50}) == {"kcal": 50}
    with pytest.raises(ValueError):
        nutrients.set_habit_food(conn, hid, "우유", 0)
    with pytest.raises(LookupError):
        nutrients.set_habit_food(conn, 999, "우유", 100)


def test_web_habit_food(client, tmp_path):
    client.post("/habits", data={"title": "합성우유습관"}, follow_redirects=False)
    c = db.connect(tmp_path / "w.db")
    hid = c.execute("SELECT id FROM habits WHERE title = '합성우유습관'").fetchone()[0]
    c.close()
    assert client.post(f"/habits/{hid}/food", data={"food_name": "우유", "grams": "300"}, follow_redirects=False).status_code == 303
    assert client.post(f"/habits/{hid}/food", data={"food_name": "", "grams": "300"}, follow_redirects=False).status_code == 400
    page = client.get("/habits").text
    assert "먹는 것: 우유 300" in page and "칼슘 339mg" in page
    client.post(f"/habits/{hid}/log", data={"back": "/habits"}, follow_redirects=False)
    html = client.get("/diet").text
    assert "칼슘" in html and "우유 300" in html
    assert client.post(f"/habits/{hid}/food", data={"clear": "1"}, follow_redirects=False).status_code == 303
    assert "먹는 것:" not in client.get("/habits").text


def test_full_view_lists_every_nutrient_and_brazil_nut(conn):
    diet.ensure_foods(conn)
    hid = habits.add(conn, "합성 견과")
    amounts = nutrients.set_habit_food(conn, hid, "브라질너트", 10)
    assert amounts["selenium"] == pytest.approx(191.7) and amounts["kcal"] == pytest.approx(65.9)
    sid = supplements.add(conn, "합성오메가", None, 1, "알", None, hid, None)
    nutrients.set_supplement(conn, sid, {"omega3": 300, "vit_e": 5.5})
    habits.log(conn, hid, today=T)
    n = nutrients.intake(conn, D, 1, "m")
    full = {r["key"]: r for g in n["all_groups"] for r in g["rows"]}
    assert set(full) == set(nutrients.INFO)                      # 목록 전부, 0인 것도
    assert full["vit_c"]["total"] == 0 and full["selenium"]["habit"] == pytest.approx(191.7)
    assert full["omega3"]["supp"] == 300 and full["vit_e"]["total"] == pytest.approx(0.573 + 5.5)
    assert [r["key"] for r in n["basic"]] == [k for k in nutrients.INFO if nutrients.INFO[k]["group"] == "macro"]
    assert n["micro_count"] >= 10


def test_diet_page_has_detail_toggle(client):
    html = client.get("/diet").text
    assert 'id="nmore"' in html and "자세히 보기" in html
    assert html.count('class="nfull" hidden') == 2 and html.count('class="nbrief"') == 2
    assert "셀레늄" in html and "판토텐산" in html                # 자세히 보기 안에 전부


def test_missed_amounts_by_schedule_and_seven_days(conn):
    diet.ensure_foods(conn)
    week = "1111111"
    off = "".join("0" if i == T.weekday() else "1" for i in range(7))   # 오늘만 쉬는 날
    m = habits.add(conn, "합성 우유", days=week)
    nutrients.set_habit_food(conn, m, "우유", 300)
    rest = habits.add(conn, "합성 쉬는날", days=off)
    nutrients.set_habit_food(conn, rest, "브라질너트", 10)
    multi = supplements.add(conn, "합성 종합")                        # 연결 습관 없음 → 매일 먹기로 한 것
    nutrients.set_supplement(conn, multi, {"zinc": 15, "vit_c": 90})
    supplements.set_remaining(conn, multi, 0)
    gone = habits.add(conn, "합성 보관")
    nutrients.set_habit_food(conn, gone, "우유", 100)
    habits.set_archived(conn, gone, True)                              # 보관한 습관은 안 셈
    n = nutrients.intake(conn, D, 1, "m")
    sel = _row(n, "selenium")
    assert sel is None or not sel["miss"]                              # 오늘 쉬는 날
    assert _row(n, "calcium")["miss_habit"] == pytest.approx(339)
    z = _row(n, "zinc")
    assert z["miss_supp"] == 15 and z["pct_full"] == round(100 * (15 + 0.4 * 3) / 10)
    names = {x["name"]: x for x in n["missed"]}
    assert set(names) == {"우유", "합성 종합"} and names["합성 종합"]["empty"] and names["합성 종합"]["no_habit"]
    habits.log(conn, m, today=T)
    assert not _row(nutrients.intake(conn, D, 1, "m"), "calcium")["miss"]
    # 7일 평균: 만든 날(오늘) 전은 세지 않음 → 하루치/7
    with conn:
        conn.execute("UPDATE supplements SET created_at = ? WHERE id = ?", ((T - dt.timedelta(days=2)).isoformat() + "T09:00:00", multi))
    n7 = nutrients.intake(conn, D, 7, "m")
    assert _row(n7, "vit_c")["miss_supp"] == pytest.approx(90 * 3 / 7)


def test_diet_page_shows_missed_in_red(client, tmp_path):
    c = db.connect(tmp_path / "w.db")
    s = supplements.add(c, "합성비타")
    nutrients.set_supplement(c, s, {"vit_c": 90})
    c.close()
    html = client.get("/diet").text
    assert 'class="miss"' in html and "먹으면 90" in html and "안 먹은 것(빨간 숫자): 합성비타" in html


def test_empty_supplement_not_taken_on_check(conn):
    hid = habits.add(conn, "합성 영양제 습관")
    full = supplements.add(conn, "합성 있음", None, 1, "알", 10, hid, None)
    empty = supplements.add(conn, "합성 없음", None, 1, "알", 0, hid, None)
    unknown = supplements.add(conn, "합성 모름", None, 1, "알", None, hid, None)
    for s in (full, empty, unknown):
        nutrients.set_supplement(conn, s, {"vit_c": 10})
    habits.log(conn, hid, today=T)
    taken = {r[0] for r in conn.execute("SELECT supplement_id FROM supplement_takes")}
    assert taken == {full, unknown}
    n = nutrients.intake(conn, D, 1)
    assert _row(n, "vit_c")["supp"] == 20 and _row(n, "vit_c")["miss_supp"] == 10
    assert [x["name"] for x in n["missed"]] == ["합성 없음"]
    habits.log(conn, hid, today=T)                     # 체크 풀기
    assert supplements.get(conn, full)["remaining"] == 10 and supplements.get(conn, empty)["remaining"] == 0


# ---------- 식단 음식의 비타민·무기질 (v0.30.0, 합성 데이터) ----------
def test_diet_meals_add_micros(conn):
    spinach, sweet, milk = diet.find_food(conn, "시금치나물"), diet.find_food(conn, "고구마"), diet.find_food(conn, "우유")
    diet.add_meal(conn, D, "lunch", spinach["id"], 50, "g", today=T)
    diet.add_meal(conn, D, "lunch", sweet["id"], 150, "g", today=T)
    diet.add_meal(conn, D, "breakfast", milk["id"], 200, "ml", today=T)
    diet.add_meal(conn, D, "dinner", sweet["id"], 150, "g", eaten=False, via="plan", today=T)  # 계획은 안 셈
    n = nutrients.intake(conn, D)
    k = _row(n, "vit_k")
    assert k["diet"] == pytest.approx(493.6 * 0.5 + 2.3 * 1.5) and k["pct"] >= 100
    assert _row(n, "potassium")["diet"] == pytest.approx(466 * 0.5 + 475 * 1.5 + 150 * 2)
    assert _row(n, "calcium")["diet"] == pytest.approx(136 * 0.5 + 38 * 1.5 + 113 * 2)
    assert n["micro_count"] >= 5


def test_food_magnesium_not_over_supplement_limit(conn):
    almonds = diet.find_food(conn, "아몬드")
    diet.add_meal(conn, D, "snack", almonds["id"], 200, "g", today=T)  # 마그네슘 540 mg (음식)
    mg = _row(nutrients.intake(conn, D), "magnesium")
    assert mg["total"] > mg["ul"] and not mg["over_ul"]


def test_custom_food_has_no_micros(conn):
    fid = diet.add_custom_food(conn, "합성 볶음요리", 200, 10, 10, 10, 2, 300)
    diet.add_meal(conn, D, "lunch", fid, 1, "serving", today=T)
    n = nutrients.intake(conn, D)
    assert _row(n, "calcium") is None and _row(n, "kcal")["diet"] == 600


def test_food_minerals_seeded_and_summed(conn):
    """영양표 나트륨·칼륨 (v0.41.0): 내장 음식은 CSV로 모두 채워지고, 식사·개인 음식 값이 합계에 들어간다."""
    import csv
    diet.ensure_foods(conn)
    builtin = conn.execute("SELECT count(*), count(sodium), count(potassium) FROM foods WHERE source_id NOT LIKE 'user:%'").fetchone()
    assert builtin[0] == builtin[1] == builtin[2] > 100  # 빠진 내장 음식 없음
    ids = [r["source_id"] for r in csv.DictReader(diet.MINERALS_CSV.open(encoding="utf-8"))]
    assert len(ids) == len(set(ids))
    # FOOD_MICROS와 겹치는 값은 같아야 한다(한쪽만 고치는 실수 방지)
    for sid, m in nutrients.FOOD_MICROS.items():
        f = conn.execute("SELECT sodium, potassium FROM foods WHERE source_id = ?", (sid,)).fetchone()
        if f:
            for i, n in enumerate(("sodium", "potassium")):
                if n in m:
                    assert f[i] == m[n], (sid, n)
    rice = diet.find_food(conn, "쌀밥")
    diet.add_meal(conn, D, "lunch", rice["id"], 200)
    fid = diet.add_custom_food(conn, "합성짠음식", 200, 10, 5, 5, sodium="1000", potassium="300")
    diet.add_meal(conn, D, "dinner", fid, 50)
    no = diet.add_custom_food(conn, "합성모름음식", 100, 10, 5, 5)  # 비우면 모름 → 0으로 셈
    diet.add_meal(conn, D, "snack", no, 100)
    n = nutrients.intake(conn, D, 1, "m")
    assert _row(n, "sodium")["diet"] == pytest.approx(2 + 500)       # 쌀밥 1 mg×2 + 1000×0.5
    assert _row(n, "potassium")["diet"] == pytest.approx(70 + 150)
    # 개인 음식 고치기: minerals=True일 때만 바뀌고, 비우면 모름
    diet.update_personal_food(conn, fid, "합성짠음식", 200, 10, 5, 5, minerals=True, sodium="", potassium="400")
    f = diet.get_food(conn, fid)
    assert f["sodium"] is None and f["potassium"] == 400
    diet.update_personal_food(conn, fid, "합성짠음식", 200, 10, 5, 5)
    assert diet.get_food(conn, fid)["potassium"] == 400
    with pytest.raises(ValueError):
        diet.add_custom_food(conn, "합성이상", 100, 1, 1, 1, sodium="-5")


def test_food_minerals_edit_page(client, tmp_path):
    c = client
    con = db.connect(tmp_path / "w.db")
    fid = diet.add_custom_food(con, "합성개인음식", 100, 10, 5, 5)
    con.close()
    page = c.get(f"/diet/foods/{fid}").text
    assert 'name="sodium"' in page and 'placeholder="모름"' in page
    assert c.post(f"/diet/foods/{fid}", data={"name": "합성개인음식", "kcal": "100", "serving_g": "100", "minerals": "1",
                                              "sodium": "820", "potassium": ""}, follow_redirects=False).status_code == 303
    con = db.connect(tmp_path / "w.db")
    f = diet.get_food(con, fid)
    con.close()
    assert f["sodium"] == 820 and f["potassium"] is None
    assert 'value="820"' in c.get(f"/diet/foods/{fid}").text
