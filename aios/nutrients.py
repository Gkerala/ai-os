"""영양소 합계: 식단(먹음으로 체크한 식사) + 영양제(먹은 날 기록)를 영양소별로 더하고 1인 기준량과 비교 (사용자 지시 2026-12-10).

- 식단은 meals에 저장된 값(kcal·탄수·단백질·지방·당) + 먹은 음식이 FOOD_MICROS에 있으면 그 비타민·무기질(양 비례, v0.30.0).
  나트륨·칼륨은 영양표(foods.sodium·potassium, 내장 음식 전부 + 값을 넣은 개인 음식)에서도 셈한다(v0.41.0).
  그 밖의 비타민·무기질은 FOOD_MICROS에 없는 음식이면 0으로 셈한다.
- 영양제는 supplement_nutrients의 '1회분(한 번에 먹는 양)에 든 양' × 그날 먹은 횟수(supplement_takes, 하루 최대 1회).
  먹은 기록은 연결 습관을 체크한 날만 생긴다 — 습관에 연결 안 된 영양제는 합계에 들어가지 않는다.
- 습관으로 먹는 음식(예: 우유 300 ml)은 habit_foods/habit_nutrients: 체크한 날 체크 1번 양만큼 더한다.
  수치형 습관 단위가 ml·g이면 기록한 값 ÷ 기준 양 배로 더한다. 열량·탄단지·당은 내장 영양표에서 계산하고,
  비타민·무기질은 FOOD_MICROS(근사)에 있으면 채우며 사용자가 칸에 넣은 값이 우선이다.
- 1인 기준량: 2020 한국인 영양소 섭취기준(성인 30~49세)의 권장섭취량, 없으면 충분섭취량. 근사값.
  열량은 필요추정량, 탄수·지방·당은 그 열량의 60 %·25 %·10 %(diet.targets와 같은 비율). 성별은 프로필, 없으면 남녀 평균.
  상한섭취량(UL)이 있는 영양소는 넘으면 표시한다(대부분 영양제에서 나오므로).
"""
from __future__ import annotations

import datetime as dt
import math
import sqlite3

# key, 이름, 단위, 묶음, 기준량(남), 기준량(여), 상한섭취량
CATALOG: tuple[tuple, ...] = (
    ("kcal", "열량", "kcal", "macro", 2500, 1900, None),
    ("carb", "탄수화물", "g", "macro", None, None, None),
    ("protein", "단백질", "g", "macro", 65, 50, None),
    ("fat", "지방", "g", "macro", None, None, None),
    ("sugar", "당류", "g", "macro", None, None, None),
    ("fiber", "식이섬유", "g", "macro", 30, 20, None),
    ("vit_a", "비타민 A", "μg RAE", "vitamin", 800, 650, 3000),
    ("vit_d", "비타민 D", "μg", "vitamin", 10, 10, 100),
    ("vit_e", "비타민 E", "mg α-TE", "vitamin", 12, 12, 540),
    ("vit_k", "비타민 K", "μg", "vitamin", 75, 65, None),
    ("vit_c", "비타민 C", "mg", "vitamin", 100, 100, 2000),
    ("vit_b1", "비타민 B1(티아민)", "mg", "vitamin", 1.2, 1.1, None),
    ("vit_b2", "비타민 B2(리보플라빈)", "mg", "vitamin", 1.5, 1.2, None),
    ("niacin", "나이아신", "mg NE", "vitamin", 16, 14, 35),
    ("vit_b6", "비타민 B6", "mg", "vitamin", 1.5, 1.4, 100),
    ("folate", "엽산", "μg DFE", "vitamin", 400, 400, 1000),
    ("vit_b12", "비타민 B12", "μg", "vitamin", 2.4, 2.4, None),
    ("pantothenic", "판토텐산", "mg", "vitamin", 5, 5, None),
    ("biotin", "비오틴", "μg", "vitamin", 30, 30, None),
    ("calcium", "칼슘", "mg", "mineral", 800, 700, 2500),
    ("magnesium", "마그네슘", "mg", "mineral", 370, 280, 350),
    ("iron", "철", "mg", "mineral", 10, 14, 45),
    ("zinc", "아연", "mg", "mineral", 10, 8, 35),
    ("copper", "구리", "μg", "mineral", 850, 650, 10000),
    ("selenium", "셀레늄", "μg", "mineral", 60, 60, 400),
    ("iodine", "요오드", "μg", "mineral", 150, 150, 2400),
    ("potassium", "칼륨", "mg", "mineral", 3500, 3500, None),
    ("sodium", "나트륨", "mg", "mineral", 1500, 1500, None),
    ("omega3", "오메가-3(EPA+DHA)", "mg", "other", None, None, None),
    ("lutein", "루테인", "mg", "other", None, None, None),
)
INFO = {r[0]: {"key": r[0], "name": r[1], "unit": r[2], "group": r[3], "m": r[4], "f": r[5], "ul": r[6]} for r in CATALOG}
DIET_KEYS = ("kcal", "carb", "protein", "fat", "sugar")  # 식단(meals)에 있는 값
SUPP_KEYS = tuple(k for k in INFO if k != "kcal")         # 영양제 성분으로 넣을 수 있는 값
ALL_KEYS = tuple(INFO)                                     # 습관 음식은 열량까지
GROUP_KO = {"macro": "열량·다량 영양소", "vitamin": "비타민", "mineral": "무기질", "other": "기타"}
SOURCE = "2020 한국인 영양소 섭취기준, 성인 30~49세 권장·충분섭취량(근사)"
MAX_AMOUNT = 1_000_000


def reference(key: str, sex: str | None = None) -> float | None:
    """1인 기준량. 성별을 모르면 남녀 평균."""
    if key in ("carb", "fat", "sugar"):
        kcal = reference("kcal", sex)
        return round(kcal * {"carb": 0.60, "fat": 0.25, "sugar": 0.10}[key] / (4 if key != "fat" else 9))
    i = INFO[key]
    if i["m"] is None:
        return None
    if sex in ("m", "f"):
        return i[sex]
    return round((i["m"] + i["f"]) / 2, 2)


def profile_sex(conn: sqlite3.Connection) -> str | None:
    try:
        r = conn.execute("SELECT sex FROM diet_profile WHERE id = 1").fetchone()
    except sqlite3.OperationalError:
        return None
    return r[0] if r else None


# ---------- 영양제 성분 ----------

def parse_form(form, keys: tuple[str, ...] = SUPP_KEYS) -> dict[str, float]:
    """폼의 n_<key> 칸 → {key: 양}. 빈칸은 뺀다."""
    out = {}
    for k in keys:
        v = form.get(f"n_{k}")
        if v is None or str(v).strip() == "":
            continue
        try:
            x = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{INFO[k]['name']} 양은 숫자로 넣어 주세요") from None
        if math.isnan(x) or not (0 <= x <= MAX_AMOUNT):
            raise ValueError(f"{INFO[k]['name']} 양은 0~{MAX_AMOUNT:,} 사이로 넣어 주세요")
        if x > 0:
            out[k] = x
    return out


def set_supplement(conn: sqlite3.Connection, sid: int, amounts: dict[str, float]) -> None:
    """영양제 1회분 성분을 통째로 바꾼다(없는 칸은 지움)."""
    bad = [k for k in amounts if k not in SUPP_KEYS]
    if bad:
        raise ValueError(f"없는 영양소: {', '.join(bad)}")
    with conn:
        conn.execute("DELETE FROM supplement_nutrients WHERE supplement_id = ?", (sid,))
        conn.executemany("INSERT INTO supplement_nutrients(supplement_id, nutrient, amount) VALUES (?, ?, ?)",
                         [(sid, k, float(v)) for k, v in amounts.items() if v > 0])


def of_supplement(conn: sqlite3.Connection, sid: int) -> dict[str, float]:
    return {r[0]: r[1] for r in conn.execute("SELECT nutrient, amount FROM supplement_nutrients WHERE supplement_id = ?", (sid,))}


def all_supplement_nutrients(conn: sqlite3.Connection) -> dict[int, dict[str, float]]:
    out: dict[int, dict[str, float]] = {}
    try:
        for r in conn.execute("SELECT supplement_id, nutrient, amount FROM supplement_nutrients"):
            out.setdefault(r[0], {})[r[1]] = r[2]
    except sqlite3.OperationalError:  # 마이그레이션 전
        pass
    return out


# ---------- 습관으로 먹는 음식 ----------

# 100 g(ml)당 비타민·무기질 근사값 — 내장 영양표(foods.csv)에 없는 값. 국가표준식품성분표 흰우유 기준 근사.
FOOD_MICROS: dict[str, dict[str, float]] = {
    "std:milk": {"calcium": 113, "potassium": 150, "sodium": 36, "magnesium": 10, "zinc": 0.4,
                 "vit_a": 55, "vit_b2": 0.16, "vit_b12": 0.4},
    # 브라질너트(말린 것): USDA SR Legacy 12078 근사. 셀레늄은 산지에 따라 몇 배씩 차이 남 (v0.19.0)
    "std:brazil_nut": {"fiber": 7.5, "selenium": 1917, "magnesium": 376, "potassium": 659, "calcium": 160, "iron": 2.43,
                       "zinc": 4.06, "copper": 1743, "sodium": 3, "vit_e": 5.73, "vit_b1": 0.617, "vit_b6": 0.1, "folate": 22},
    # 식단에서도 셈하는 내장 음식 (사용자 요청 2026-12-14, v0.30.0). USDA SR Legacy 근사, 100 g당. 양념·조리법에 따라 다름.
    # 두부는 응고제(간수·황산칼슘)에 따라 칼슘이 몇 배 달라 넣지 않았다.
    "D113-586000000-0001": {"calcium": 136, "iron": 3.57, "magnesium": 87, "potassium": 466, "vit_c": 9.8, "vit_a": 524,  # 시금치나물 ≈ 데친 시금치 11458
                            "vit_k": 493.6, "folate": 146, "fiber": 2.4, "vit_e": 2.08, "vit_b2": 0.236, "vit_b6": 0.242},
    "std:baked_sweet_potato": {"calcium": 38, "iron": 0.69, "magnesium": 27, "potassium": 475, "sodium": 36, "vit_c": 19.6,  # 11508
                               "vit_a": 961, "vit_k": 2.3, "folate": 6, "fiber": 3.3, "vit_b6": 0.286, "vit_e": 0.71},
    "std:boiled_potato": {"calcium": 8, "iron": 0.31, "magnesium": 20, "potassium": 328, "sodium": 5, "vit_c": 7.4,  # 11367
                          "vit_b6": 0.269, "fiber": 1.8, "folate": 9},
    "std:banana": {"calcium": 5, "iron": 0.26, "magnesium": 27, "potassium": 358, "sodium": 1, "vit_c": 8.7, "vit_b6": 0.367,  # 09040
                   "folate": 20, "fiber": 2.6, "vit_k": 0.5},
    "std:apple": {"calcium": 6, "iron": 0.12, "magnesium": 5, "potassium": 107, "sodium": 1, "vit_c": 4.6, "vit_k": 2.2, "fiber": 2.4},  # 09003
    "std:tomato": {"calcium": 10, "iron": 0.27, "magnesium": 11, "potassium": 237, "sodium": 5, "vit_c": 13.7, "vit_a": 42,  # 11529
                   "vit_k": 7.9, "folate": 15, "fiber": 1.2},
    "std:almonds": {"calcium": 269, "iron": 3.71, "magnesium": 270, "potassium": 733, "sodium": 1, "zinc": 3.12, "copper": 1031,  # 12061
                    "vit_e": 25.63, "vit_b2": 1.138, "folate": 44, "fiber": 12.5},
    "std:boiled_egg": {"calcium": 50, "iron": 1.19, "magnesium": 10, "potassium": 126, "sodium": 124, "zinc": 1.05, "vit_a": 149,  # 01129
                       "vit_d": 2.2, "vit_b2": 0.513, "vit_b12": 1.11, "folate": 44, "selenium": 30.8},
    "std:plain_greek_yogurt": {"calcium": 110, "magnesium": 11, "potassium": 141, "sodium": 36, "zinc": 0.52,  # 01256
                               "vit_b2": 0.278, "vit_b12": 0.75},
    "std:chicken_breast_cooked": {"calcium": 15, "iron": 1.04, "magnesium": 29, "potassium": 256, "sodium": 74, "zinc": 1.0,  # 05064
                                  "niacin": 13.7, "vit_b6": 0.6, "selenium": 27.6},
    "std:cooked_brown_rice": {"calcium": 10, "magnesium": 43, "potassium": 43, "fiber": 1.8},     # 20037
    "std:cooked_white_rice": {"calcium": 10, "magnesium": 12, "potassium": 35, "fiber": 0.4},     # 20045
    "std:oats_dry": {"calcium": 54, "iron": 4.72, "magnesium": 177, "potassium": 429, "zinc": 3.97, "fiber": 10.6},  # 20038
    "std:black_coffee": {"magnesium": 3, "potassium": 49, "sodium": 2},                          # 14209
}
# 상한섭취량이 영양제·강화식품에서 온 양에만 해당하는 것(음식으로 먹은 양은 상한 비교에서 뺀다):
# 마그네슘(식품 외), 엽산(합성 엽산), 나이아신(니코틴산), 비타민 A(레티놀 — 채소의 베타카로틴은 아님)
UL_NOT_FOOD = ("magnesium", "folate", "niacin", "vit_a")
VALUE_UNITS = ("ml", "g")  # 수치형 습관이 이 단위면 기록값을 먹은 양으로 본다


MINERAL_KEYS = ("sodium", "potassium")  # 영양표(foods)에도 칸이 있는 무기질 (v0.41.0)


def food_micros(source_id: str | None, sodium=None, potassium=None) -> dict[str, float]:
    """100 g당 비타민·무기질: FOOD_MICROS(근사) + 영양표의 나트륨·칼륨(FOOD_MICROS에 없을 때)."""
    out = dict(FOOD_MICROS.get(source_id or "", {}))
    for n, v in zip(MINERAL_KEYS, (sodium, potassium)):
        if n not in out and v is not None:
            out[n] = float(v)
    return out


def _food_amounts(food: dict, grams: float) -> dict[str, float]:
    k = grams / 100
    out = {n: food[n] * k for n in DIET_KEYS if food.get(n)}
    for n, v in food_micros(food.get("source_id"), food.get("sodium"), food.get("potassium")).items():
        out[n] = v * k
    return out


def set_habit_food(conn: sqlite3.Connection, hid: int, food_name: str, grams, overrides: dict[str, float] | None = None) -> dict:
    """습관 체크 1번에 먹는 음식·양을 정한다. 영양표에 있으면 거기서 계산, 칸에 넣은 값(overrides)이 우선.
    영양표에 없는 이름이면 overrides만 쓴다(그래서 하나는 있어야 함). 반환: 저장한 체크 1번 영양."""
    from . import diet  # 순환 import 피하기
    if not conn.execute("SELECT 1 FROM habits WHERE id = ?", (hid,)).fetchone():
        raise LookupError("습관 없음")
    name = (food_name or "").strip()[:60]
    if not name:
        raise ValueError("먹는 음식 이름을 넣어 주세요")
    try:
        g = float(grams)
    except (TypeError, ValueError):
        raise ValueError("양(g·ml)은 숫자로 넣어 주세요") from None
    if math.isnan(g) or not (0 < g <= 5000):
        raise ValueError("양(g·ml)은 0~5000 사이로 넣어 주세요")
    food = diet.find_food(conn, name)
    amounts = _food_amounts(food, g) if food else {}
    amounts.update(overrides or {})
    amounts = {k: v for k, v in amounts.items() if k in INFO and v > 0}
    if not amounts:
        raise ValueError(f"'{name}'은(는) 영양표에 없어요. 열량이나 성분 칸을 하나 이상 넣어 주세요")
    with conn:
        conn.execute("INSERT INTO habit_foods(habit_id, food_id, name, grams, updated_at) VALUES (?, ?, ?, ?, datetime('now')) "
                     "ON CONFLICT(habit_id) DO UPDATE SET food_id = excluded.food_id, name = excluded.name, grams = excluded.grams, "
                     "updated_at = excluded.updated_at", (hid, food["id"] if food else None, name, g))
        conn.execute("DELETE FROM habit_nutrients WHERE habit_id = ?", (hid,))
        conn.executemany("INSERT INTO habit_nutrients(habit_id, nutrient, amount) VALUES (?, ?, ?)",
                         [(hid, k, v) for k, v in amounts.items()])
    return amounts


def clear_habit_food(conn: sqlite3.Connection, hid: int) -> None:
    with conn:
        conn.execute("DELETE FROM habit_foods WHERE habit_id = ?", (hid,))
        conn.execute("DELETE FROM habit_nutrients WHERE habit_id = ?", (hid,))


def habit_foods(conn: sqlite3.Connection) -> dict[int, dict]:
    """습관 id → {name, grams, from_table, amounts}."""
    out: dict[int, dict] = {}
    try:
        for r in conn.execute("SELECT * FROM habit_foods"):
            out[r["habit_id"]] = {"name": r["name"], "grams": r["grams"], "from_table": r["food_id"] is not None, "amounts": {}}
        for r in conn.execute("SELECT habit_id, nutrient, amount FROM habit_nutrients"):
            if r[0] in out:
                out[r[0]]["amounts"][r[1]] = r[2]
    except sqlite3.OperationalError:  # 마이그레이션 전
        pass
    return out


def _habit_sum(conn, since: str, until: str) -> tuple[dict[str, float], list[dict]]:
    tot: dict[str, float] = {}
    eaten = []
    hf = habit_foods(conn)
    if not hf:
        return tot, eaten
    for r in conn.execute("SELECT h.id, h.title, h.kind, h.unit, l.value, l.done FROM habit_logs l JOIN habits h ON h.id = l.habit_id "
                          "WHERE l.date BETWEEN ? AND ? ORDER BY h.sort, h.id, l.date", (since, until)):
        f = hf.get(r["id"])
        if not f:
            continue
        unit = (r["unit"] or "").strip().lower()
        if r["kind"] == "count" and unit in VALUE_UNITS and r["value"]:
            times = r["value"] / f["grams"]     # 기록한 ml·g만큼
        elif r["done"]:
            times = 1.0
        else:
            continue
        for k, v in f["amounts"].items():
            tot[k] = tot.get(k, 0.0) + v * times
        e = next((x for x in eaten if x["id"] == r["id"]), None)
        if not e:
            e = {"id": r["id"], "name": r["title"], "food": f["name"], "grams": 0.0}
            eaten.append(e)
        e["grams"] += f["grams"] * times
    return tot, eaten


# ---------- 하루 합계 ----------

def _diet_sum(conn, since: str, until: str) -> dict[str, float]:
    r = conn.execute("SELECT " + ", ".join(f"coalesce(sum({k}), 0)" for k in DIET_KEYS) +
                     " FROM meals WHERE date BETWEEN ? AND ? AND eaten = 1", (since, until)).fetchone()
    out = {k: float(r[i]) for i, k in enumerate(DIET_KEYS)}
    # 비타민·무기질: 먹은 식사의 음식이 FOOD_MICROS에 있거나 영양표에 나트륨·칼륨이 있으면 양(g·ml)만큼
    has_min = "sodium" in {r[1] for r in conn.execute("PRAGMA table_info(foods)")}
    cols = "f.sodium, f.potassium" if has_min else "NULL, NULL"
    for src, na, k, grams in conn.execute(f"SELECT f.source_id, {cols}, sum(m.grams) FROM meals m JOIN foods f ON f.id = m.food_id "
                                          "WHERE m.date BETWEEN ? AND ? AND m.eaten = 1 GROUP BY f.id", (since, until)):
        for n, v in food_micros(src, na, k).items():
            out[n] = out.get(n, 0.0) + v * grams / 100
    return out


def _supp_sum(conn, since: str, until: str) -> tuple[dict[str, float], list[dict]]:
    """기간 안에 먹은 영양제 성분 합과, 영양제별 먹은 횟수(성분 유무 포함)."""
    tot: dict[str, float] = {}
    taken = []
    try:
        rows = conn.execute("SELECT s.id, s.name, count(t.date) AS n FROM supplement_takes t JOIN supplements s ON s.id = t.supplement_id "
                            "WHERE t.date BETWEEN ? AND ? GROUP BY s.id ORDER BY s.sort, s.id", (since, until)).fetchall()
    except sqlite3.OperationalError:
        return tot, taken
    nut = all_supplement_nutrients(conn)
    for sid, name, n in rows:
        amounts = nut.get(sid, {})
        taken.append({"id": sid, "name": name, "times": n, "has_nutrients": bool(amounts)})
        for k, v in amounts.items():
            tot[k] = tot.get(k, 0.0) + v * n
    return tot, taken


def _missed_sum(conn, since: str, until: str) -> tuple[dict[str, float], dict[str, float], list[dict]]:
    """먹기로 한 것 중 안 먹은 양 (v0.20.0, 사용자 지시: 안 먹었으면 그 영양소량을 빨간색으로).
    - 습관 음식: 보관 안 한 습관이 그날 하는 날이면 체크 1번 양(수치형 ml·g는 목표량, 없으면 1번 양)을 먹기로 한 것으로 본다.
      기록한 만큼 빼고 남은 게 안 먹은 양.
    - 영양제(성분 있는 것만): 연결 습관이 그날 하는 날이면, 연결 습관이 없으면 매일 1회분. 그날 먹은 기록이 없으면 안 먹은 양.
    - 만든 날 전은 세지 않는다. 반환: (습관 쪽 합, 영양제 쪽 합, 항목별 [{kind, id, name, days}])."""
    from . import habits as hb  # 순환 import 피하기
    d0, d1 = dt.date.fromisoformat(since), dt.date.fromisoformat(until)
    dates = [d0 + dt.timedelta(days=k) for k in range((d1 - d0).days + 1)]
    mh: dict[str, float] = {}
    ms: dict[str, float] = {}
    items: list[dict] = []

    def add(tot, amounts, times):
        for k, v in amounts.items():
            tot[k] = tot.get(k, 0.0) + v * times

    hlist = {h["id"]: h for h in hb.all_habits(conn)}  # 보관한 습관은 빠짐
    hf = habit_foods(conn)
    for hid, f in hf.items():
        h = hlist.get(hid)
        if not h or not f["grams"]:
            continue
        unit = (h.get("unit") or "").strip().lower()
        by_value = h["kind"] == "count" and unit in VALUE_UNITS
        plan = (h["target"] / f["grams"]) if by_value and h.get("target") else 1.0
        logs = {r["date"]: r for r in conn.execute("SELECT date, value, done FROM habit_logs WHERE habit_id = ? AND date BETWEEN ? AND ?",
                                                    (hid, since, until))}
        miss_days = 0
        for d in dates:
            if d.isoformat() < h["created_at"][:10] or not hb.due_on(h, d):
                continue
            lg = logs.get(d.isoformat())
            got = ((lg["value"] or 0) / f["grams"] if by_value else (1.0 if lg["done"] else 0.0)) if lg else 0.0
            left = max(0.0, plan - got)
            if left > 0:
                add(mh, f["amounts"], left)
                miss_days += 1
        if miss_days:
            items.append({"kind": "habit", "id": hid, "name": f["name"], "days": miss_days})
    try:
        supps = [dict(r) for r in conn.execute("SELECT id, name, habit_id, remaining, created_at FROM supplements ORDER BY sort, id")]
        taken = {(r[0], r[1]) for r in conn.execute("SELECT supplement_id, date FROM supplement_takes WHERE date BETWEEN ? AND ?",
                                                     (since, until))}
    except sqlite3.OperationalError:
        supps, taken = [], set()
    nut = all_supplement_nutrients(conn)
    for s in supps:
        amounts = nut.get(s["id"])
        if not amounts:
            continue
        h = hlist.get(s["habit_id"]) if s["habit_id"] else None
        if s["habit_id"] and not h:      # 연결 습관을 보관했으면 먹기로 한 게 아님
            continue
        miss_days = 0
        for d in dates:
            if d.isoformat() < s["created_at"][:10] or (h and not hb.due_on(h, d)):
                continue
            if (s["id"], d.isoformat()) not in taken:
                add(ms, amounts, 1.0)
                miss_days += 1
        if miss_days:
            items.append({"kind": "supp", "id": s["id"], "name": s["name"], "days": miss_days,
                          "empty": s["remaining"] is not None and s["remaining"] <= 0, "no_habit": not s["habit_id"]})  # empty: 체크해도 먹은 기록이 안 생김
    return mh, ms, items


def intake(conn: sqlite3.Connection, day: str, days: int = 1, sex: str | None = None) -> dict:
    """day로 끝나는 days일 동안의 영양소 섭취. days > 1이면 하루 평균.
    rows: 값이 하나라도 있거나 식단 기본 영양소인 것만, 목록 순서대로.
    각 줄: diet·supp·total(하루 기준), ref(1인 기준량), pct(기준 대비 %), over_ul(상한 넘음)."""
    end = dt.date.fromisoformat(day)
    since = (end - dt.timedelta(days=days - 1)).isoformat()
    d = _diet_sum(conn, since, day)
    s, taken = _supp_sum(conn, since, day)
    h, habit_eaten = _habit_sum(conn, since, day)
    mh, ms, missed = _missed_sum(conn, since, day)
    rows, all_rows = [], []
    for k, i in INFO.items():
        dv, hv, sv = d.get(k, 0.0) / days, h.get(k, 0.0) / days, s.get(k, 0.0) / days
        mhv, msv = mh.get(k, 0.0) / days, ms.get(k, 0.0) / days
        tot = dv + hv + sv
        ref = reference(k, sex)
        full = tot + mhv + msv  # 먹기로 한 걸 다 먹었으면
        ul_amt = sv if k in UL_NOT_FOOD else tot
        row = {**i, "diet": dv if (k in DIET_KEYS or dv) else None, "habit": hv or None, "supp": sv or None, "total": tot, "ref": ref,
               "pct": round(100 * tot / ref) if ref else None,
               "over_ul": bool(i["ul"] and ul_amt > i["ul"]),
               "miss_habit": mhv or None, "miss_supp": msv or None, "miss": (mhv + msv) or None, "full": full,
               "pct_full": round(100 * full / ref) if ref and (mhv or msv) and round(100 * full / ref) != round(100 * tot / ref) else None}
        all_rows.append(row)
        if k in DIET_KEYS or dv or sv or hv or mhv or msv:
            rows.append(row)

    def grouped(rs_all):
        out = []
        for g, name in GROUP_KO.items():
            rs = [r for r in rs_all if r["group"] == g]
            if rs:
                out.append({"key": g, "name": name, "rows": rs})
        return out
    groups = grouped(rows)
    # 자세히 보기(v0.19.0): 목록의 모든 영양소 — 아무 데서도 안 들어온 것도 0으로 보여 빈 곳이 보이게
    return {"day": day, "days": days, "since": since, "groups": groups, "all_groups": grouped(all_rows),
            "basic": [r for r in all_rows if r["group"] == "macro"],
            "micro_count": sum(1 for r in rows if r["group"] != "macro" and r["total"]),
            "taken": taken, "habit_eaten": habit_eaten, "missed": missed,
            "missing": [t["name"] for t in taken if not t["has_nutrients"]], "sex": sex, "source": SOURCE}


def fmt(v: float | None) -> str:
    """표에 쓰는 숫자: 큰 값은 정수, 작은 값은 유효숫자 2~3자리."""
    if v is None:
        return "–"
    a = abs(v)
    if a >= 100:
        return f"{v:,.0f}"
    if a >= 10:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{v:.2f}".rstrip("0").rstrip(".") or "0"
