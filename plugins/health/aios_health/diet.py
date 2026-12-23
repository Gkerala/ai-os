"""식단 (PRD v2 F26~F29 + 사용자 지시 2026-12-10): 오늘의 식단 계획·체크, 수동 입력, 사진 분석, 체중.

- 영양표: `nutrition/foods.csv`(이 패키지 안)(공공 데이터 USDA FNDDS·식약처 음식 DB에서 정리한 값 + 일반 표준값 근사).
  외부 API는 부르지 않는다. 사용자가 직접 넣은 음식은 source='custom', source_id='user:*'.
- 식사: eaten=0은 계획, 1은 먹음. 오늘 합계·목표 대비는 먹은 것만 센다.
- 권장량: 저장하지 않고 프로필에서 매번 계산(Mifflin-St Jeor, 체지방률이 있으면 Katch-McArdle). kcal_override가 있으면 그 kcal을 쓴다.
- 건강 데이터는 이 DB에만 둔다. 사진 분석만 예외(CLAUDE.md 2절, 사용자 승인 2026-12-10):
  음식 사진 한 장만 `claude -p`로 보내 음식 이름·양을 추정하고(영양표에 없는 음식은 100 g당 영양 추정값도 — 확인 뒤
  개인 영양표 user:ai:*에 저장, 사용자 요청 2026-12-15), 사진은 메모리에서만 쓰고 저장하지 않는다.
  체중·프로필·식사 기록은 함께 보내지 않는다. 영양은 내장 영양표로 계산한다.
- 1개 무게 추정(사용자 요청 2026-12-15): '개'로 넣는데 1개 무게를 모르면 음식 이름 한 줄만 `claude -p`(웹 검색만)로 보내 추정하고
  그 음식에 기억한다. 개수·양·끼니·체중·프로필은 보내지 않는다.
"""
from __future__ import annotations

import base64
import csv
import datetime as dt
import json
import math
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from . import habits
from aios.proc import NO_WINDOW

FOODS_CSV = Path(__file__).parent / "nutrition" / "foods.csv"  # data/는 .gitignore라 다른 이름
MINERALS_CSV = Path(__file__).parent / "nutrition" / "food_minerals.csv"  # 내장 음식 나트륨·칼륨 (100 g당 mg, 근사, v0.41.0)
MEALS = ("breakfast", "lunch", "dinner", "snack")
MEAL_KO = {"breakfast": "아침", "lunch": "점심", "dinner": "저녁", "snack": "간식"}
ACTIVITY = {1: 1.2, 2: 1.375, 3: 1.55, 4: 1.725, 5: 1.9}
ACTIVITY_KO = {1: "거의 안 움직임", 2: "가벼운 활동(주 1~3회)", 3: "보통(주 3~5회)", 4: "많이(주 6~7회)", 5: "아주 많이(운동선수·육체노동)"}
GOAL_KO = {"lose": "감량", "keep": "유지", "gain": "증량"}
NUTRIENTS = ("kcal", "carb", "protein", "fat", "sugar")
PHOTO_MAX_BYTES = 8 * 1024 * 1024
PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
EDIT_DAYS = 30  # 식사·체중은 지난 30일까지 넣고 고친다


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def parse_date(s: str | None, today: dt.date | None = None) -> dt.date:
    t = today or dt.date.today()
    if not s:
        return t
    try:
        d = dt.date.fromisoformat(s)
    except ValueError:
        raise ValueError("날짜는 YYYY-MM-DD") from None
    if not (2000 <= d.year <= 2100):
        raise ValueError("날짜는 2000~2100년")
    return d


def _check_window(d: dt.date, today: dt.date | None = None) -> None:
    t = today or dt.date.today()
    if d > t + dt.timedelta(days=7):  # 계획은 일주일 앞까지
        raise ValueError("일주일 뒤까지만 넣을 수 있어요")
    if d < t - dt.timedelta(days=365):
        raise ValueError("1년 전까지만 넣을 수 있어요")


def _num(v, what: str, lo: float, hi: float, required: bool = True) -> float | None:
    if v is None or str(v).strip() == "":
        if required:
            raise ValueError(f"{what}을(를) 넣어 주세요")
        return None
    try:
        x = float(str(v).replace(",", "."))
    except ValueError:
        raise ValueError(f"{what}은(는) 숫자로") from None
    if not (lo <= x <= hi):
        raise ValueError(f"{what}은(는) {lo:g}~{hi:g} 사이로")
    return x


# ---------- 영양표 ----------
_seeded: set[str] = set()


# 마시는 음식(단위 ml) 알아보기 — 이름에 이 낱말이 있으면 액체. 국·찌개는 g 그대로(건더기가 있어 무게로 잰다).
LIQUID_WORDS = ("우유", "두유", "주스", "쥬스", "음료", "커피", "아메리카노", "라떼", "카푸치노", "콜라", "사이다", "탄산",
                "에이드", "스무디", "쉐이크", "셰이크", "맥주", "소주", "와인", "막걸리", "하이볼", "식혜", "수정과", "녹차",
                "홍차", "밀크티", "보리차", "야쿠르트", "요구르트", "생수", "이온음료", "프로틴 음료", "단백질 음료",
                "milk", "juice", "coffee", "latte", "soda", "cola", "beer", "wine", "smoothie", "shake", "drink", "tea")
LIQUID_NOT = ("믹스", "가루", "파우더", "분말", "아이스크림", "케이크", "빵", "식빵", "푸딩", "초콜릿", "ice cream", "cake",
              "bread", "pudding", "chocolate", "powder", "mix")


def is_liquid(name: str, name_en: str = "") -> bool:
    s = f"{name or ''} {name_en or ''}".lower()
    return any(w in s for w in LIQUID_WORDS) and not any(w in s for w in LIQUID_NOT)


def ensure_foods(conn: sqlite3.Connection, path: Path = FOODS_CSV) -> int:
    """CSV를 foods에 넣는다. 다시 넣어도 중복 없음(source+source_id), 값이 바뀌면 고친다. 프로세스당 DB마다 한 번."""
    key = str(conn.execute("PRAGMA database_list").fetchone()[2]) + str(path)
    if key in _seeded:
        return 0
    now = _now()
    with path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    with conn:
        for r in rows:
            conn.execute(
                "INSERT INTO foods(name_ko, name_en, aliases, kcal, carb, protein, fat, sugar, serving_g, source, source_id, approx, liquid, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(source, source_id) DO UPDATE SET "
                "name_ko = excluded.name_ko, name_en = excluded.name_en, aliases = excluded.aliases, kcal = excluded.kcal, "
                "carb = excluded.carb, protein = excluded.protein, fat = excluded.fat, sugar = excluded.sugar, "
                "serving_g = excluded.serving_g, approx = excluded.approx, liquid = excluded.liquid",
                (r["name_ko"], r["name_en"], r["aliases"], float(r["kcal"]), float(r["carb"]), float(r["protein"]),
                 float(r["fat"]), float(r["sugar"]), float(r["serving_g"]), r["source"], r["source_id"], int(r["approx"]),
                 int(is_liquid(r["name_ko"], r["name_en"])), now))
        _seed_minerals(conn)
    _seeded.add(key)
    return len(rows)


def _seed_minerals(conn: sqlite3.Connection, path: Path = MINERALS_CSV) -> None:
    """내장 음식의 나트륨·칼륨을 채운다(source_id로 맞춤). 개인 음식(user:*)은 건드리지 않는다."""
    if not path.exists() or "sodium" not in {r[1] for r in conn.execute("PRAGMA table_info(foods)")}:
        return
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if not r["source_id"].startswith("user:"):
                conn.execute("UPDATE foods SET sodium = ?, potassium = ? WHERE source_id = ?",
                             (float(r["sodium"]), float(r["potassium"]), r["source_id"]))


def _mineral(v, what: str) -> float | None:
    """나트륨·칼륨 100 g당 mg. 비우면 모름(None)."""
    return _num(v, what, 0, 40000, False)


def _squash(s: str) -> str:
    return re.sub(r"[\s·_\-]+", "", (s or "").lower())


def all_foods(conn: sqlite3.Connection) -> list[dict]:
    ensure_foods(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM foods ORDER BY name_ko")]


def search(conn: sqlite3.Connection, q: str, limit: int = 20) -> list[dict]:
    """한글·영어 이름, 별칭에서 찾는다(띄어쓰기 무시). 같음 > 앞이 같음 > 포함 순."""
    qq = _squash(q)
    if not qq:
        return []
    scored = []
    for f in all_foods(conn):
        names = [_squash(f["name_ko"]), _squash(f["name_en"] or "")] + [_squash(a) for a in (f["aliases"] or "").split()]
        if qq in names:
            s = 0
        elif any(n.startswith(qq) for n in names if n):
            s = 1
        elif any(qq in n for n in names if n):
            s = 2
        else:
            continue
        scored.append((s, len(f["name_ko"]), f))
    return [f for _, _, f in sorted(scored, key=lambda x: (x[0], x[1]))][:limit]


def find_food(conn: sqlite3.Connection, name: str) -> dict | None:
    """정확히 같은 이름(띄어쓰기 무시)이 있으면 그것, 아니면 None."""
    hits = search(conn, name, 1)
    if hits and _squash(name) in (_squash(hits[0]["name_ko"]), _squash(hits[0]["name_en"] or "")):
        return hits[0]
    hits = [f for f in search(conn, name, 5) if _squash(name) in [_squash(a) for a in (f["aliases"] or "").split()]]
    return hits[0] if hits else None


def get_food(conn: sqlite3.Connection, fid: int) -> dict | None:
    ensure_foods(conn)
    r = conn.execute("SELECT * FROM foods WHERE id = ?", (fid,)).fetchone()
    return dict(r) if r else None


def add_custom_food(conn: sqlite3.Connection, name: str, kcal, carb, protein, fat, sugar=None, serving_g=None,
                    liquid: bool | None = None, sodium=None, potassium=None, piece_g=None) -> int:
    """영양표에 없는 음식을 100 g당 값으로 직접 넣는다. liquid=None이면 이름으로 정한다. piece_g = 1개 무게(선택)."""
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise ValueError("음식 이름은 1~60자")
    vals = (_num(kcal, "칼로리", 0, 1000), _num(carb, "탄수화물", 0, 100, False) or 0, _num(protein, "단백질", 0, 100, False) or 0,
            _num(fat, "지방", 0, 100, False) or 0, _num(sugar, "당", 0, 100, False) or 0, _num(serving_g, "1인분", 1, 3000, False) or 100)
    na, k = _mineral(sodium, "나트륨"), _mineral(potassium, "칼륨")
    pg = _num(piece_g, "1개 무게", 1, 3000, False)
    n = conn.execute("SELECT coalesce(max(id), 0) + 1 FROM foods").fetchone()[0]
    with conn:
        cur = conn.execute("INSERT INTO foods(name_ko, name_en, aliases, kcal, carb, protein, fat, sugar, serving_g, source, source_id, approx, liquid, created_at) "
                           "VALUES (?, NULL, '', ?, ?, ?, ?, ?, ?, 'custom', ?, 0, ?, ?)",
                           (name, *vals, f"user:{n}", int(is_liquid(name) if liquid is None else bool(liquid)), _now()))
        if na is not None or k is not None:
            conn.execute("UPDATE foods SET sodium = ?, potassium = ? WHERE id = ?", (na, k, cur.lastrowid))
        if pg is not None:
            conn.execute("UPDATE foods SET piece_g = ? WHERE id = ?", (pg, cur.lastrowid))
    return cur.lastrowid


def is_personal(food: dict | None) -> bool:
    """사용자가 넣은 음식(직접 추가·배달음식 찾기)만 고칠 수 있다. 내장 영양표는 CSV가 원본이라 고치지 않는다."""
    return bool(food) and food["source"] == "custom" and str(food["source_id"]).startswith("user:")


def update_personal_food(conn: sqlite3.Connection, fid: int, name: str, kcal, carb, protein, fat, sugar=None, serving_g=None,
                         liquid: bool | None = None, sodium=None, potassium=None, minerals: bool = False,
                         piece_g=None, piece: bool = False) -> int:
    """개인 음식 값을 고치고, 그 음식을 쓴 식사 기록의 이름·영양을 다시 계산한다. 반환: 다시 계산한 식사 수.
    minerals=True면 나트륨·칼륨도 받은 값으로 바꾼다(비우면 모름). piece=True면 1개 무게도(비우면 모름 → 1인분으로 계산).
    고치기 화면이 보낸다. 이미 넣은 식사의 양(g·ml)은 그대로다."""
    f = get_food(conn, fid)
    if not f:
        raise LookupError("음식 없음")
    if not is_personal(f):
        raise ValueError("내장 영양표 음식은 고칠 수 없어요")
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise ValueError("음식 이름은 1~60자")
    other = find_food(conn, name)
    if other and other["id"] != fid:
        raise ValueError(f"'{name[:30]}'은(는) 이미 영양표에 있어요")
    vals = {"kcal": _num(kcal, "칼로리", 0, 1000), "carb": _num(carb, "탄수화물", 0, 100, False) or 0,
            "protein": _num(protein, "단백질", 0, 100, False) or 0, "fat": _num(fat, "지방", 0, 100, False) or 0,
            "sugar": _num(sugar, "당", 0, 100, False) or 0, "serving_g": _num(serving_g, "1인분", 1, 3000, False) or 100}
    na, k = (_mineral(sodium, "나트륨"), _mineral(potassium, "칼륨")) if minerals else (None, None)
    pg = _num(piece_g, "1개 무게", 1, 3000, False) if piece else None
    rows = conn.execute("SELECT id, grams FROM meals WHERE food_id = ?", (fid,)).fetchall()
    with conn:
        if minerals:
            conn.execute("UPDATE foods SET sodium = ?, potassium = ? WHERE id = ?", (na, k, fid))
        if piece:
            conn.execute("UPDATE foods SET piece_g = ? WHERE id = ?", (pg, fid))
        conn.execute("UPDATE foods SET name_ko = ?, kcal = ?, carb = ?, protein = ?, fat = ?, sugar = ?, serving_g = ? WHERE id = ?",
                     (name, vals["kcal"], vals["carb"], vals["protein"], vals["fat"], vals["sugar"], vals["serving_g"], fid))
        if liquid is not None:  # 마시는 것 표시를 바꾸면 그 음식을 쓴 식사의 단위 표시도 함께(양은 그대로)
            conn.execute("UPDATE foods SET liquid = ? WHERE id = ?", (int(bool(liquid)), fid))
            conn.execute("UPDATE meals SET unit = ? WHERE food_id = ?", ("ml" if liquid else "g", fid))
        for r in rows:
            n = nutrition(vals, r["grams"])
            conn.execute("UPDATE meals SET name = ?, kcal = ?, carb = ?, protein = ?, fat = ?, sugar = ? WHERE id = ?",
                         (name, n["kcal"], n["carb"], n["protein"], n["fat"], n["sugar"], r["id"]))
    return len(rows)


def personal_foods(conn: sqlite3.Connection) -> list[dict]:
    ensure_foods(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM foods WHERE source = 'custom' AND source_id LIKE 'user:%' ORDER BY name_ko")]


UNITS = ("serving", "g", "ml", "piece")
UNIT_KO = {"serving": "인분", "g": "g", "ml": "ml", "piece": "개"}


def piece_weight(food: dict) -> tuple[float, bool]:
    """1개 무게(g·ml)와 그것이 음식에 적힌 값인지. 모르면 1개 = 1인분 무게로 본다."""
    pg = food.get("piece_g")
    if pg:
        return float(pg), True
    return float(food.get("serving_g") or 100), False


def to_grams(food: dict, amount, unit: str, piece_g=None) -> float:
    """양 → g. 인분은 serving_g, 개는 1개 무게(piece_g 인자 > 음식의 piece_g > 1인분 무게)를 곱한다."""
    a = _num(amount, "양", 0.01, 5000)
    if unit == "serving":
        g = a * (food["serving_g"] or 100)
    elif unit in ("g", "ml"):
        g = a  # 액체는 1 ml ≈ 1 g로 계산(영양표가 100 g당이라)
    elif unit == "piece":
        pg = _num(piece_g, "1개 무게", 1, 3000, False)
        g = a * (pg if pg is not None else piece_weight(food)[0])
    else:
        raise ValueError("단위는 인분·g·ml·개")
    if g > 5000:
        raise ValueError("한 번에 5 kg까지")
    return round(g, 1)


def set_piece_weight(conn: sqlite3.Connection, fid: int, piece_g) -> float | None:
    """음식의 1개 무게를 기억한다(내장 음식도 — CSV를 다시 넣어도 이 칸은 건드리지 않는다). 빈 값이면 그대로."""
    pg = _num(piece_g, "1개 무게", 1, 3000, False)
    if pg is not None:
        with conn:
            conn.execute("UPDATE foods SET piece_g = ? WHERE id = ?", (pg, fid))
    return pg


def nutrition(food: dict, grams: float) -> dict:
    k = grams / 100
    return {n: round((food[n] or 0) * k, 1) for n in NUTRIENTS}


# ---------- 식사 ----------
def add_meal(conn: sqlite3.Connection, day: str | None, meal: str, food_id: int, amount, unit: str = "g",
             eaten: bool = True, via: str = "manual", today: dt.date | None = None, piece_g=None) -> int:
    """unit: serving(인분)·g·ml·piece(개). '개'로 넣으며 piece_g(1개 무게)를 주면 그 음식에 기억한다."""
    d = parse_date(day, today)
    _check_window(d, today)
    if meal not in MEALS:
        raise ValueError("끼니는 아침·점심·저녁·간식")
    if via not in ("manual", "plan", "photo"):
        raise ValueError("없는 입력 방식")
    food = get_food(conn, int(food_id))
    if not food:
        raise LookupError("영양표에 없는 음식")
    g = to_grams(food, amount, unit, piece_g if unit == "piece" else None)
    if unit == "piece":
        set_piece_weight(conn, food["id"], piece_g)
    n = nutrition(food, g)
    unit = "ml" if (food.get("liquid") or unit == "ml") else "g"  # 마시는 음식은 g·인분으로 넣어도 ml로 표시
    with conn:
        cur = conn.execute("INSERT INTO meals(date, meal, food_id, name, grams, unit, kcal, carb, protein, fat, sugar, eaten, via, created_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (d.isoformat(), meal, food["id"], food["name_ko"], g, unit,
                            n["kcal"], n["carb"], n["protein"], n["fat"], n["sugar"], int(bool(eaten)), via, _now()))
    sync_habits(conn, d.isoformat())
    return cur.lastrowid


def _meal_date(conn, mid: int) -> str:
    r = conn.execute("SELECT date FROM meals WHERE id = ?", (mid,)).fetchone()
    if not r:
        raise LookupError("식사 기록 없음")
    return r[0]


def set_eaten(conn: sqlite3.Connection, mid: int, eaten: bool | None = None) -> bool:
    """체크/해제. eaten=None이면 뒤집기. 반환: 바뀐 뒤 값."""
    d = _meal_date(conn, mid)
    with conn:
        if eaten is None:
            conn.execute("UPDATE meals SET eaten = 1 - eaten WHERE id = ?", (mid,))
        else:
            conn.execute("UPDATE meals SET eaten = ? WHERE id = ?", (int(eaten), mid))
    sync_habits(conn, d)
    return bool(conn.execute("SELECT eaten FROM meals WHERE id = ?", (mid,)).fetchone()[0])


def check_meal_slot(conn: sqlite3.Connection, day: str, meal: str) -> int:
    """그 끼니의 계획을 모두 먹음으로."""
    if meal not in MEALS:
        raise ValueError("끼니는 아침·점심·저녁·간식")
    with conn:
        cur = conn.execute("UPDATE meals SET eaten = 1 WHERE date = ? AND meal = ? AND eaten = 0", (day, meal))
    sync_habits(conn, day)
    return cur.rowcount


def update_grams(conn: sqlite3.Connection, mid: int, grams) -> None:
    """양을 고치면 영양을 영양표로 다시 계산(음식이 지워졌으면 저장된 값 비례)."""
    g = _num(grams, "양(g·ml)", 0.1, 5000)
    r = conn.execute("SELECT * FROM meals WHERE id = ?", (mid,)).fetchone()
    if not r:
        raise LookupError("식사 기록 없음")
    food = get_food(conn, r["food_id"]) if r["food_id"] else None
    if food:
        n = nutrition(food, g)
    else:
        k = g / r["grams"]
        n = {x: round((r[x] or 0) * k, 1) for x in NUTRIENTS}
    with conn:
        conn.execute("UPDATE meals SET grams = ?, kcal = ?, carb = ?, protein = ?, fat = ?, sugar = ? WHERE id = ?",
                     (g, n["kcal"], n["carb"], n["protein"], n["fat"], n["sugar"], mid))


def delete_meal(conn: sqlite3.Connection, mid: int) -> None:
    d = _meal_date(conn, mid)
    with conn:
        conn.execute("DELETE FROM meals WHERE id = ?", (mid,))
    sync_habits(conn, d)


def copy_day(conn: sqlite3.Connection, src: str, dst: str, today: dt.date | None = None) -> int:
    """그날 식단을 다른 날 계획으로 복사(먹음 표시는 지운다)."""
    d = parse_date(dst, today)
    _check_window(d, today)
    rows = conn.execute("SELECT * FROM meals WHERE date = ? ORDER BY id", (src,)).fetchall()
    with conn:
        for r in rows:
            conn.execute("INSERT INTO meals(date, meal, food_id, name, grams, unit, kcal, carb, protein, fat, sugar, eaten, via, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'plan', ?)",
                         (d.isoformat(), r["meal"], r["food_id"], r["name"], r["grams"], r["unit"], r["kcal"], r["carb"], r["protein"],
                          r["fat"], r["sugar"], _now()))
    return len(rows)


def day_meals(conn: sqlite3.Connection, day: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {m: [] for m in MEALS}
    for r in conn.execute("SELECT m.*, f.source_id AS food_src FROM meals m LEFT JOIN foods f ON f.id = m.food_id "
                          "WHERE m.date = ? ORDER BY m.id", (day,)):
        x = dict(r)
        x["personal"] = is_personal({"source": "custom", "source_id": x.pop("food_src") or ""})
        out[r["meal"]].append(x)
    return out


def day_totals(conn: sqlite3.Connection, day: str) -> dict:
    """먹은 것 합계 + 계획(아직 안 먹은 것) 합계 + 먹은 끼니 수."""
    eaten = conn.execute("SELECT coalesce(sum(kcal),0), coalesce(sum(carb),0), coalesce(sum(protein),0), coalesce(sum(fat),0), "
                         "coalesce(sum(sugar),0), count(*), count(DISTINCT meal) FROM meals WHERE date = ? AND eaten = 1", (day,)).fetchone()
    plan = conn.execute("SELECT coalesce(sum(kcal),0), count(*) FROM meals WHERE date = ? AND eaten = 0", (day,)).fetchone()
    t = {n: round(eaten[i], 1) for i, n in enumerate(NUTRIENTS)}
    t.update(items=eaten[5], slots=eaten[6], plan_kcal=round(plan[0], 1), plan_items=plan[1])
    return t


def history(conn: sqlite3.Connection, days: int = 30, today: dt.date | None = None) -> list[dict]:
    """지난 기록: 날짜별 먹은 합계와 끼니별 음식 이름(최근 먼저). 기록 없는 날은 뺀다."""
    t = today or dt.date.today()
    since = (t - dt.timedelta(days=days - 1)).isoformat()
    out = []
    for r in conn.execute("SELECT date FROM meals WHERE date BETWEEN ? AND ? GROUP BY date ORDER BY date DESC", (since, t.isoformat())):
        meals = day_meals(conn, r[0])
        out.append({"date": r[0], "totals": day_totals(conn, r[0]),
                    "names": {m: [x["name"] for x in v if x["eaten"]] for m, v in meals.items()}})
    return out


WEEKDAY_KO = "월화수목금토일"


def _axis(top: float) -> tuple[int, list[int]]:
    """0부터 시작하는 세로축: 가장 큰 값을 덮는 깔끔한 끝값과 눈금."""
    step = next((s for s in (100, 250, 500, 1000, 2500, 5000) if top <= s * 4), 10000)
    n = max(1, math.ceil(top / step))
    return step * n, [step * k for k in range(n + 1)]


def week(conn: sqlite3.Connection, day: dt.date, today: dt.date | None = None) -> dict:
    """day가 든 주(월~일)의 날짜별 먹은 합계, 지금 목표, 하루 평균. 계획은 안 센다.
    평균은 기록이 있는 지난 날만으로 낸다: 기록 없는 날은 0이 아니라 모름이고, 오늘은 아직 끝나지 않았다."""
    t = today or dt.date.today()
    mon = day - dt.timedelta(days=day.weekday())
    dates = [mon + dt.timedelta(days=k) for k in range(7)]
    got = {r[0]: r for r in conn.execute(
        "SELECT date, sum(kcal), sum(carb), sum(protein), sum(fat), sum(sugar), count(DISTINCT meal) FROM meals "
        "WHERE eaten = 1 AND date BETWEEN ? AND ? GROUP BY date", (dates[0].isoformat(), dates[-1].isoformat()))}
    tg = targets(get_profile(conn), current_weight(conn), t)
    goal = tg["kcal"] if tg else None
    days = []
    for d in dates:
        r = got.get(d.isoformat())
        x = {"date": d.isoformat(), "label": f"{d.month}/{d.day}", "wd": WEEKDAY_KO[d.weekday()], "today": d == t, "future": d > t,
             "logged": r is not None, "slots": r[6] if r else 0, "diff": None}
        x.update({n: round(r[i + 1] or 0, 1) if r else None for i, n in enumerate(NUTRIENTS)})
        if r and goal:
            x["diff"] = round(x["kcal"]) - goal
        days.append(x)
    top, ticks = _axis(max([x["kcal"] or 0 for x in days] + [goal or 0, 1]))
    for x in days:
        x["pct"] = round(100 * (x["kcal"] or 0) / top, 1)
    done = [x for x in days if x["logged"] and x["date"] < t.isoformat()]
    avg = {n: round(sum(x[n] for x in done) / len(done), 1) for n in NUTRIENTS} if done else None
    this_mon = t - dt.timedelta(days=t.weekday())
    return {"days": days, "targets": tg, "avg": avg, "avg_days": len(done), "logged": sum(x["logged"] for x in days),
            "ticks": [{"v": v, "pct": round(100 * v / top, 1)} for v in ticks], "goal_pct": round(100 * goal / top, 1) if goal else None,
            "first": dates[0].isoformat(), "last": dates[-1].isoformat(), "current": mon == this_mon,
            "prev": (mon - dt.timedelta(days=7)).isoformat(),
            "next": (mon + dt.timedelta(days=7)).isoformat() if mon < this_mon else None}


def logged_days(conn: sqlite3.Connection, since: dt.date, until: dt.date, min_slots: int = 2) -> int:
    """도그푸딩 지표: 하루 min_slots끼 이상 먹음으로 기록한 날 수."""
    return conn.execute("SELECT count(*) FROM (SELECT date FROM meals WHERE eaten = 1 AND date BETWEEN ? AND ? "
                        "GROUP BY date HAVING count(DISTINCT meal) >= ?)", (since.isoformat(), until.isoformat(), min_slots)).fetchone()[0]


def sync_habits(conn: sqlite3.Connection, day: str) -> None:
    """식단 → 습관 '식단 기록'(먹은 끼니 수). 습관을 연결하지 않았으면 아무것도 안 한다 (F31)."""
    try:
        slots = conn.execute("SELECT count(DISTINCT meal) FROM meals WHERE date = ? AND eaten = 1", (day,)).fetchone()[0]
        habits.set_auto_log(conn, "diet_meals", day, slots)
    except sqlite3.OperationalError:
        pass


def link_habit(conn: sqlite3.Connection, today: dt.date | None = None) -> int:
    hid = habits.add_auto(conn, "diet_meals")
    t = today or dt.date.today()
    for k in range(habits.EDIT_DAYS + 1):  # 지난 7일도 채워 둔다
        d = (t - dt.timedelta(days=k)).isoformat()
        if conn.execute("SELECT 1 FROM meals WHERE date = ? LIMIT 1", (d,)).fetchone():
            sync_habits(conn, d)
    return hid


# ---------- 체중 (아침·저녁, 사용자 지시 2026-12-10) ----------
SLOTS = ("am", "pm")
SLOT_KO = {"am": "아침", "pm": "저녁"}


def guess_slot(now: dt.datetime | None = None) -> str:
    """기본 칸: 정오 전 아침, 이후 저녁."""
    return "am" if (now or dt.datetime.now()).hour < 12 else "pm"


def add_weight(conn: sqlite3.Connection, day: str | None, kg, today: dt.date | None = None, slot: str | None = None) -> int:
    """하루 아침 1개·저녁 1개. 같은 칸에 다시 넣으면 덮어쓴다(기본안, 사용자 미확인)."""
    d = parse_date(day, today)
    t = today or dt.date.today()
    if d > t:
        raise ValueError("오늘까지만 넣을 수 있어요")
    _check_window(d, today)
    w = _num(kg, "체중", 20, 400)
    slot = slot or guess_slot()
    if slot not in SLOTS:
        raise ValueError("아침·저녁 중에 골라 주세요")
    with conn:
        conn.execute("DELETE FROM weights WHERE date = ? AND slot = ?", (d.isoformat(), slot))
        cur = conn.execute("INSERT INTO weights(date, kg, slot, created_at) VALUES (?, ?, ?, ?)",
                           (d.isoformat(), round(w, 2), slot, _now()))
    try:  # 체중을 넣으면 '체중 재기' 같은 습관도 그날 체크
        habits.check_by_words(conn, habits.WEIGHT_WORDS, d.isoformat())
    except sqlite3.OperationalError:
        pass
    return cur.lastrowid


def delete_weight(conn: sqlite3.Connection, wid: int) -> None:
    with conn:
        if not conn.execute("DELETE FROM weights WHERE id = ?", (wid,)).rowcount:
            raise LookupError("체중 기록 없음")


def _slot_rows(conn: sqlite3.Connection, since: str, until: str) -> list[dict]:
    """날짜·칸마다 마지막 값 하나(옛 기록이 같은 칸에 여럿이면 마지막)."""
    rows = conn.execute("SELECT w.id, w.date, w.kg, coalesce(w.slot, 'am') AS slot FROM weights w WHERE w.date BETWEEN ? AND ? AND w.id = "
                        "(SELECT id FROM weights x WHERE x.date = w.date AND coalesce(x.slot, 'am') = coalesce(w.slot, 'am') "
                        "ORDER BY x.created_at DESC, x.id DESC LIMIT 1) ORDER BY w.date, slot", (since, until)).fetchall()
    return [dict(r) for r in rows]


def weight_series(conn: sqlite3.Connection, days: int | None = 90, today: dt.date | None = None, slot: str | None = None) -> list[dict]:
    """날짜별 값 하나. slot='am'/'pm'이면 그 칸만, None이면 아침 값(없는 날은 저녁). days=None이면 전체."""
    t = today or dt.date.today()
    since = (t - dt.timedelta(days=days - 1)).isoformat() if days else "0000-01-01"
    rows = _slot_rows(conn, since, t.isoformat())
    if slot:
        return [r for r in rows if r["slot"] == slot]
    byday: dict[str, dict] = {}
    for r in rows:  # 날짜 안에서 am, pm 순서 → 아침이 있으면 아침
        byday.setdefault(r["date"], r)
    return list(byday.values())


def weight_day(conn: sqlite3.Connection, day: str | None = None) -> dict:
    """그날 아침·저녁 값과 차이(저녁 − 아침). 안 잰 칸은 None."""
    d = day or dt.date.today().isoformat()
    out = {"date": d, "am": None, "pm": None, "diff": None}
    for r in _slot_rows(conn, d, d):
        out[r["slot"]] = r
    if out["am"] and out["pm"]:
        out["diff"] = round(out["pm"]["kg"] - out["am"]["kg"], 2)
    return out


def recent_weights(conn: sqlite3.Connection, n: int = 10) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id, date, kg, slot FROM weights ORDER BY date DESC, created_at DESC, id DESC LIMIT ?", (n,))]


def current_weight(conn: sqlite3.Connection) -> float | None:
    r = conn.execute("SELECT kg FROM weights ORDER BY date DESC, coalesce(slot, 'am') DESC, created_at DESC, id DESC LIMIT 1").fetchone()
    if r:
        return r[0]
    p = get_profile(conn)
    return p.get("weight_kg") if p else None


WEIGHT_RANGES = ((14, "2주"), (30, "30일"), (90, "90일"), (180, "6개월"), (365, "1년"), (0, "전체"))


def moving_avg(series: list[dict], window: int = 7) -> list[dict]:
    """날짜 기준 이동 평균: 그날 포함 지난 window일 안의 기록 평균."""
    out = []
    for i, p in enumerate(series):
        d = dt.date.fromisoformat(p["date"])
        vals = [q["kg"] for q in series[: i + 1] if (d - dt.date.fromisoformat(q["date"])).days < window]
        out.append({"date": p["date"], "kg": round(sum(vals) / len(vals), 2)})
    return out


def trend(series: list[dict]) -> float | None:
    """최소제곱 기울기(kg/주). 기록 3개 미만이거나 7일보다 짧으면 None."""
    if len(series) < 3:
        return None
    xs = [(dt.date.fromisoformat(p["date"]) - dt.date.fromisoformat(series[0]["date"])).days for p in series]
    if xs[-1] < 7:
        return None
    ys = [p["kg"] for p in series]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return round(7 * sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den, 2) if den else None


BMI_BANDS = ((18.5, "저체중"), (23, "정상"), (25, "비만 전단계"), (30, "1단계 비만"), (35, "2단계 비만"), (999, "3단계 비만"))  # 대한비만학회


def bmi(kg: float | None, height_cm: float | None) -> dict | None:
    if not kg or not height_cm:
        return None
    hm = height_cm / 100
    v = round(kg / (hm * hm), 1)
    band = next(name for top, name in BMI_BANDS if v < top)
    # 막대 위치: 15~35를 0~100 %로
    return {"value": v, "band": band, "pos": round(max(0, min(100, (v - 15) * 5)), 1),
            "normal_lo": round(18.5 * hm * hm, 1), "normal_hi": round(22.9 * hm * hm, 1)}


def weight_stats(series: list[dict], profile: dict | None = None, today: dt.date | None = None) -> dict | None:
    """기간 요약: 지금·변화·최저·최고·평균·주당 추세·BMI·목표까지·예상 도달일."""
    if not series:
        return None
    t = today or dt.date.today()
    p = profile or {}
    kgs = [x["kg"] for x in series]
    last, first = series[-1], series[0]
    lo = min(series, key=lambda x: x["kg"])
    hi = max(series, key=lambda x: x["kg"])
    slope = trend(series)
    out = {"now": last["kg"], "now_date": last["date"], "change": round(last["kg"] - first["kg"], 1), "first_date": first["date"],
           "min": lo["kg"], "min_date": lo["date"], "max": hi["kg"], "max_date": hi["date"],
           "avg": round(sum(kgs) / len(kgs), 1), "n": len(series), "slope": slope,
           "bmi": bmi(last["kg"], p.get("height_cm")), "target": p.get("target_kg"), "to_target": None, "eta": None,
           "need_per_week": None, "target_date": p.get("target_date")}
    tg = p.get("target_kg")
    if tg:
        gap = round(tg - last["kg"], 1)
        out["to_target"] = gap
        if slope and gap and (gap > 0) == (slope > 0):
            out["eta"] = (dt.date.fromisoformat(last["date"]) + dt.timedelta(days=round(7 * gap / slope))).isoformat()
        if p.get("target_date"):
            weeks = (dt.date.fromisoformat(p["target_date"]) - t).days / 7
            if weeks > 0 and gap:
                out["need_per_week"] = round(gap / weeks, 2)
    return out


def weight_chart(series, target: float | None = None, width: int = 720, height: int = 260, pad: int = 36) -> dict | None:
    """SVG 선 그래프 좌표. series는 목록 하나 또는 {'am': [...], 'pm': [...]}(선 여러 개, 한 축).
    선이 하나면 7일 이동 평균선도 낸다. 모든 점이 2개 미만이면 None."""
    lines_in = series if isinstance(series, dict) else {"all": series}
    lines_in = {k: v for k, v in lines_in.items() if v}
    allpts = [p for v in lines_in.values() for p in v]
    if len(allpts) < 2:
        return None
    dates = sorted(p["date"] for p in allpts)
    d0 = dt.date.fromisoformat(dates[0])
    span = max(1, (dt.date.fromisoformat(dates[-1]) - d0).days)
    kgs = [p["kg"] for p in allpts] + ([target] if target else [])
    lo, hi = min(kgs), max(kgs)
    if hi - lo < 2:
        mid = (hi + lo) / 2
        lo, hi = mid - 1, mid + 1
    lo, hi = lo - (hi - lo) * 0.08, hi + (hi - lo) * 0.08
    left, right, top, bottom = pad + 8, width - 12, 14, height - 28

    def X(d: str) -> float:
        return round(left + (right - left) * (dt.date.fromisoformat(d) - d0).days / span, 1)

    def Y(kg: float) -> float:
        return round(top + (bottom - top) * (1 - (kg - lo) / (hi - lo)), 1)

    lines = []
    for key, v in lines_in.items():
        pts = [{"x": X(p["date"]), "y": Y(p["kg"]), "date": p["date"], "kg": p["kg"], "id": p.get("id")} for p in v]
        lines.append({"key": key, "name": SLOT_KO.get(key, "기록"), "pts": pts, "last": pts[-1],
                      "path": " ".join(f"{p['x']},{p['y']}" for p in pts)})
    # 마지막 값 글자가 겹치지 않게: 두 선의 마지막 점이 가까우면 위·아래로 벌린다
    if len(lines) == 2:
        a, b = sorted(lines, key=lambda ln: ln["last"]["y"])
        a["label_dy"], b["label_dy"] = (-12, 20) if abs(a["last"]["y"] - b["last"]["y"]) < 22 and abs(a["last"]["x"] - b["last"]["x"]) < 60 else (-12, -12)
    else:
        lines[0]["label_dy"] = -12
    single = lines[0] if len(lines) == 1 else None
    ma = moving_avg(lines_in[single["key"]]) if single and len(single["pts"]) >= 4 else None
    ticks = [{"y": Y(lo + (hi - lo) * k / 4), "kg": round(lo + (hi - lo) * k / 4, 1)} for k in range(5)]
    xticks = []
    for k in range(5):
        d = d0 + dt.timedelta(days=round(span * k / 4))
        xticks.append({"x": X(d.isoformat()), "label": f"{d.month}/{d.day}" if span < 300 else f"{d.year % 100}.{d.month:02d}"})
    return {"w": width, "h": height, "lines": lines, "pts": lines[0]["pts"], "path": lines[0]["path"],
            "left": left, "right": right, "top": top, "bottom": bottom,
            "ma_path": " ".join(f"{X(m['date'])},{Y(m['kg'])}" for m in ma) if ma else None,
            "target_y": Y(target) if target else None, "ticks": ticks, "xticks": xticks,
            "first": dates[0], "last": dates[-1]}


def weight_table(conn: sqlite3.Connection, n: int = 60) -> list[dict]:
    """최근 날짜(새것부터)마다 아침·저녁 값, 그날 차이(저녁 − 아침), 앞 날 같은 칸과의 차이."""
    rows = _slot_rows(conn, "0000-01-01", "9999-12-31")
    byday: dict[str, dict] = {}
    for r in rows:
        byday.setdefault(r["date"], {"date": r["date"], "am": None, "pm": None})[r["slot"]] = r
    days = sorted(byday.values(), key=lambda x: x["date"], reverse=True)[: n + 1]
    for d in days:
        d["gap"] = round(d["pm"]["kg"] - d["am"]["kg"], 2) if d["am"] and d["pm"] else None
    for i, a in enumerate(days):  # 앞 날과 같은 칸끼리 비교(아침 우선)
        b = days[i + 1] if i + 1 < len(days) else None
        a["diff"] = next((round(a[s]["kg"] - b[s]["kg"], 2) for s in SLOTS if b and a[s] and b[s]), None)
    return days[:n]


# ---------- 프로필·권장량 ----------
def get_profile(conn: sqlite3.Connection) -> dict | None:
    r = conn.execute("SELECT * FROM diet_profile WHERE id = 1").fetchone()
    return dict(r) if r else None


def save_profile(conn: sqlite3.Connection, form: dict) -> None:
    birth = (form.get("birth") or "").strip() or None
    if birth:
        try:
            b = dt.date.fromisoformat(birth) if len(birth) == 10 else dt.date(int(birth), 1, 1)
        except ValueError:
            raise ValueError("생년월일은 YYYY-MM-DD 또는 YYYY") from None
        if not (1900 <= b.year <= dt.date.today().year - 10):
            raise ValueError("생년월일을 확인해 주세요")
    sex = form.get("sex") or None
    if sex not in (None, "m", "f"):
        raise ValueError("성별 값이 이상해요")
    goal = form.get("goal") or None
    if goal not in (None, "lose", "keep", "gain"):
        raise ValueError("목표 값이 이상해요")
    act = form.get("activity") or None
    act = int(act) if act and str(act).isdigit() and int(act) in ACTIVITY else None
    tdate = (form.get("target_date") or "").strip() or None
    if tdate:
        try:
            td = dt.date.fromisoformat(tdate)
        except ValueError:
            raise ValueError("목표 날짜는 YYYY-MM-DD") from None
        saved = (get_profile(conn) or {}).get("target_date")
        if td <= dt.date.today() and tdate != saved:  # 이미 저장된 지난 날짜는 그대로 둘 수 있다
            raise ValueError("목표 날짜는 내일 이후로")
    note = (form.get("diet_note") or "").strip()[:300] or None
    fields = {"birth": birth, "sex": sex, "height_cm": _num(form.get("height_cm"), "키", 100, 250, False),
              "weight_kg": _num(form.get("weight_kg"), "몸무게", 20, 400, False), "activity": act, "goal": goal,
              "target_kg": _num(form.get("target_kg"), "목표 체중", 20, 400, False),
              "body_fat": _num(form.get("body_fat"), "체지방률", 3, 70, False),
              "kcal_override": _num(form.get("kcal_override"), "직접 정한 kcal", 800, 6000, False),
              "waist_cm": _num(form.get("waist_cm"), "허리둘레", 40, 200, False),
              "muscle_kg": _num(form.get("muscle_kg"), "골격근량", 5, 100, False),
              "target_date": tdate, "diet_note": note, "updated_at": _now()}
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    upd = ", ".join(f"{k} = excluded.{k}" for k in fields)
    with conn:
        conn.execute(f"INSERT INTO diet_profile(id, {cols}) VALUES (1, {marks}) ON CONFLICT(id) DO UPDATE SET {upd}", tuple(fields.values()))


BASIC_FIELDS = ("sex", "birth", "height_cm", "weight_kg", "activity", "goal")
DETAIL_FIELDS = ("target_kg", "target_date", "body_fat", "muscle_kg", "waist_cm", "kcal_override", "diet_note")


def profile_fill(p: dict | None, weight: float | None = None) -> dict:
    """채운 칸 수. 몸무게는 체중 기록이 있으면 그것으로 친다."""
    p = dict(p or {})
    if weight:
        p["weight_kg"] = weight
    return {"basic": sum(1 for k in BASIC_FIELDS if p.get(k)), "basic_n": len(BASIC_FIELDS),
            "detail": sum(1 for k in DETAIL_FIELDS if p.get(k)), "detail_n": len(DETAIL_FIELDS)}


def _age(birth: str, on: dt.date) -> int:
    b = dt.date.fromisoformat(birth) if len(birth) == 10 else dt.date(int(birth), 1, 1)
    return on.year - b.year - ((on.month, on.day) < (b.month, b.day))


def targets(profile: dict | None, weight: float | None = None, on: dt.date | None = None) -> dict | None:
    """권장 섭취량 (Mifflin-St Jeor, 체지방률이 있으면 Katch-McArdle).
    BMR: Mifflin-St Jeor(체지방률이 있으면 Katch-McArdle 370 + 21.6×제지방량) × 활동계수 = TDEE.
    감량 −20 %(최대 −1000), 증량 +10 %(최대 +500), 하한 min(max(남 1500/여 1200, BMR), TDEE).
    단백질 g/kg: 감량 1.2·유지 1.0·증량 1.4 (+0.2 활동 4·5). BMI 25 넘고 체지방률이 정상 범위로 확인되지 않으면 BMI 25 몸무게 기준.
    지방 25 %, 당 10 %, 탄수 = 나머지. kcal_override가 있으면 kcal만 그 값으로 바꾸고 나머지는 같은 규칙."""
    if not profile:
        return None
    p = profile
    w = weight or p.get("weight_kg")
    on = on or dt.date.today()
    need = (p.get("birth"), p.get("sex"), p.get("height_cm"), w, p.get("activity"))
    override = p.get("kcal_override")
    if not all(need) and not override:
        return None
    goal = p.get("goal") or "keep"
    basis = {"method": None, "bmr": None, "tdee": None}
    if all(need):
        h, act, sex = p["height_cm"], int(p["activity"]), p["sex"]
        bf = p.get("body_fat")
        if bf:
            bmr = 370 + 21.6 * w * (1 - bf / 100)
            method = "Katch-McArdle"
        else:
            bmr = 10 * w + 6.25 * h - 5 * _age(p["birth"], on) + (5 if sex == "m" else -161)
            method = "Mifflin-St Jeor"
        tdee = bmr * ACTIVITY[act]
        if goal == "lose":
            kcal = tdee - min(tdee * 0.20, 1000)
        elif goal == "gain":
            kcal = tdee + min(tdee * 0.10, 500)
        else:
            kcal = tdee
        floor = min(max(1500 if sex == "m" else 1200, bmr), tdee)
        kcal = max(kcal, floor)
        basis = {"method": method, "bmr": round(bmr), "tdee": round(tdee)}
    if override:
        kcal = override
        basis["method"] = (basis["method"] + ", " if basis["method"] else "") + "kcal 직접 지정"
    protein = None
    if w and p.get("height_cm"):
        ppk = {"lose": 1.2, "keep": 1.0, "gain": 1.4}[goal] + (0.2 if (p.get("activity") or 0) >= 4 else 0)
        hm = p["height_cm"] / 100
        bmi = w / (hm * hm)
        bf = p.get("body_fat")
        lean_ok = bf is not None and bf <= (25 if p.get("sex") == "m" else 32)
        wb = 25 * hm * hm if bmi > 25 and not lean_ok else w
        protein = ppk * wb
        basis["protein_per_kg"] = round(ppk, 1)
    if protein is None:
        protein = kcal * 0.20 / 4
    fat = kcal * 0.25 / 9
    carb = max(0.0, (kcal - protein * 4 - fat * 9) / 4)
    return {"kcal": round(kcal), "carb": round(carb), "protein": round(protein), "fat": round(fat),
            "sugar": round(kcal * 0.10 / 4), "basis": basis}


def summary(conn: sqlite3.Connection, day: str) -> dict:
    """오늘 화면·개요 카드: 먹은 합계, 목표, 진행률, 끼니별."""
    tot = day_totals(conn, day)
    prof = get_profile(conn)
    tg = targets(prof, current_weight(conn), dt.date.fromisoformat(day))
    pct = {}
    if tg:
        for n in NUTRIENTS:
            pct[n] = round(100 * tot[n] / tg[n]) if tg.get(n) else None
    return {"totals": tot, "targets": tg, "pct": pct, "profile": prof, "weight": current_weight(conn)}


# ---------- 사진 분석 (예외 하나, CLAUDE.md 2절) ----------
PHOTO_INSTRUCTION = (
    "이 음식 사진에 보이는 음식을 모두 찾아 각각의 이름과 대략의 양(g)을 추정해. 한 접시에 여러 음식이 있으면 따로 적어. "
    "아래 영양표 이름 목록에 맞는 게 있으면 그 이름을 그대로 쓰고, 없으면 가장 흔한 한국어 이름을 써. "
    "목록에 없는 음식이면 est에 100 g당 대략의 영양값(kcal, 탄수화물 carb·단백질 protein·지방 fat·당 sugar g)과 "
    "마실 것이면 liquid true를 넣어. 목록에 있는 음식은 est를 빼. "
    "음식이 아니거나 알아볼 수 없으면 items를 빈 목록으로. 설명 없이 JSON만: "
    '{"items":[{"name":"쌀밥","grams":210,"confidence":0.8},'
    '{"name":"마라탕","grams":500,"confidence":0.6,"est":{"kcal":95,"carb":9,"protein":4,"fat":5,"sugar":1},"liquid":false}]}'
)
EST_LIMITS = {"kcal": 1000, "carb": 100, "protein": 100, "fat": 100, "sugar": 100}


def _parse_est(e) -> dict | None:
    """Claude가 추정한 100 g당 영양값. 칼로리가 없거나 범위를 벗어나면 버린다(None)."""
    if not isinstance(e, dict):
        return None
    out = {}
    for k, hi in EST_LIMITS.items():
        try:
            v = float(e.get(k) if e.get(k) is not None else (0 if k != "kcal" else "x"))
        except (TypeError, ValueError):
            return None
        if not 0 <= v <= hi:
            return None
        out[k] = round(v, 1)
    if out["carb"] + out["protein"] + out["fat"] > 100 or out["sugar"] > out["carb"] + 0.1:
        return None
    return out


class PhotoError(RuntimeError):
    pass


def _photo_prompt(names: list[str]) -> str:
    return PHOTO_INSTRUCTION + "\n\n영양표 이름 목록: " + ", ".join(names)


def run_claude_image(image: bytes, media_type: str, text: str, timeout: int = 180) -> str:
    """claude -p에 사진(메모리)과 지시문만 보낸다. 사진은 파일로 쓰지 않는다. 도구 없음, 빈 임시 폴더에서 실행."""
    from aios.claude import LEAN_FLAGS, claude_bin, log_usage
    exe = claude_bin()
    if not exe:
        raise PhotoError("claude 실행 파일을 찾지 못했어요")
    msg = {"type": "user", "message": {"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": base64.b64encode(image).decode()}},
        {"type": "text", "text": text}]}}
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    with tempfile.TemporaryDirectory(prefix="aios-photo-") as cwd:  # 프로젝트 파일·CLAUDE.md를 읽지 않게 빈 폴더
        try:
            r = subprocess.run([exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                                "--model", os.environ.get("AIOS_CLAUDE_MODEL", "sonnet"), "--tools", "",
                                *LEAN_FLAGS],  # 세션 기록(사진 포함)을 디스크에 남기지 않음
                               input=json.dumps(msg) + "\n", capture_output=True, text=True, encoding="utf-8",
                               timeout=timeout, env=env, cwd=cwd, creationflags=NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise PhotoError(f"분석 실행 실패: {type(e).__name__}") from e
    result = None
    for line in r.stdout.splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("type") == "result":
            result = d
    if not result:
        raise PhotoError(f"분석 응답이 없어요 (exit {r.returncode})")
    ok = r.returncode == 0 and not result.get("is_error")
    log_usage("diet_photo", result, ok)  # 토큰·비용만 남긴다(내용 없음)
    if not ok:
        raise PhotoError("분석이 실패했어요 (사용량 한도일 수 있어요)")
    return str(result.get("result") or "")


def parse_photo_items(text: str) -> list[dict]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise PhotoError("분석 결과를 읽지 못했어요")
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        raise PhotoError("분석 결과를 읽지 못했어요") from None
    out = []
    for it in (data.get("items") or [])[:12]:
        name = str(it.get("name") or "").strip()[:60]
        try:
            g = float(it.get("grams") or 0)
        except (TypeError, ValueError):
            g = 0
        if name:
            out.append({"name": name, "grams": round(min(max(g, 1), 3000)) if g else None,
                        "confidence": it.get("confidence"), "est": _parse_est(it.get("est")),
                        "liquid": it.get("liquid") is True or (it.get("liquid") is None and is_liquid(name))})
    return out


def analyze_photo(conn: sqlite3.Connection, image: bytes, media_type: str, runner=run_claude_image) -> list[dict]:
    """사진 → [{name, grams, food(영양표 행 또는 None), candidates}]. 사진은 이 함수가 끝나면 버린다."""
    if not image:
        raise PhotoError("사진이 비었어요")
    if len(image) > PHOTO_MAX_BYTES:
        raise PhotoError("사진이 너무 커요 (8 MB까지)")
    if media_type not in PHOTO_TYPES:
        raise PhotoError("사진 파일(jpg·png·webp)만 돼요")
    # 내장 영양표 이름만 보낸다 — 사용자가 직접 넣은 음식(user:*) 이름은 보내지 않음
    names = [f["name_ko"] for f in all_foods(conn) if not (f["source"] == "custom" and str(f["source_id"]).startswith("user:"))]
    items = parse_photo_items(runner(image, media_type, _photo_prompt(names)))
    for it in items:
        it["food"] = find_food(conn, it["name"])
        it["candidates"] = [] if it["food"] else search(conn, it["name"], 5)
        if it["food"]:
            it["est"] = None  # 영양표에 있으면 내장값만 쓴다
        if not it["grams"]:
            it["grams"] = (it["food"] or {}).get("serving_g") or 100
    return items


# ---------- 음식 찾기 (옛 '배달음식 칼로리 찾기', 사용자 요청 2026-12-13, 이름 변경 2026-12-14) ----------
# 음식 이름 한 줄만 `claude -p`로 보내 웹 검색으로 영양값을 찾는다. 양·끼니·체중·프로필·식사 기록은 보내지 않는다.
# 찾은 값은 개인 영양표(foods, source='custom', source_id='user:ai:*', approx=1)에 넣어 다음부터는 Claude 없이 쓴다.
DELIVERY_INSTRUCTION = (
    "아래는 한국에서 사 먹은 음식이나 음료(배달·편의점·카페·식당 메뉴 등)의 이름이다. 웹 검색으로 이 메뉴(브랜드가 있으면 그 브랜드 "
    "공식 영양성분, 없으면 일반적인 1인분)의 영양값을 찾아라. 1인분(1회 제공량)의 양과, 100 g당 kcal·탄수화물·단백질·지방·당(g)을 적어라. "
    "마시는 것(음료·우유·커피·주스·술 등)이면 liquid를 true로, 양은 ml로(100 ml를 100 g으로 보고 100 ml당 값을 per100g에) 적어라. "
    "100 g당 값을 못 찾으면 1인분 값을 1인분 양으로 나눠 계산해라. 음식이 아니면 found를 false로. 설명 없이 JSON만: "
    '{"found":true,"name":"교촌 허니콤보","liquid":false,"serving_g":550,"per100g":{"kcal":260,"carb":18,"protein":17,"fat":13,"sugar":5},'
    '"basis":"출처나 근거 한 줄"}\n'
    "개수로 세어 먹는 음식(만두·까스·튀김·빵·떡·과일·과자·캔 음료 등)이면 1개(1조각·1캔)의 무게를 piece_g(g, 마시는 것은 ml)로도 "
    "적어라. 개수로 세지 않는 음식이면 piece_g는 null."
)

# 1개 무게 추정 (사용자 요청 2026-12-15: '개'로 넣을 때 1개 무게를 모르면 Claude가 이름으로 추론).
# 보내는 것은 음식 이름 한 줄뿐이다(양·개수·끼니·체중·프로필·식사 기록은 보내지 않음). 답은 그 음식의 piece_g에 기억한다.
PIECE_INSTRUCTION = (
    "아래는 한국에서 먹은 음식이나 음료의 이름이다. 이 음식 1개(1조각·1알·1캔·1봉 등 보통 세는 단위 하나)의 무게를 g으로 추정해라. "
    "브랜드·제품명이 있거나 냉동·편의점 제품처럼 보이면 웹 검색으로 그 제품의 1개 무게(총중량 ÷ 개수)를 확인하고, 아니면 일반적인 크기로 "
    "추정해라. 마시는 것이면 ml로 적어라. 설명 없이 JSON만: "
    '{"piece_g":45,"basis":"근거 한 줄"}'
)


class LookupFailed(RuntimeError):
    pass


def run_claude_search(name: str, timeout: int = 240, instruction: str = DELIVERY_INSTRUCTION, tag: str = "diet_delivery") -> str:
    """claude -p에 음식 이름만 보낸다. 웹 검색 도구만 허용, 빈 임시 폴더에서 실행, 세션 기록 남기지 않음."""
    from aios.claude import LEAN_FLAGS, claude_bin
    exe = claude_bin()
    if not exe:
        raise LookupFailed("claude 실행 파일을 찾지 못했어요")
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    with tempfile.TemporaryDirectory(prefix="aios-food-") as cwd:
        try:
            r = subprocess.run([exe, "-p", instruction, "--output-format", "json",
                                "--model", os.environ.get("AIOS_CLAUDE_MODEL", "sonnet"),
                                "--tools", "WebSearch", "--allowedTools", "WebSearch", *LEAN_FLAGS],
                               input="음식 이름: " + name, capture_output=True, text=True, encoding="utf-8",
                               timeout=timeout, env=env, cwd=cwd, creationflags=NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise LookupFailed(f"검색 실행 실패: {type(e).__name__}") from e
    return _cli_result(r, tag)


def _cli_result(r: subprocess.CompletedProcess, tag: str) -> str:
    """claude -p --output-format json 결과 → 답 텍스트. CLI가 감싼 JSON({"type":"result","result":...}) 대신
    답 글자만 내보내는 때도 있어서(2026-12-15 확인), 그때는 출력 그대로를 답으로 쓴다(claude.run과 같은 방식)."""
    from aios.claude import log_usage
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        data = None
    wrapped = isinstance(data, dict) and ("result" in data or data.get("type") == "result")
    if wrapped:
        ok = r.returncode == 0 and not data.get("is_error")
        log_usage(tag, data, ok)  # 토큰·비용만(음식 이름 없음)
        text = str(data.get("result") or "")
    else:
        ok = r.returncode == 0
        text = (r.stdout or "").strip()
    if not ok:
        raise LookupFailed("검색이 실패했어요 (사용량 한도일 수 있어요)")
    if not text:
        raise LookupFailed(f"검색 응답이 없어요 (exit {r.returncode})")
    return text


def parse_lookup(text: str, asked: str) -> dict:
    """Claude 답 → {name, serving_g, kcal, carb, protein, fat, sugar(100 g당), basis}. 범위 밖 값은 거절."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise LookupFailed("검색 결과를 읽지 못했어요")
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        raise LookupFailed("검색 결과를 읽지 못했어요") from None
    if not d.get("found"):
        raise LookupFailed(f"'{asked[:30]}'의 영양값을 찾지 못했어요. 직접 추가로 넣어 주세요")
    p = d.get("per100g") or {}
    try:
        out = {"name": (str(d.get("name") or "").strip() or asked)[:60],
               "serving_g": round(_num(d.get("serving_g") or 100, "1인분", 1, 3000)),
               "kcal": round(_num(p.get("kcal"), "칼로리", 0, 1000), 1)}
        for k in ("carb", "protein", "fat", "sugar"):
            out[k] = round(_num(p.get(k), k, 0, 100, False) or 0, 1)
    except ValueError as e:
        raise LookupFailed(f"검색 결과 값이 이상해요 ({e})") from None
    out["basis"] = str(d.get("basis") or "").strip()[:200]
    out["piece_g"] = _piece_value(d.get("piece_g"))
    out["liquid"] = d.get("liquid") is True or (d.get("liquid") is None and is_liquid(out["name"]))
    return out


def _piece_value(v) -> float | None:
    """Claude가 준 1개 무게. 숫자가 아니거나 1~3000 밖이면 None."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 1) if 1 <= f <= 3000 else None


def run_claude_piece(name: str, timeout: int = 180) -> str:
    return run_claude_search(name, timeout=timeout, instruction=PIECE_INSTRUCTION, tag="diet_piece")


def estimate_piece(conn: sqlite3.Connection, fid: int, runner=run_claude_piece) -> float:
    """음식의 1개 무게. 적힌 값이 있으면 그대로, 없으면 이름만 Claude에 보내 추정하고 그 음식에 기억한다.
    추정하지 못하면 LookupFailed — 화면은 1개 무게를 적어 달라고 한다(1인분을 1개로 몰래 치지 않는다)."""
    food = get_food(conn, int(fid))
    if not food:
        raise LookupError("영양표에 없는 음식")
    if food.get("piece_g"):
        return float(food["piece_g"])
    name = food["name_ko"]
    try:
        text = runner(name)
    except LookupFailed:
        raise
    except Exception as e:  # noqa: BLE001 - 실행기 오류도 같은 안내로
        raise LookupFailed(f"1개 무게 추정 실패: {type(e).__name__}") from e
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        pg = _piece_value(json.loads(m.group(0)).get("piece_g")) if m else None
    except json.JSONDecodeError:
        pg = None
    if pg is None:
        raise LookupFailed(f"'{name[:30]}' 1개 무게를 추정하지 못했어요. 1개 무게를 적어 주세요")
    set_piece_weight(conn, food["id"], pg)
    return pg


def lookup_delivery(conn: sqlite3.Connection, name: str, runner=run_claude_search) -> dict:
    """이미 영양표(개인 포함)에 있으면 그것을 돌려주고 Claude를 부르지 않는다. 반환에 'food'(있으면 영양표 행)."""
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise LookupFailed("음식 이름은 1~60자")
    f = find_food(conn, name)
    if f:
        return {"food": f}
    found = parse_lookup(runner(name), name)
    f = find_food(conn, found["name"])  # Claude가 고친 이름이 이미 있으면 그것
    return {"food": f} if f else {"food": None, "found": found, "asked": name}


def add_ai_food(conn: sqlite3.Connection, name: str, kcal, carb, protein, fat, sugar, serving_g, alias: str = "",
                liquid: bool | None = None, piece_g=None) -> int:
    """Claude가 찾은 음식을 개인 영양표에 넣는다(근사값 표시). 같은 이름이 있으면 그 id."""
    f = find_food(conn, name)
    if f:
        return f["id"]
    fid = add_custom_food(conn, name, kcal, carb, protein, fat, sugar, serving_g, liquid=liquid, piece_g=piece_g)
    alias = _squash(alias)
    aliases = alias if alias and alias != _squash(name) else ""
    with conn:
        conn.execute("UPDATE foods SET source_id = ?, approx = 1, aliases = ? WHERE id = ?", (f"user:ai:{fid}", aliases, fid))
    return fid
