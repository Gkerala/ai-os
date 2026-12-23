"""식단 모듈 (사용자 지시 2026-12-10): 계획·체크·합산, 수동 입력, 사진 분석(가짜 분석기), 체중, 습관 연결.
모든 값은 합성 데이터다(CLAUDE.md 2절 — 실제 건강 값 금지)."""
import csv
import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from aios import db, prefs
from aios_health import diet, habits
from aios.web.app import create_app

T = dt.date(2026, 12, 10)
PHONE = {"user-agent": "Mozilla/5.0 (Linux; Android 14; Pixel) Mobile"}
PC = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "d.db")
    yield c
    c.close()


def food(conn, name):
    f = diet.find_food(conn, name)
    assert f, name
    return f


# ---------- 영양표 ----------
def test_foods_csv_has_sources_and_no_duplicates():
    rows = list(csv.DictReader(diet.FOODS_CSV.open(encoding="utf-8")))
    assert len(rows) >= 156
    keys = [(r["source"], r["source_id"]) for r in rows]
    assert len(keys) == len(set(keys))
    for r in rows:
        assert r["source"] in ("usda_fndds", "mfds", "custom") and r["source_id"]
        assert 0 <= float(r["kcal"]) <= 1000 and float(r["serving_g"]) > 0
        assert r["source"] != "custom" or r["source_id"].startswith("std:")


def test_seed_is_idempotent_and_search(conn):
    n = len(diet.all_foods(conn))
    diet._seeded.clear()
    diet.ensure_foods(conn)
    assert len(diet.all_foods(conn)) == n
    assert diet.search(conn, "김치")[0]["name_ko"] in ("배추김치", "김치볶음밥")
    assert diet.search(conn, "김치 찌개") == [] or "찌개" in diet.search(conn, "김치 찌개")[0]["name_ko"]
    assert food(conn, "banana")["name_ko"] == "바나나"
    assert food(conn, "공기밥")["name_ko"] == "쌀밥"  # 별칭
    assert diet.find_food(conn, "없는음식xyz") is None


def test_grams_and_nutrition(conn):
    rice = food(conn, "쌀밥")
    assert diet.to_grams(rice, 1, "serving") == 210
    assert diet.to_grams(rice, "150", "g") == 150
    n = diet.nutrition(rice, 150)
    assert n["kcal"] == round(130 * 1.5, 1) and n["carb"] == round(28.2 * 1.5, 1)
    for bad in (("0", "g"), ("x", "g"), (1, "cup"), (9000, "g")):
        with pytest.raises(ValueError):
            diet.to_grams(rice, *bad)


def test_custom_food(conn):
    fid = diet.add_custom_food(conn, "합성 단백질바", 400, 30, 35, 12, 5, 50)
    f = diet.get_food(conn, fid)
    assert f["source"] == "custom" and f["source_id"].startswith("user:") and f["serving_g"] == 50
    assert diet.find_food(conn, "합성 단백질바")["id"] == fid
    with pytest.raises(ValueError):
        diet.add_custom_food(conn, "", 100, 1, 1, 1)
    with pytest.raises(ValueError):
        diet.add_custom_food(conn, "x", 5000, 1, 1, 1)


# ---------- 식사: 계획·체크·합산 ----------
def test_plan_check_and_totals(conn):
    d = T.isoformat()
    rice, egg = food(conn, "쌀밥"), food(conn, "삶은 달걀")
    a = diet.add_meal(conn, d, "breakfast", rice["id"], 1, "serving", eaten=False, via="plan", today=T)
    b = diet.add_meal(conn, d, "breakfast", egg["id"], 100, "g", eaten=False, via="plan", today=T)
    diet.add_meal(conn, d, "lunch", rice["id"], 100, "g", today=T)
    t = diet.day_totals(conn, d)
    assert t["kcal"] == 130 and t["slots"] == 1 and t["plan_items"] == 2  # 계획은 안 셈
    assert diet.set_eaten(conn, a) is True
    assert diet.day_totals(conn, d)["kcal"] == round(130 + 273, 1)
    assert diet.check_meal_slot(conn, d, "breakfast") == 1  # 남은 계획(b)만
    t = diet.day_totals(conn, d)
    assert t["kcal"] == round(130 + 273 + 155, 1) and t["slots"] == 2 and t["plan_items"] == 0
    assert diet.set_eaten(conn, b) is False  # 다시 누르면 해제
    diet.update_grams(conn, b, 50)
    m = conn.execute("SELECT grams, kcal FROM meals WHERE id = ?", (b,)).fetchone()
    assert (m["grams"], m["kcal"]) == (50, 77.5)
    diet.delete_meal(conn, b)
    with pytest.raises(LookupError):
        diet.delete_meal(conn, b)


def test_meal_validation(conn):
    rice = food(conn, "쌀밥")
    with pytest.raises(ValueError):
        diet.add_meal(conn, T.isoformat(), "brunch", rice["id"], 1, today=T)
    with pytest.raises(ValueError):
        diet.add_meal(conn, "2026-13-01", "lunch", rice["id"], 1, today=T)
    with pytest.raises(ValueError):
        diet.add_meal(conn, (T + dt.timedelta(days=30)).isoformat(), "lunch", rice["id"], 1, today=T)
    with pytest.raises(LookupError):
        diet.add_meal(conn, T.isoformat(), "lunch", 999999, 1, today=T)


def test_copy_day_history_and_metric(conn):
    d0, d1 = (T - dt.timedelta(days=1)).isoformat(), T.isoformat()
    rice, apple = food(conn, "쌀밥"), food(conn, "사과")
    diet.add_meal(conn, d0, "lunch", rice["id"], 1, "serving", today=T)
    diet.add_meal(conn, d0, "dinner", apple["id"], 1, "serving", today=T)
    assert diet.copy_day(conn, d0, d1, today=T) == 2
    assert diet.day_totals(conn, d1)["plan_items"] == 2 and diet.day_totals(conn, d1)["kcal"] == 0
    h = diet.history(conn, 30, today=T)
    assert [x["date"] for x in h] == [d1, d0] and h[1]["names"]["lunch"] == ["쌀밥"]
    assert diet.logged_days(conn, T - dt.timedelta(days=6), T) == 1


# ---------- 습관 연결 ----------
def test_habit_link_fills_meal_count(conn):
    d = T.isoformat()
    rice = food(conn, "쌀밥")
    diet.add_meal(conn, d, "breakfast", rice["id"], 1, "serving", today=T)
    hid = diet.link_habit(conn, today=T)
    assert diet.link_habit(conn, today=T) == hid  # 두 번 눌러도 하나
    h = habits.get(conn, hid)
    assert h["source"] == "diet_meals" and h["target"] == 2
    lg = lambda: conn.execute("SELECT value, done FROM habit_logs WHERE habit_id = ? AND date = ?", (hid, d)).fetchone()  # noqa: E731
    assert tuple(lg()) == (1, 0)
    diet.add_meal(conn, d, "dinner", rice["id"], 1, "serving", today=T)
    assert tuple(lg()) == (2, 1)
    with pytest.raises(PermissionError):  # 손으로는 못 넣는다
        habits.log(conn, hid, d, 5, today=T)


# ---------- 체중 ----------
def test_weights_last_of_day_and_chart(conn):
    for day, kg in (("2026-12-01", 70.0), ("2026-12-01", 69.5), ("2026-12-05", 69.0), ("2026-12-09", 68.6)):
        diet.add_weight(conn, day, kg, today=T)
    s = diet.weight_series(conn, 30, today=T)
    assert [p["kg"] for p in s] == [69.5, 69.0, 68.6]
    assert diet.current_weight(conn) == 68.6
    ch = diet.weight_chart(s, target=67)
    assert len(ch["pts"]) == 3 and ch["target_y"] is not None and ch["pts"][0]["x"] < ch["pts"][-1]["x"]
    assert diet.weight_chart(s[:1]) is None
    with pytest.raises(ValueError):
        diet.add_weight(conn, (T + dt.timedelta(days=1)).isoformat(), 70, today=T)
    with pytest.raises(ValueError):
        diet.add_weight(conn, None, 5, today=T)


# ---------- 권장량 (Mifflin-St Jeor · Katch-McArdle, 수치는 식에서 직접 계산) ----------
def test_targets_mifflin_keep():
    p = {"birth": "1996-01-01", "sex": "m", "height_cm": 175, "weight_kg": 70, "activity": 3, "goal": "keep"}
    tg = diet.targets(p, on=T)  # 30세
    bmr = 10 * 70 + 6.25 * 175 - 5 * 30 + 5
    tdee = bmr * 1.55
    assert tg["basis"]["bmr"] == round(bmr) and tg["kcal"] == round(tdee)
    assert tg["protein"] == 70 and tg["fat"] == round(tdee * 0.25 / 9)
    assert tg["carb"] == round((tdee - 70 * 4 - tdee * 0.25) / 4) and tg["sugar"] == round(tdee * 0.1 / 4)


def test_targets_lose_gain_floor_katch_bmi():
    base = {"birth": "1996-01-01", "sex": "f", "height_cm": 160, "weight_kg": 80, "activity": 1, "goal": "lose"}
    tg = diet.targets(base, on=T)
    bmr = 10 * 80 + 6.25 * 160 - 5 * 30 - 161
    tdee = bmr * 1.2
    assert tg["kcal"] == round(max(tdee - min(tdee * 0.2, 1000), min(max(1200, bmr), tdee)))
    assert tg["kcal"] == round(bmr)  # 감량값이 기초대사량보다 낮아 하한에 걸림
    assert tg["protein"] == round(1.2 * 25 * 1.6 * 1.6)  # BMI 31 → BMI 25 몸무게 기준
    lean = diet.targets({**base, "body_fat": 30}, on=T)  # 체지방 정상(여 ≤ 32) → 실제 몸무게
    assert lean["basis"]["method"] == "Katch-McArdle" and lean["protein"] == round(1.2 * 80)
    gain = diet.targets({**base, "goal": "gain", "activity": 4, "weight_kg": 55}, on=T)
    tdee_g = (10 * 55 + 6.25 * 160 - 150 - 161) * 1.725
    assert gain["kcal"] == round(tdee_g + min(tdee_g * 0.1, 500)) and gain["protein"] == round(1.6 * 55)
    assert diet.targets({"sex": "m"}) is None
    ov = diet.targets({"kcal_override": 1800, "goal": "keep"})
    assert ov["kcal"] == 1800 and ov["protein"] == round(1800 * 0.2 / 4)


def test_save_profile_validation(conn):
    diet.save_profile(conn, {"birth": "1990", "sex": "f", "height_cm": "165", "weight_kg": "60", "activity": "2", "goal": "keep"})
    assert diet.get_profile(conn)["height_cm"] == 165
    for bad in ({"height_cm": "20"}, {"sex": "x"}, {"birth": "abc"}, {"body_fat": "90"}):
        with pytest.raises(ValueError):
            diet.save_profile(conn, bad)


# ---------- 사진 분석 (가짜 분석기, 실제 claude 호출 없음) ----------
def test_analyze_photo_matches_table_and_multi(conn):
    sent = {}

    def fake(image, mtype, text):
        sent.update(image=image, mtype=mtype, text=text)
        return 'json: {"items":[{"name":"쌀밥","grams":200,"confidence":0.9},{"name":"김치찌개","grams":350},{"name":"배추김치","grams":40}]}'

    items = diet.analyze_photo(conn, b"\xff\xd8fakejpeg", "image/jpeg", runner=fake)
    assert [i["name"] for i in items] == ["쌀밥", "김치찌개", "배추김치"]
    assert items[0]["food"]["name_ko"] == "쌀밥" and items[2]["food"]["name_ko"] == "배추김치"
    assert items[1]["food"] is None or items[1]["food"]["name_ko"] == "김치찌개"
    # 사진과 지시문(영양표 이름 목록)만 보낸다 — 체중·프로필·기록 없음
    assert sent["image"] == b"\xff\xd8fakejpeg" and "체중" not in sent["text"].split("영양표 이름 목록")[1]
    assert "여러" in sent["text"]


def test_analyze_photo_rejects(conn):
    with pytest.raises(diet.PhotoError):
        diet.analyze_photo(conn, b"", "image/jpeg", runner=lambda *a: "{}")
    with pytest.raises(diet.PhotoError):
        diet.analyze_photo(conn, b"x" * (diet.PHOTO_MAX_BYTES + 1), "image/jpeg", runner=lambda *a: "{}")
    with pytest.raises(diet.PhotoError):
        diet.analyze_photo(conn, b"x", "application/pdf", runner=lambda *a: "{}")
    with pytest.raises(diet.PhotoError):
        diet.analyze_photo(conn, b"x", "image/png", runner=lambda *a: "모르겠어요")
    assert diet.analyze_photo(conn, b"x", "image/png", runner=lambda *a: '{"items":[]}') == []


# ---------- 웹 ----------
def client(tmp_path, runner=None):
    return TestClient(create_app(tmp_path / "w.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none",
                                 photo_runner=runner), follow_redirects=False)


def test_diet_page_manual_add_and_overview(tmp_path):
    c = client(tmp_path)
    today = dt.date.today().isoformat()
    page = c.get("/diet", headers=PC).text
    assert "식사 넣기" in page and 'id="food-list"' in page
    # PC: 카메라 대신 파일 고르기 + 끌어놓기 띠 (v0.37.0)
    assert "사진 골라 분석" in page and 'class="photo drop"' in page and "사진 찍어 분석" not in page and 'capture=' not in page
    r = c.post("/diet/meals", data={"date": today, "meal": "lunch", "food_name": "쌀밥", "amount": "1", "unit": "serving", "mode": "plan"})
    assert r.status_code == 303 and r.headers["location"].endswith("#meal-lunch")
    r = c.post("/diet/meals", data={"date": today, "meal": "lunch", "food_name": "없는음식xyz", "amount": "1"})
    assert r.status_code == 303 and "error=" in r.headers["location"]
    home = c.get("/").text
    card = home.split('id="diet"')[1].split("</section>")[0]
    assert "오늘 식단" in home and "쌀밥" in card and 'action="/diet/meals/1/toggle"' in card  # '오늘' 큐의 식단 계획 줄
    r = c.post("/diet/meals/1/toggle", data={"back": "/"})
    assert r.headers["location"] == "/#diet"
    assert "273" in c.get("/diet").text or "273" in c.get("/").text  # 쌀밥 1인분 210 g = 273 kcal
    assert c.post("/diet/meals/1/grams", data={"grams": "100"}).status_code == 303
    assert c.post("/diet/meals/1/grams", data={"grams": "-1"}).status_code == 400
    assert c.post("/diet/meals/99/toggle").status_code == 404
    assert c.post("/diet/meals/1/delete").status_code == 303
    assert c.get("/diet?date=bad").status_code == 200
    aside = c.get("/diet").text.split("<aside>")[1].split("</aside>")[0]
    assert 'href="/diet" class="m on"' in aside and "생활" in aside


def test_photo_flow_phone(tmp_path):
    seen = []

    def fake(image, mtype, text):
        seen.append((len(image), mtype))
        return '{"items":[{"name":"쌀밥","grams":180},{"name":"합성모름음식","grams":50}]}'

    c = client(tmp_path, fake)
    today = dt.date.today().isoformat()
    phone = c.get("/diet", headers=PHONE).text
    assert "사진 찍어 분석" in phone and 'capture="environment"' in phone
    assert "앨범에서 골라 분석" in phone and 'id="photo-pick"' in phone  # 이미 찍은 사진 올리기 (v0.37.0)
    # JS 없이 보낼 때: 카메라 칸은 비고 앨범 칸에 파일 → 앨범 파일을 분석
    r = c.post("/diet/photo", data={"date": today, "meal": "dinner"},
               files=[("photo", ("", b"", "application/octet-stream")), ("photo", ("g.png", b"\x89PNGx", "image/png"))], headers=PHONE)
    assert r.status_code == 200 and seen.pop() == (5, "image/png")
    r = c.post("/diet/photo", data={"date": today, "meal": "dinner"}, files={"photo": ("p.jpg", b"\xff\xd8abc", "image/jpeg")}, headers=PHONE)
    assert r.status_code == 200 and seen == [(5, "image/jpeg")]
    assert "사진은 이미 지웠어요" in r.text and 'value="쌀밥"' in r.text and "합성모름음식" in r.text
    assert not list(tmp_path.glob("**/*.jpg"))  # 사진 파일을 남기지 않음
    r = c.post("/diet/photo/save", data={"date": today, "meal": "dinner", "n": "2", "use0": "1", "food_name0": "쌀밥", "grams0": "180",
                                          "food_name1": "합성모름음식", "grams1": "50"})
    assert r.status_code == 303 and "error" not in r.headers["location"]
    conn = db.connect(tmp_path / "w.db")
    rows = conn.execute("SELECT name, grams, via, eaten, meal FROM meals").fetchall()
    conn.close()
    assert [tuple(x) for x in rows] == [("쌀밥", 180, "photo", 1, "dinner")]
    bad = c.post("/diet/photo", data={"date": today}, files={"photo": ("p.pdf", b"%PDF", "application/pdf")}, headers=PHONE)
    assert bad.status_code == 200 and "사진 파일" in bad.text


def test_parse_photo_est_bounds():
    items = diet.parse_photo_items(json.dumps({"items": [
        {"name": "합성국수", "grams": 400, "est": {"kcal": 120, "carb": 20, "protein": 4, "fat": 2.5, "sugar": 1}},
        {"name": "합성음료", "grams": 300, "est": {"kcal": 40, "carb": 10, "sugar": 9}, "liquid": True},
        {"name": "이상값", "grams": 100, "est": {"kcal": 5000, "carb": 1}},
        {"name": "합초과", "grams": 100, "est": {"kcal": 300, "carb": 60, "protein": 30, "fat": 30}},
        {"name": "당초과", "grams": 100, "est": {"kcal": 100, "carb": 5, "sugar": 20}},
        {"name": "kcal없음", "grams": 100, "est": {"carb": 5}},
        {"name": "est없음", "grams": 100}]}))
    est = {i["name"]: i["est"] for i in items}
    assert est["합성국수"] == {"kcal": 120, "carb": 20, "protein": 4, "fat": 2.5, "sugar": 1}
    assert est["합성음료"]["protein"] == 0 and items[1]["liquid"] is True
    assert all(est[n] is None for n in ("이상값", "합초과", "당초과", "kcal없음", "est없음"))


def test_analyze_photo_est_only_for_unmatched(conn):
    def fake(image, mtype, text):
        assert "100 g당" in text  # 표에 없는 음식만 추정값을 달라고 한다
        return json.dumps({"items": [{"name": "쌀밥", "grams": 200, "est": {"kcal": 999, "carb": 1}},
                                     {"name": "합성모름국수", "grams": 400, "est": {"kcal": 110, "carb": 18, "protein": 4, "fat": 2}}]})
    a, b = diet.analyze_photo(conn, b"\xff\xd8x", "image/jpeg", runner=fake)
    assert a["food"] and a["est"] is None  # 표에 있으면 내장값만
    assert b["food"] is None and b["est"]["kcal"] == 110


def test_photo_flow_pc_with_estimate(tmp_path):
    seen = []

    def fake(image, mtype, text):
        seen.append(mtype)
        return json.dumps({"items": [{"name": "합성모름국수", "grams": 400, "est": {"kcal": 110, "carb": 18, "protein": 4, "fat": 2, "sugar": 1}},
                                     {"name": "합성모름차", "grams": 250, "liquid": True, "est": {"kcal": 2, "carb": 0.5}},
                                     {"name": "합성모름떡", "grams": 80}]})

    c = client(tmp_path, fake)
    today = dt.date.today().isoformat()
    # PC 끌어놓기 경로: JS가 본문에 사진만 담아 보낸다
    r = c.post(f"/diet/photo?date={today}&meal=lunch", content=b"\xff\xd8pc", headers={**PC, "content-type": "image/jpeg"})
    assert r.status_code == 200 and seen == ["image/jpeg"]
    assert "Claude 추정값으로 넣기" in r.text and 'name="est_kcal0" value="110"' in r.text and 'name="liquid1"' in r.text
    assert 'name="est_use2"' not in r.text  # 추정값이 없으면 블록도 없음
    assert not list(tmp_path.glob("**/*.jpg"))
    form = {"date": today, "meal": "lunch", "n": "3",
            "use0": "1", "food_name0": "", "pname0": "합성모름국수", "grams0": "400", "est_use0": "1",
            "est_kcal0": "100", "est_carb0": "18", "est_protein0": "4", "est_fat0": "2", "est_sugar0": "1",
            "use1": "1", "food_name1": "", "pname1": "합성모름차", "grams1": "250", "liquid1": "1",  # 추정값 끔 → 저장 안 됨
            "est_kcal1": "2", "est_carb1": "0.5", "est_protein1": "0", "est_fat1": "0", "est_sugar1": "0"}
    r = c.post("/diet/photo/save", data=form)
    assert r.status_code == 303 and "error=" in r.headers["location"]  # 이름도 추정값도 없는 줄은 오류
    form.pop("use1")
    r = c.post("/diet/photo/save", data=form)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    conn = db.connect(tmp_path / "w.db")
    f = diet.find_food(conn, "합성모름국수")
    assert f and f["kcal"] == 100 and f["approx"] == 1 and str(f["source_id"]).startswith("user:ai:")  # 고친 값으로 개인 음식
    rows = conn.execute("SELECT name, grams, via FROM meals").fetchall()
    conn.close()
    names = [tuple(x) for x in rows]
    assert ("합성모름국수", 400, "photo") in names and len(names) == 2  # 첫 번째 시도에서 들어간 것 포함(같은 개인 음식 재사용)


def test_weight_log_profile_and_habit_routes(tmp_path):
    c = client(tmp_path)
    assert "상세 입력" in c.get("/profile").text  # 프로필이 없으면 바로 입력 폼
    assert "체중 기록이 없어요" in c.get("/weight").text
    today = dt.date.today()
    assert c.post("/diet/weights", data={"date": (today - dt.timedelta(days=9)).isoformat(), "kg": "70.2"}).status_code == 303
    assert c.post("/weight", data={"date": today.isoformat(), "kg": "69.8", "days": "30"}).headers["location"] == "/weight?days=30"
    assert "error=" in c.post("/weight", data={"kg": "abc"}).headers["location"]
    page = c.get("/weight?days=365").text
    assert "<polyline" in page and "69.8" in page and "기간 변화" in page and "-0.4" in page
    assert c.get("/weight?days=0").status_code == 200 and c.get("/weight?days=7").status_code == 200  # 없는 기간은 90일로
    assert c.post("/weight/1/delete").status_code == 303 and c.post("/diet/weights/9/delete").status_code == 404
    assert c.get("/diet/profile", follow_redirects=False).headers["location"] == "/profile"
    assert c.post("/profile", data={"birth": "1995-05-05", "sex": "m", "height_cm": "178", "weight_kg": "72",
                                    "activity": "3", "goal": "lose"}).headers["location"] == "/profile?saved=1"
    pp = c.get("/profile").text  # 저장된 값이 있으면 보기 화면 (v0.40.0)
    assert "하루 권장량" in pp and "Mifflin" in pp and "BMI" in pp
    assert "저장된 프로필" in pp and "1995-05-05" in pp and "178 cm" in pp and 'href="/profile?edit=1"' in pp and "<b>상세 입력</b>" not in pp
    assert "비어 있어서" not in pp and 'href="/profile?edit=1#f-target_kg"' in pp  # 빈 상세 칸은 그 칸으로 가는 링크
    ep = c.get("/profile?edit=1").text
    assert "<b>상세 입력</b>" in ep and 'id="f-birth" name="birth" value="1995-05-05"' in ep and "취소" in ep and "저장된 프로필" not in ep
    assert "error=" in c.post("/profile", data={"height_cm": "5"}).headers["location"]
    assert "목표 날짜" in c.post("/profile", data={"target_date": "2000-01-01"}, follow_redirects=True).text
    # 몸무게 + '체중 기록에도 남기기' → 오늘 기록이 생긴다
    c.post("/profile", data={"sex": "m", "birth": "1995", "height_cm": "178", "weight_kg": "71.5", "activity": "3", "goal": "lose",
                             "log_weight": "1", "target_kg": "68", "waist_cm": "84", "muscle_kg": "33", "diet_note": "합성 메모"})
    wp = c.get("/weight").text
    assert "71.5" in wp and "<b>68 kg</b>" in wp and "3.5 kg 빼면" in wp
    pp = c.get("/profile").text
    assert "합성 메모" in pp and "84 cm" in pp and "골격근 비율" in pp and "기준 안쪽" in pp
    assert "지난 식사" in c.get("/diet/log").text
    assert "습관에 '식단 기록' 연결" in c.get("/diet").text
    assert c.post("/diet/habit").status_code == 303
    hp = c.get("/habits").text
    assert "식단 기록" in hp and "식단에서 자동" in hp


def test_weight_stats_trend_and_bmi():
    s = [{"date": "2026-11-01", "kg": 72.0}, {"date": "2026-11-08", "kg": 71.5}, {"date": "2026-11-15", "kg": 71.0}, {"date": "2026-11-22", "kg": 70.5}]
    assert diet.trend(s) == -0.5
    assert diet.trend(s[:2]) is None
    assert diet.moving_avg([{"date": "2026-11-01", "kg": 70}, {"date": "2026-11-03", "kg": 72}])[-1]["kg"] == 71
    st = diet.weight_stats(s, {"height_cm": 180, "target_kg": 69.5, "target_date": "2026-12-20"}, today=dt.date(2026, 11, 22))
    assert st["change"] == -1.5 and st["min"] == 70.5 and st["max"] == 72.0 and st["to_target"] == -1.0
    assert st["eta"] == "2026-12-06" and st["need_per_week"] == -0.25
    assert st["bmi"]["band"] == "정상" and diet.bmi(80, 175)["band"] == "1단계 비만"
    ch = diet.weight_chart(s, 69.5)
    assert ch["ma_path"] and len(ch["xticks"]) == 5 and ch["target_y"] is not None
    assert diet.weight_chart(s[:1]) is None and diet.weight_stats([]) is None


def test_weight_table_diff(conn):
    diet.add_weight(conn, (dt.date.today() - dt.timedelta(days=2)).isoformat(), 70)
    diet.add_weight(conn, None, 69.4)
    rows = diet.weight_table(conn)
    assert rows[0]["diff"] == -0.6 and rows[1]["diff"] is None


def test_profile_detail_fields_and_fill(conn):
    diet.save_profile(conn, {"sex": "f", "birth": "1990", "waist_cm": "80", "muscle_kg": "22", "diet_note": "x" * 400,
                             "target_date": (dt.date.today() + dt.timedelta(days=30)).isoformat()})
    p = diet.get_profile(conn)
    assert p["waist_cm"] == 80 and p["muscle_kg"] == 22 and len(p["diet_note"]) == 300
    f = diet.profile_fill(p)
    assert f["basic"] == 2 and f["detail"] == 4
    with pytest.raises(ValueError):
        diet.save_profile(conn, {"waist_cm": "10"})


def test_diet_module_off_and_remote_hidden(tmp_path):
    c = client(tmp_path)
    conn = db.connect(tmp_path / "w.db")
    prefs.set_pref(conn, "diet", "remote", False)
    conn.close()
    remote = {"host": "phone.tail1234.ts.net"}
    assert c.get("/diet", headers=remote).status_code == 404
    assert c.post("/diet/weights", data={"kg": "70"}, headers=remote).status_code == 404
    for path in ("/weight", "/profile", "/diet/profile", "/diet/log", "/diet/week"):
        assert c.get(path, headers=remote).status_code == 404, path
    assert c.post("/profile", data={"height_cm": "170"}, headers=remote).status_code == 404
    assert c.post("/weight", data={"kg": "70"}, headers=remote).status_code == 404
    assert 'href="/diet"' not in c.get("/", headers=remote).text
    assert c.get("/diet").status_code == 200  # 이 PC에서는 보임
    conn = db.connect(tmp_path / "w.db")
    prefs.set_pref(conn, "diet", "enabled", False)
    conn.close()
    assert c.get("/diet").status_code == 404 and 'id="diet"' not in c.get("/").text
    assert c.get("/weight").status_code == 404 and c.get("/profile").status_code == 404
    assert 'href="/weight"' not in c.get("/").text


def test_profile_does_not_log_unchanged_weight_and_keeps_past_target(tmp_path):
    c = client(tmp_path)
    old = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    c.post("/weight", data={"date": old, "kg": "72"})
    base = {"sex": "f", "birth": "1990", "height_cm": "165", "weight_kg": "72", "activity": "2", "goal": "keep", "log_weight": "1"}
    assert c.post("/profile", data=base).headers["location"] == "/profile?saved=1"
    conn = db.connect(tmp_path / "w.db")
    assert [r["date"] for r in diet.weight_table(conn)] == [old]  # 값이 그대로면 오늘 기록을 만들지 않는다
    conn.execute("UPDATE diet_profile SET target_date = '2020-01-01'")
    conn.commit()
    conn.close()
    assert c.post("/profile", data={**base, "target_date": "2020-01-01"}).headers["location"] == "/profile?saved=1"
    assert "error=" in c.post("/profile", data={**base, "target_date": dt.date.today().isoformat()}).headers["location"]
    assert c.post("/profile", data={**base, "weight_kg": "71.4"}).status_code == 303
    conn = db.connect(tmp_path / "w.db")
    assert diet.current_weight(conn) == 71.4
    conn.close()
    assert c.get("/weight?days=abc").status_code == 200
    assert c.post("/weight", data={"kg": "abc", "days": "30"}).headers["location"].startswith("/weight?days=30&error=")


def test_health_values_not_in_records_or_brief(tmp_path, conn):
    """식단 값은 records·FTS(물어보기 후보)에 들어가지 않는다."""
    rice = food(conn, "쌀밥")
    diet.add_meal(conn, T.isoformat(), "lunch", rice["id"], 1, "serving", today=T)
    diet.add_weight(conn, T.isoformat(), 70.5, today=T)
    assert conn.execute("SELECT count(*) FROM records").fetchone()[0] == 0
    # 브리핑·물어보기·분류 코드가 식단 테이블을 읽지 않는다 (Claude로 가는 경로)
    from aios import ROOT
    root = ROOT / "aios"
    for f in [*(root / "brief").glob("*.py"), root / "ask.py", root / "pipeline.py", root / "vault.py"]:
        text = f.read_text(encoding="utf-8")
        for t in ("FROM meals", "FROM weights", "diet_profile", "import diet", "from . import diet"):
            assert t not in text, (f.name, t)


# ---------- 검증자 지적 보완 ----------
def test_photo_raw_body_in_memory(tmp_path):
    seen = []
    c = client(tmp_path, lambda image, mtype, text: (seen.append((image, mtype)), '{"items":[{"name":"바나나","grams":120}]}')[1])
    r = c.post("/diet/photo?date=2026-12-10&meal=snack", content=b"\xff\xd8raw", headers={**PHONE, "content-type": "image/jpeg"})
    assert r.status_code == 200 and seen == [(b"\xff\xd8raw", "image/jpeg")] and 'value="바나나"' in r.text
    big = c.post("/diet/photo", content=b"x" * (diet.PHOTO_MAX_BYTES + 10), headers={"content-type": "image/jpeg"})
    assert "8 MB" in big.text


def test_claude_command_has_no_session_persistence(monkeypatch, conn):
    import subprocess
    calls = {}

    class R:
        returncode, stderr = 0, ""
        stdout = json.dumps({"type": "result", "result": '{"items":[]}', "is_error": False, "usage": {}})

    def fake_run(cmd, **kw):
        calls.update(cmd=cmd, kw=kw)
        return R()

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("aios.claude.claude_bin", lambda: "claude")
    monkeypatch.setattr("aios.claude.log_usage", lambda *a, **k: None)
    diet.add_custom_food(conn, "합성비밀음식", 100, 1, 1, 1)
    assert diet.analyze_photo(conn, b"\xff\xd8x", "image/jpeg") == []
    cmd = calls["cmd"]
    assert "--no-session-persistence" in cmd and cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd and cmd[cmd.index("--setting-sources") + 1] == ""
    msg = json.loads(calls["kw"]["input"])
    content = msg["message"]["content"]
    assert [b["type"] for b in content] == ["image", "text"]
    assert "합성비밀음식" not in content[1]["text"] and "쌀밥" in content[1]["text"]


def test_extreme_dates_and_diet_habit_hidden_remotely(tmp_path):
    c = client(tmp_path)
    assert c.get("/diet?date=9999-12-31").status_code == 200 and c.get("/diet?date=0001-01-01").status_code == 200
    c.post("/diet/habit")
    conn = db.connect(tmp_path / "w.db")
    prefs.set_pref(conn, "diet", "remote", False)
    conn.close()
    remote = {"host": "phone.tail1234.ts.net"}
    assert "식단 기록" not in c.get("/habits", headers=remote).text
    assert "식단 기록" not in c.get("/", headers=remote).text.split('id="habits"')[1].split("</section>")[0]
    assert "식단 기록" in c.get("/habits").text


# ---------- 체중 아침·저녁 (v0.18.0, 합성 데이터) ----------
def test_migration_15_backfills_slot_from_created_at(tmp_path):
    import sqlite3
    raw = sqlite3.connect(tmp_path / "old.db")
    for v, sql in enumerate(db.MIGRATIONS[:14], start=1):
        raw.executescript(f"BEGIN; {sql} PRAGMA user_version = {v}; COMMIT;")
    raw.executemany("INSERT INTO weights(date, kg, created_at) VALUES (?, ?, ?)",
                    [("2026-12-01", 70.0, "2026-12-01T07:30:00+09:00"), ("2026-12-01", 70.8, "2026-12-01T21:05:00+09:00"),
                     ("2026-12-02", 69.9, "2026-12-02T11:59:59+09:00"), ("2026-12-03", 69.5, "엉뚱한 값")])
    raw.commit()
    assert db.migrate(raw) == len(db.MIGRATIONS)
    assert [r[0] for r in raw.execute("SELECT slot FROM weights ORDER BY id")] == ["am", "pm", "am", "am"]
    raw.close()


def test_weight_slots_overwrite_series_day_and_table(conn):
    diet.add_weight(conn, "2026-12-08", 70.0, today=T, slot="am")
    diet.add_weight(conn, "2026-12-08", 70.9, today=T, slot="pm")
    diet.add_weight(conn, "2026-12-09", 69.8, today=T, slot="am")
    diet.add_weight(conn, "2026-12-09", 69.6, today=T, slot="am")  # 같은 칸 → 덮어씀
    diet.add_weight(conn, "2026-12-10", 70.4, today=T, slot="pm")
    assert conn.execute("SELECT count(*) FROM weights WHERE date = '2026-12-09'").fetchone()[0] == 1
    am = diet.weight_series(conn, 30, today=T, slot="am")
    pm = diet.weight_series(conn, 30, today=T, slot="pm")
    assert [p["kg"] for p in am] == [70.0, 69.6] and [p["kg"] for p in pm] == [70.9, 70.4]
    assert [p["kg"] for p in diet.weight_series(conn, 30, today=T)] == [70.0, 69.6, 70.4]  # 아침 우선, 없으면 저녁
    d = diet.weight_day(conn, "2026-12-08")
    assert d["am"]["kg"] == 70.0 and d["pm"]["kg"] == 70.9 and d["diff"] == 0.9
    d = diet.weight_day(conn, "2026-12-10")
    assert d["am"] is None and d["diff"] is None
    rows = diet.weight_table(conn)
    assert [r["date"] for r in rows] == ["2026-12-10", "2026-12-09", "2026-12-08"]
    assert rows[2]["gap"] == 0.9 and rows[1]["diff"] == -0.4 and rows[0]["diff"] is None and rows[2]["diff"] is None
    ch = diet.weight_chart({"am": am, "pm": pm}, 68)
    assert [ln["key"] for ln in ch["lines"]] == ["am", "pm"] and ch["ma_path"] is None and ch["target_y"] is not None
    assert diet.weight_chart({"am": am[:1], "pm": []}) is None
    with pytest.raises(ValueError):
        diet.add_weight(conn, "2026-12-10", 70, today=T, slot="noon")
    assert diet.guess_slot(dt.datetime(2026, 12, 10, 11, 59)) == "am" and diet.guess_slot(dt.datetime(2026, 12, 10, 12, 0)) == "pm"


def test_weight_page_morning_evening(tmp_path):
    c = client(tmp_path)
    today = dt.date.today()
    page = c.get("/weight").text
    assert page.count("아직 안 잼") == 2 and 'name="slot"' in page
    y = (today - dt.timedelta(days=1)).isoformat()
    c.post("/weight", data={"date": y, "kg": "70.2", "slot": "am"})
    c.post("/weight", data={"date": y, "kg": "70.9", "slot": "pm"})
    r = c.post("/weight", data={"date": today.isoformat(), "kg": "69.9", "slot": "am", "days": "30", "view": "am"})
    assert r.headers["location"] == "/weight?days=30&view=am"
    assert "error=" in c.post("/weight", data={"kg": "70", "slot": "noon"}).headers["location"]
    page = c.get("/weight").text
    assert page.count("아직 안 잼") == 1 and "69.9" in page and 'class="series am"' in page and 'class="series pm"' in page
    assert "+0.7" in page  # 어제 저녁 − 아침
    am_only = c.get("/weight?view=am").text
    assert 'class="series pm"' not in am_only and "아침 값 기준" in am_only
    assert c.get("/weight?view=xx").status_code == 200


# ---------- ml 단위 (2026-12-14) ----------
def test_ml_unit_add_copy_and_page(tmp_path):
    conn = db.connect(tmp_path / "ml.db")
    milk = food(conn, "우유")
    assert diet.to_grams(milk, "250", "ml") == 250  # 1 ml ≈ 1 g
    d0, d1 = (T - dt.timedelta(days=1)).isoformat(), T.isoformat()
    mid = diet.add_meal(conn, d0, "breakfast", milk["id"], 250, "ml", today=T)
    r = conn.execute("SELECT unit, grams, kcal FROM meals WHERE id = ?", (mid,)).fetchone()
    assert r["unit"] == "ml" and r["grams"] == 250 and r["kcal"] == diet.nutrition(milk, 250)["kcal"]
    rice = food(conn, "쌀밥")
    gid = diet.add_meal(conn, d0, "lunch", rice["id"], 1, "serving", today=T)
    assert conn.execute("SELECT unit FROM meals WHERE id = ?", (gid,)).fetchone()[0] == "g"
    diet.update_grams(conn, mid, 300)
    assert conn.execute("SELECT unit FROM meals WHERE id = ?", (mid,)).fetchone()[0] == "ml"
    diet.copy_day(conn, d0, d1, today=T)
    assert [x["unit"] for x in diet.day_meals(conn, d1)["breakfast"]] == ["ml"]
    conn.close()

    c = client(tmp_path)
    today = dt.date.today().isoformat()
    assert '<option value="ml">ml</option>' in c.get("/diet", headers=PC).text
    r = c.post("/diet/meals", data={"date": today, "meal": "breakfast", "food_name": "우유", "amount": "200", "unit": "ml"})
    assert r.status_code == 303
    page = c.get(f"/diet?date={today}", headers=PC).text
    assert "200 ml" in page


def test_weight_entry_checks_weight_habit(conn):
    from aios_health import habits
    hw = habits.add(conn, "체중 재기", "check")
    other = habits.add(conn, "영양제", "check")
    cnt = habits.add(conn, "몸무게 메모", "count", unit="회", target=2)  # 수치형은 건드리지 않는다
    diet.add_weight(conn, T.isoformat(), 70, today=T, slot="am")
    done = {r[0]: r[1] for r in conn.execute("SELECT habit_id, done FROM habit_logs WHERE date = ?", (T.isoformat(),))}
    assert done == {hw: 1}
    diet.add_weight(conn, T.isoformat(), 70.4, today=T, slot="pm")  # 두 번 넣어도 체크 그대로(뒤집지 않음)
    assert conn.execute("SELECT done FROM habit_logs WHERE habit_id = ? AND date = ?", (hw, T.isoformat())).fetchone()[0] == 1
    past = (T - dt.timedelta(days=3)).isoformat()
    diet.add_weight(conn, past, 70.1, today=T)
    assert conn.execute("SELECT done FROM habit_logs WHERE habit_id = ? AND date = ?", (hw, past)).fetchone()[0] == 1
    assert other and cnt


def test_mobile_nutrient_bars_not_grid_rows(tmp_path):
    # 폰에서 표의 tr을 grid로 바꾸면 일부 브라우저가 막대 칸 너비를 0으로 잡아 막대가 사라졌다 (2026-12-15)
    page = client(tmp_path).get("/diet").text
    assert ".ntab tr { display:grid" not in page
    assert ".ntab td.bar { flex:1 0 100%" in page and ".nbar { min-width:120px; }" in page
    # base.html의 진행 막대 .bar(높이 5px·overflow hidden)가 막대 칸(td.bar)에 걸려 폰에서 잘렸다 → 표 안에서 되돌림
    assert ".ntab .bar { width:40%; min-width:200px; height:auto; overflow:visible;" in page


def test_claude_run_skips_user_mcp_and_settings(monkeypatch):
    """claude -p에 사용자 커넥터·플러그인·설정이 실리면 호출마다 13만 토큰이 넘게 든다."""
    import subprocess
    from aios import claude
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"result": "ok"}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(claude, "claude_bin", lambda: "claude")
    monkeypatch.setattr(claude, "log_usage", lambda *a, **k: None)
    claude.run("합성 입력", "지시", "test")
    cmd = seen["cmd"]
    assert "--strict-mcp-config" in cmd and cmd[cmd.index("--setting-sources") + 1] == ""
    assert "--no-session-persistence" in cmd


# ---------- 주간 분석 ----------
def test_week_totals_average_and_navigation(conn):
    """목요일(T)에 본 이번 주: 계획·기록 없는 날·오늘은 평균에 안 들어간다."""
    rice = food(conn, "쌀밥")["id"]  # 130 kcal/100 g
    for day, meal, g, eaten in (("2026-12-07", "lunch", 500, True), ("2026-12-07", "dinner", 500, True), ("2026-12-09", "lunch", 1000, True),
                                ("2026-12-08", "lunch", 300, False), ("2026-12-10", "lunch", 100, True), ("2026-12-06", "lunch", 100, True)):
        conn.execute("INSERT INTO meals(date, meal, food_id, name, grams, kcal, carb, protein, fat, sugar, eaten, via, created_at) "
                     "VALUES (?,?,?,'쌀밥',?,?,10,5,1,0,?,'manual','x')", (day, meal, rice, g, g * 1.3, int(eaten)))
    w = diet.week(conn, T, T)
    assert (w["first"], w["last"], w["current"], w["next"], w["prev"]) == ("2026-12-07", "2026-12-13", True, None, "2026-11-30")
    assert [x["kcal"] for x in w["days"]] == [1300, None, 1300, 130, None, None, None]
    assert [x["wd"] for x in w["days"]] == list("월화수목금토일")
    assert w["days"][0]["slots"] == 2 and w["days"][3]["today"] and w["days"][4]["future"]
    assert w["avg"]["kcal"] == 1300 and w["avg"]["carb"] == 15 and w["avg_days"] == 2 and w["logged"] == 3
    assert w["targets"] is None and w["goal_pct"] is None and w["days"][0]["diff"] is None
    diet.save_profile(conn, {"kcal_override": "2000"})
    w = diet.week(conn, T, T)
    assert w["days"][0]["diff"] == -700 and w["days"][1]["diff"] is None
    assert w["ticks"][0]["v"] == 0 and w["ticks"][-1]["pct"] == 100 and w["goal_pct"] <= 100
    old = diet.week(conn, dt.date(2026, 12, 6), T)
    assert (old["first"], old["next"], old["current"], old["avg_days"]) == ("2026-11-30", "2026-12-07", False, 1)


def test_week_axis_covers_top():
    for top in (1, 90, 400, 401, 2000, 2101, 9999, 45000):
        end, ticks = diet._axis(top)
        assert end >= top and ticks[0] == 0 and ticks[-1] == end and len(ticks) <= 6


def test_week_page(tmp_path):
    c = client(tmp_path)
    today = dt.date.today()
    assert "먹음으로 체크한 식사가 없어요" in c.get("/diet/week").text
    c.post("/diet/meals", data={"date": today.isoformat(), "meal": "lunch", "food_name": "쌀밥", "amount": "1", "unit": "serving", "mode": "eaten"})
    page = c.get("/diet/week").text
    assert f'href="/diet?date={today.isoformat()}"' in page and "273" in page and 'class="goalln"' not in page
    assert 'aria-label="다음 주"' not in page and "이번 주로" not in page
    assert "273" in c.get("/diet/week?date=2100-01-01").text  # 앞날은 이번 주로
    assert c.get("/diet/week?date=bad").status_code == 200
    past = c.get(f"/diet/week?date={(today - dt.timedelta(days=7)).isoformat()}").text
    assert 'aria-label="다음 주"' in past and "이번 주로" in past
    assert 'href="/diet/week' in c.get("/diet").text and 'href="/diet/week"' in c.get("/diet/log").text
