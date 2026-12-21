"""식사 양을 인분·g·ml·개로 넣기 (사용자 요청 2026-12-15). 모든 음식·값은 합성 데이터다(CLAUDE.md 2절)."""
import datetime as dt
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from aios import db
from aios_health import diet
from aios.web.app import create_app

PC = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
T = dt.date(2026, 12, 15)
ANS = json.dumps({"found": True, "name": "합성 찐빵", "serving_g": 240, "liquid": False,
                  "per100g": {"kcal": 200, "carb": 40, "protein": 6, "fat": 2, "sugar": 10}, "basis": "합성 값"})


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "u.db")
    yield c
    c.close()


def _meal(conn, mid):
    return dict(conn.execute("SELECT * FROM meals WHERE id = ?", (mid,)).fetchone())


PIECE = json.dumps({"piece_g": 45, "basis": "합성 근거"})


def client(tmp_path, runner=None, piece=None):
    return TestClient(create_app(tmp_path / "w.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none",
                                 delivery_runner=runner or (lambda name: ANS),
                                 piece_runner=piece or (lambda name: PIECE)), follow_redirects=False)


def test_to_grams_all_units():
    f = {"serving_g": 150, "piece_g": None}
    assert diet.to_grams(f, 2, "serving") == 300
    assert diet.to_grams(f, 80, "g") == 80
    assert diet.to_grams(f, 80, "ml") == 80          # 1 ml ≈ 1 g
    assert diet.to_grams(f, 2, "piece") == 300        # 1개 무게 모름 → 1개 = 1인분
    assert diet.to_grams(f, 2, "piece", "45") == 90   # 이번에 적은 1개 무게
    assert diet.to_grams({"serving_g": 150, "piece_g": 30}, 3, "piece") == 90  # 음식에 적힌 1개 무게
    assert diet.piece_weight({"serving_g": 150, "piece_g": None}) == (150, False)
    assert diet.piece_weight({"serving_g": 150, "piece_g": 30}) == (30, True)
    for bad in ((1, "cup"), (2, "piece", "0"), (2, "piece", "x"), (100, "piece", "100")):  # 없는 단위·틀린 무게·5 kg 넘음
        with pytest.raises(ValueError):
            diet.to_grams(f, *bad)


def test_add_meal_piece_remembers_weight(conn):
    fid = diet.add_custom_food(conn, "합성 만두", 250, 30, 10, 9, 2, 200)
    a = diet.add_meal(conn, T.isoformat(), "lunch", fid, 2, "piece", today=T)  # 모름 → 1인분 200 g씩
    m = _meal(conn, a)
    assert m["grams"] == 400 and m["kcal"] == 1000 and m["unit"] == "g"
    assert diet.get_food(conn, fid)["piece_g"] is None
    b = diet.add_meal(conn, T.isoformat(), "lunch", fid, 4, "piece", today=T, piece_g="35")  # 1개 35 g → 기억
    assert _meal(conn, b)["grams"] == 140 and _meal(conn, b)["kcal"] == 350
    assert diet.get_food(conn, fid)["piece_g"] == 35
    c = diet.add_meal(conn, T.isoformat(), "dinner", fid, 3, "piece", today=T)  # 다음부터는 기억한 무게
    assert _meal(conn, c)["grams"] == 105
    d = diet.add_meal(conn, T.isoformat(), "dinner", fid, 1, "serving", today=T, piece_g="99")  # 인분이면 piece_g는 무시
    assert _meal(conn, d)["grams"] == 200 and diet.get_food(conn, fid)["piece_g"] == 35


def test_piece_on_builtin_food_survives_reseed(conn):
    rice = diet.find_food(conn, "쌀밥")
    diet.add_meal(conn, T.isoformat(), "lunch", rice["id"], 1, "piece", today=T, piece_g="180")
    diet._seeded.clear()
    diet.ensure_foods(conn)  # CSV를 다시 넣어도 1개 무게는 남는다
    assert diet.get_food(conn, rice["id"])["piece_g"] == 180


def test_liquid_piece_and_ml(conn):
    fid = diet.add_custom_food(conn, "합성 캔음료", 40, 10, 0, 0, 10, 250, liquid=True, piece_g=355)
    a = diet.add_meal(conn, T.isoformat(), "snack", fid, 1, "piece", today=T)
    assert _meal(conn, a)["grams"] == 355 and _meal(conn, a)["unit"] == "ml" and _meal(conn, a)["kcal"] == 142
    b = diet.add_meal(conn, T.isoformat(), "snack", fid, 100, "ml", today=T)
    assert _meal(conn, b)["grams"] == 100 and _meal(conn, b)["kcal"] == 40


def test_personal_food_edit_piece(conn):
    fid = diet.add_custom_food(conn, "합성 떡", 230, 50, 4, 1, 3, 150)
    diet.update_personal_food(conn, fid, "합성 떡", 230, 50, 4, 1, 3, 150, piece_g="25", piece=True)
    assert diet.get_food(conn, fid)["piece_g"] == 25
    diet.update_personal_food(conn, fid, "합성 떡", 230, 50, 4, 1, 3, 150)  # piece를 안 보내면 그대로
    assert diet.get_food(conn, fid)["piece_g"] == 25
    diet.update_personal_food(conn, fid, "합성 떡", 230, 50, 4, 1, 3, 150, piece_g="", piece=True)  # 비우면 모름
    assert diet.get_food(conn, fid)["piece_g"] is None
    with pytest.raises(ValueError):
        diet.update_personal_food(conn, fid, "합성 떡", 230, 50, 4, 1, 3, 150, piece_g="5000", piece=True)


def test_migration_22_keeps_old_meals(tmp_path):
    p = tmp_path / "old.db"
    raw = sqlite3.connect(p)
    for v, sql in enumerate(db.MIGRATIONS[:21], start=1):
        raw.executescript(f"BEGIN; {sql} PRAGMA user_version = {v}; COMMIT;")
    raw.execute("INSERT INTO foods(name_ko, kcal, serving_g, source, source_id, created_at) VALUES ('합성빵', 300, 80, 'custom', 'user:1', 'x')")
    raw.execute("INSERT INTO meals(date, meal, food_id, name, grams, kcal, created_at) VALUES ('2026-12-10', 'lunch', 1, '합성빵', 80, 240, 'x')")
    raw.commit(); raw.close()
    c = db.connect(p)
    try:
        assert db.schema_version(c) == len(db.MIGRATIONS) >= 22
        assert c.execute("SELECT piece_g FROM foods").fetchone()[0] is None
        assert tuple(c.execute("SELECT grams, kcal, unit FROM meals").fetchone()) == (80, 240, "g")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE foods SET piece_g = 0")
    finally:
        c.close()


# ---------- 화면 ----------
def test_web_manual_form_piece(tmp_path):
    c = client(tmp_path)
    today = dt.date.today().isoformat()
    page = c.get("/diet", headers=PC).text
    assert page.count('<option value="piece">개</option>') == 2 and 'name="piece_g"' in page
    r = c.post("/diet/meals", data={"date": today, "meal": "lunch", "food_name": "쌀밥", "amount": "2", "unit": "piece", "piece_g": "100"})
    assert r.status_code == 303 and "error" not in r.headers["location"]
    page = c.get(f"/diet?date={today}", headers=PC).text
    assert "200 g" in page and 'data-piece="100.0"' in page
    r = c.post("/diet/meals", data={"date": today, "meal": "lunch", "food_name": "쌀밥", "amount": "2", "unit": "piece", "piece_g": "-1"})
    assert r.status_code == 400


def test_web_delivery_known_food_with_units(tmp_path):
    calls = []
    c = client(tmp_path, lambda name: calls.append(name) or ANS)
    today = dt.date.today().isoformat()
    conn = db.connect(tmp_path / "w.db")
    try:
        fid = diet.add_custom_food(conn, "합성 호빵", 200, 40, 6, 2, 10, 120)
        for data, grams in (({"unit": "g", "amount": "150"}, 150), ({"unit": "ml", "amount": "50"}, 50),
                            ({"unit": "serving", "amount": "0.5"}, 60), ({"unit": "piece", "amount": "2"}, 90),  # 모름 → 추정 45 g
                            ({"unit": "piece", "amount": "3", "piece_g": "90"}, 270)):
            r = c.post("/diet/delivery", data={"date": today, "meal": "snack", "name": "합성 호빵", **data})
            assert r.status_code == 303 and "error" not in r.headers["location"], data
            row = conn.execute("SELECT grams, kcal FROM meals ORDER BY id DESC LIMIT 1").fetchone()
            assert row[0] == grams and row[1] == pytest.approx(grams * 2), data
        assert calls == [] and diet.get_food(conn, fid)["piece_g"] == 90
        r = c.post("/diet/delivery", data={"date": today, "meal": "snack", "name": "합성 호빵", "unit": "piece", "amount": "1", "piece_g": "abc"})
        assert r.status_code == 303 and "error=" in r.headers["location"]
    finally:
        conn.close()


def test_web_delivery_new_food_confirm_and_save_piece(tmp_path):
    c = client(tmp_path)
    today = dt.date.today().isoformat()
    r = c.post("/diet/delivery", data={"date": today, "meal": "dinner", "name": "찐빵", "amount": "2", "unit": "piece"})
    assert r.status_code == 200 and 'id="d-unit"' in r.text and '<option value="piece" selected>개</option>' in r.text
    form = {"date": today, "meal": "dinner", "name": "합성 찐빵", "asked": "찐빵", "kcal": "200", "carb": "40", "protein": "6",
            "fat": "2", "sugar": "10", "serving_g": "240", "mode": "eaten"}
    r = c.post("/diet/delivery/save", data={**form, "amount": "2", "unit": "piece", "piece_g": "80"})
    assert r.status_code == 303 and "error" not in r.headers["location"]
    conn = db.connect(tmp_path / "w.db")
    try:
        f = diet.find_food(conn, "합성 찐빵")
        assert f["piece_g"] == 80 and f["approx"] == 1
        row = conn.execute("SELECT grams, kcal, unit FROM meals ORDER BY id DESC LIMIT 1").fetchone()
        assert tuple(row) == (160, 320, "g")
        # 양이 틀리면 음식도 저장하지 않는다
        r = c.post("/diet/delivery/save", data={**form, "name": "합성 꽃빵", "amount": "2", "unit": "piece", "piece_g": "0"})
        assert "error=" in r.headers["location"] and diet.find_food(conn, "합성 꽃빵") is None
        # 기존 방식(단위 없이)은 인분 그대로
        r = c.post("/diet/delivery/save", data={**form, "name": "합성 꽃빵", "amount": "1"})
        assert conn.execute("SELECT grams FROM meals ORDER BY id DESC LIMIT 1").fetchone()[0] == 240
    finally:
        conn.close()


def test_web_food_edit_piece(tmp_path):
    c = client(tmp_path)
    conn = db.connect(tmp_path / "w.db")
    try:
        fid = diet.add_custom_food(conn, "합성 쿠키", 480, 60, 6, 24, 30, 30)
    finally:
        conn.close()
    assert 'name="piece_g"' in c.get(f"/diet/foods/{fid}").text
    r = c.post(f"/diet/foods/{fid}", data={"name": "합성 쿠키", "kcal": "480", "serving_g": "30", "piece": "1", "piece_g": "12"})
    assert r.status_code == 303
    conn = db.connect(tmp_path / "w.db")
    try:
        assert diet.get_food(conn, fid)["piece_g"] == 12
    finally:
        conn.close()
    assert c.get("/diet/foods?q=합성 쿠키").json()[0]["piece_g"] == 12


# ---------- 1개 무게 추정 (사용자 요청 2026-12-15: 모르면 Claude가 이름으로 추론) ----------
def test_estimate_piece_sends_only_name_and_remembers(conn):
    fid = diet.add_custom_food(conn, "합성 생선까스", 230, 20, 12, 11, 1, 200)
    sent = []
    assert diet.estimate_piece(conn, fid, runner=lambda name: sent.append(name) or PIECE) == 45
    assert sent == ["합성 생선까스"] and diet.get_food(conn, fid)["piece_g"] == 45
    assert diet.estimate_piece(conn, fid, runner=lambda name: 1 / 0) == 45  # 기억한 값이 있으면 다시 묻지 않음


@pytest.mark.parametrize("answer", ["모름", '{"piece_g": null}', '{"piece_g": 0}', '{"piece_g": 9000}', '{"piece_g": "x"}'])
def test_estimate_piece_bad_answers(conn, answer):
    fid = diet.add_custom_food(conn, "합성 떡꼬치", 230, 50, 4, 1, 3, 150)
    with pytest.raises(diet.LookupFailed):
        diet.estimate_piece(conn, fid, runner=lambda name: answer)
    assert diet.get_food(conn, fid)["piece_g"] is None


def test_parse_lookup_piece():
    d = json.loads(ANS)
    assert diet.parse_lookup(json.dumps({**d, "piece_g": 60}), "찐빵")["piece_g"] == 60
    assert diet.parse_lookup(ANS, "찐빵")["piece_g"] is None
    assert diet.parse_lookup(json.dumps({**d, "piece_g": -3}), "찐빵")["piece_g"] is None


def test_web_manual_piece_unknown_is_estimated(tmp_path):
    sent = []
    c = client(tmp_path, piece=lambda name: sent.append(name) or PIECE)
    today = dt.date.today().isoformat()
    conn = db.connect(tmp_path / "w.db")
    try:
        diet.add_custom_food(conn, "합성 흰살생선까스", 240, 20, 12, 12, 1, 200)
        r = c.post("/diet/meals", data={"date": today, "meal": "snack", "food_name": "합성 흰살생선까스", "amount": "5", "unit": "piece"})
        assert r.status_code == 303 and "note=" in r.headers["location"] and "error" not in r.headers["location"]
        assert sent == ["합성 흰살생선까스"]
        row = conn.execute("SELECT grams, kcal FROM meals ORDER BY id DESC LIMIT 1").fetchone()
        assert tuple(row) == (225, 540)  # 5개 × 45 g, 1인분(200 g)으로 치지 않음
        assert "45 g" in c.get(r.headers["location"], headers=PC).text
        # 다음부터는 기억한 무게, 다시 묻지 않음
        c.post("/diet/meals", data={"date": today, "meal": "snack", "food_name": "합성 흰살생선까스", "amount": "2", "unit": "piece"})
        assert sent == ["합성 흰살생선까스"]
    finally:
        conn.close()


def test_web_manual_piece_estimate_fails_asks_weight(tmp_path):
    c = client(tmp_path, piece=lambda name: "모름")
    today = dt.date.today().isoformat()
    r = c.post("/diet/meals", data={"date": today, "meal": "snack", "food_name": "쌀밥", "amount": "2", "unit": "piece"})
    assert r.status_code == 303 and "error=" in r.headers["location"]
    conn = db.connect(tmp_path / "w.db")
    try:
        assert conn.execute("SELECT count(*) FROM meals").fetchone()[0] == 0  # 1인분으로 몰래 넣지 않음
    finally:
        conn.close()


def test_web_delivery_prefills_found_piece(tmp_path):
    ans = json.dumps({**json.loads(ANS), "piece_g": 70})
    c = client(tmp_path, runner=lambda name: ans)
    today = dt.date.today().isoformat()
    r = c.post("/diet/delivery", data={"date": today, "meal": "dinner", "name": "찐빵", "amount": "3", "unit": "piece"})
    assert r.status_code == 200 and 'value="70' in r.text
    form = {"date": today, "meal": "dinner", "name": "합성 찐빵", "asked": "찐빵", "kcal": "200", "serving_g": "240", "mode": "eaten"}
    r = c.post("/diet/delivery/save", data={**form, "amount": "3", "unit": "piece", "piece_g": ""})  # 비우면 추정(45)
    assert r.status_code == 303 and "note=" in r.headers["location"]
    conn = db.connect(tmp_path / "w.db")
    try:
        assert conn.execute("SELECT grams FROM meals ORDER BY id DESC LIMIT 1").fetchone()[0] == 135
        assert diet.find_food(conn, "합성 찐빵")["piece_g"] == 45
    finally:
        conn.close()


def test_cli_result_wrapped_and_plain(tmp_path, monkeypatch):
    import subprocess
    from aios import claude
    monkeypatch.setattr(claude, "log_usage", lambda *a, **k: None)  # 실제 로그에 쓰지 않게
    cp = lambda out, code=0: subprocess.CompletedProcess([], code, out, "")
    assert diet._cli_result(cp(json.dumps({"type": "result", "result": ANS})), "t") == ANS          # 감싼 JSON
    assert diet._cli_result(cp("```json\n" + ANS + "\n```\n"), "t").startswith("```json")         # 답 글자만
    assert diet.parse_lookup(diet._cli_result(cp(ANS), "t"), "찐빵")["name"] == "합성 찐빵"        # 답 JSON 그대로
    for bad in (cp(""), cp(ANS, 1), cp(json.dumps({"type": "result", "result": "x", "is_error": True}))):
        with pytest.raises(diet.LookupFailed):
            diet._cli_result(bad, "t")
