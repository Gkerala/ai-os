"""식단 모듈: 오늘의 식단(계획·체크), 수동 입력, 사진 분석(PC·폰), 체중·지난 기록 (사용자 지시 2026-12-10).

경로: /diet(하루), /diet/log(지난 식사), /diet/week(주간 분석), /weight(체중 그래프), /profile(프로필·권장량), /diet/photo(사진 분석, PC는 고르기·끌어놓기, 폰은 카메라),
/diet/delivery(음식 찾기 — 음식·음료 이름으로 Claude 검색 → 확인 → 개인 영양표에 저장).
건강 데이터 규칙(CLAUDE.md 2절): 로그에 값을 쓰지 않고, 설정에서 원격 보임을 끄면 모든 경로가 404.
"""
from __future__ import annotations

import datetime as dt
import logging

from fastapi import APIRouter, Form, HTTPException, Request
from starlette.datastructures import UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import diet, habits, nutrients
from aios.web.common import Card, Web

ID = "diet"
PREF = ("식단", "모듈", True, True, True)  # 건강 데이터 — 원격 보임을 끌 수 있어야 함 (CLAUDE.md 2절)
log = logging.getLogger("aios.diet")
MOBILE_UA = ("Android", "iPhone", "iPad", "Mobile")


def is_mobile(request: Request) -> bool:
    ua = request.headers.get("user-agent") or ""
    return any(k in ua for k in MOBILE_UA)


def cards(c, ctx) -> list[Card]:
    s = diet.summary(c, ctx["today"])
    meals = diet.day_meals(c, ctx["today"])
    return [Card("diet", "cards/diet.html", {"s": s, "meals": meals, "MEAL_KO": diet.MEAL_KO}, order=59, slot="mid")]


def _date_back(d: str, anchor: str = "") -> str:
    return f"/diet?date={d}" + (f"#{anchor}" if anchor else "")


def router(w: Web) -> APIRouter:
    r = APIRouter()

    def open_conn(request: Request):
        c = w.conn()
        if not w.visible(c, request)(ID):
            c.close()
            raise HTTPException(404, "꺼진 모듈")
        return c

    def run(fn, back: str):
        try:
            fn()
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return RedirectResponse(back, status_code=303)

    @r.get("/diet", response_class=HTMLResponse)
    def page(request: Request, date: str | None = None, error: str | None = None, note: str | None = None):
        c = open_conn(request)
        try:
            try:
                d = diet.parse_date(date)
            except ValueError:
                d = dt.date.today()
            day = d.isoformat()
            return w.render(request, "diet.html", c, day=day, today=dt.date.today().isoformat(),
                            prev=(d - dt.timedelta(days=1)).isoformat(), next=(d + dt.timedelta(days=1)).isoformat(),
                            s=diet.summary(c, day), meals=diet.day_meals(c, day), foods=diet.all_foods(c), mine=diet.personal_foods(c),
                            MEALS=diet.MEALS, MEAL_KO=diet.MEAL_KO, mobile=is_mobile(request), error=error, note=note,
                            habit=habits.auto_habit(c, "diet_meals"), default_meal=_guess_meal(),
                            nt=nutrients.intake(c, day, 1, nutrients.profile_sex(c)),
                            nt7=nutrients.intake(c, day, 7, nutrients.profile_sex(c)), fmt=nutrients.fmt)
        finally:
            c.close()

    @r.get("/diet/foods")
    def foods(request: Request, q: str = ""):
        c = open_conn(request)
        try:
            return JSONResponse([{"id": f["id"], "name": f["name_ko"], "en": f["name_en"], "kcal": f["kcal"], "serving_g": f["serving_g"],
                                  "piece_g": f.get("piece_g"), "liquid": bool(f.get("liquid"))}
                                 for f in diet.search(c, q, 15)])
        finally:
            c.close()

    def resolve_food(c, food_id: str, food_name: str) -> int:
        if food_id and food_id.isdigit():
            return int(food_id)
        f = diet.find_food(c, food_name or "")
        if not f:
            hits = diet.search(c, food_name or "", 1)
            if len(hits) == 1 and food_name:
                f = hits[0]
        if not f:
            raise ValueError(f"영양표에서 '{(food_name or '').strip()[:30]}'을(를) 못 찾았어요. 목록에서 고르거나 '음식 직접 추가'로 넣어 주세요")
        return f["id"]

    def ensure_piece(c, fid: int, unit: str, piece_g: str) -> str | None:
        """'개'로 넣는데 1개 무게를 비웠고 음식에도 없으면 Claude가 이름으로 추정해 기억한다. 추정했으면 화면 안내 문구.
        추정 실패는 diet.LookupFailed → 화면이 1개 무게를 적어 달라고 한다."""
        if unit != "piece" or (piece_g or "").strip():
            return None
        f = diet.get_food(c, fid)
        if not f or f.get("piece_g"):
            return None
        pg = diet.estimate_piece(c, fid, runner=_piece_runner(w))
        log.info("diet piece: estimated")  # 음식 이름·무게는 남기지 않는다
        u = "ml" if f.get("liquid") else "g"
        return f"'{f['name_ko']}' 1개 무게를 약 {pg:g} {u}으로 추정해 계산했어요. 다르면 음식 고치기에서 바꿔 주세요"

    def _back_note(back: str, note: str | None) -> str:
        if not note:
            return back
        path, _, frag = back.partition("#")
        return f"{path}{'&' if '?' in path else '?'}note={_q(note)}" + (f"#{frag}" if frag else "")

    @r.post("/diet/meals")
    def add(request: Request, date: str = Form(""), meal: str = Form("lunch"), food_id: str = Form(""), food_name: str = Form(""),
            amount: str = Form("1"), unit: str = Form("serving"), mode: str = Form("eaten"), piece_g: str = Form("")):
        c = open_conn(request)
        try:
            d = date or dt.date.today().isoformat()
            try:
                fid = resolve_food(c, food_id, food_name)
                note = ensure_piece(c, fid, unit, piece_g)
            except (ValueError, diet.LookupFailed) as e:
                return RedirectResponse(f"/diet?date={d}&error={_q(str(e))}#add", status_code=303)
            return run(lambda: diet.add_meal(c, d, meal, fid, amount, unit, eaten=(mode != "plan"),
                                             via="plan" if mode == "plan" else "manual", piece_g=piece_g),
                       _back_note(_date_back(d, f"meal-{meal}"), note))
        finally:
            c.close()

    @r.post("/diet/meals/{mid}/toggle")
    def toggle(request: Request, mid: int, back: str = Form("")):
        c = open_conn(request)
        try:
            d = _meal_day(c, mid)
            return run(lambda: diet.set_eaten(c, mid), "/#diet" if back == "/" else _date_back(d, f"m{mid}"))
        finally:
            c.close()

    @r.post("/diet/meals/{mid}/grams")
    def grams(request: Request, mid: int, grams: str = Form("")):
        c = open_conn(request)
        try:
            d = _meal_day(c, mid)
            return run(lambda: diet.update_grams(c, mid, grams), _date_back(d, f"m{mid}"))
        finally:
            c.close()

    @r.post("/diet/meals/{mid}/delete")
    def delete(request: Request, mid: int):
        c = open_conn(request)
        try:
            d = _meal_day(c, mid)
            return run(lambda: diet.delete_meal(c, mid), _date_back(d))
        finally:
            c.close()

    @r.post("/diet/slot")
    def slot(request: Request, date: str = Form(...), meal: str = Form(...)):
        c = open_conn(request)
        try:
            return run(lambda: diet.check_meal_slot(c, diet.parse_date(date).isoformat(), meal), _date_back(date, f"meal-{meal}"))
        finally:
            c.close()

    @r.post("/diet/copy")
    def copy(request: Request, src: str = Form(...), dst: str = Form(...)):
        c = open_conn(request)
        try:
            return run(lambda: diet.copy_day(c, diet.parse_date(src).isoformat(), dst), _date_back(dst))
        finally:
            c.close()

    @r.post("/diet/foods")
    def add_food(request: Request, name: str = Form(""), kcal: str = Form(""), carb: str = Form(""), protein: str = Form(""),
                 fat: str = Form(""), sugar: str = Form(""), serving_g: str = Form(""), date: str = Form(""), liquid: str = Form(""),
                 piece_g: str = Form("")):
        c = open_conn(request)
        try:  # 체크하면 마시는 것, 안 하면 이름으로 정한다
            return run(lambda: diet.add_custom_food(c, name, kcal, carb, protein, fat, sugar, serving_g, liquid=True if liquid else None,
                                                    piece_g=piece_g),
                       _date_back(date or dt.date.today().isoformat(), "add"))
        finally:
            c.close()

    @r.get("/diet/foods/{fid}", response_class=HTMLResponse)
    def food_edit(request: Request, fid: int, date: str = "", error: str | None = None):
        c = open_conn(request)
        try:
            f = diet.get_food(c, fid)
            if not f:
                raise HTTPException(404, "음식 없음")
            n = c.execute("SELECT count(*) FROM meals WHERE food_id = ?", (fid,)).fetchone()[0]
            return w.render(request, "diet_food.html", c, f=f, editable=diet.is_personal(f), used=n,
                            day=date or dt.date.today().isoformat(), error=error)
        finally:
            c.close()

    @r.post("/diet/foods/{fid}")
    def food_save(request: Request, fid: int, name: str = Form(""), kcal: str = Form(""), carb: str = Form(""), protein: str = Form(""),
                  fat: str = Form(""), sugar: str = Form(""), serving_g: str = Form(""), date: str = Form(""), liquid: str = Form(""),
                  sodium: str = Form(""), potassium: str = Form(""), minerals: str = Form(""),
                  piece_g: str = Form(""), piece: str = Form("")):
        c = open_conn(request)
        try:
            d = date or dt.date.today().isoformat()
            try:
                diet.update_personal_food(c, fid, name, kcal, carb, protein, fat, sugar, serving_g, liquid=bool(liquid),
                                          sodium=sodium, potassium=potassium, minerals=bool(minerals),
                                          piece_g=piece_g, piece=bool(piece))
            except ValueError as e:
                return RedirectResponse(f"/diet/foods/{fid}?date={d}&error={_q(str(e))}", status_code=303)
            except LookupError:
                raise HTTPException(404, "음식 없음") from None
            return RedirectResponse(_date_back(d), status_code=303)
        finally:
            c.close()

    @r.post("/diet/habit")
    def link_habit(request: Request, date: str = Form("")):
        c = open_conn(request)
        try:
            if not w.visible(c, request)("habits"):
                raise HTTPException(404, "습관 모듈이 꺼져 있어요")
            return run(lambda: diet.link_habit(c), _date_back(date or dt.date.today().isoformat()))
        finally:
            c.close()

    # ---- 음식 찾기 (옛 배달음식 칼로리 찾기, 사용자 요청 2026-12-13): 이름만 Claude로 보내 검색 → 확인 → 개인 영양표 + 식사 ----
    @r.post("/diet/delivery", response_class=HTMLResponse)
    def delivery(request: Request, date: str = Form(""), meal: str = Form(""), name: str = Form(""),
                 amount: str = Form("1"), unit: str = Form("serving"), piece_g: str = Form(""), mode: str = Form("eaten")):
        c = open_conn(request)
        try:
            d = date or dt.date.today().isoformat()
            meal = meal if meal in diet.MEALS else _guess_meal()
            unit = unit if unit in diet.UNITS else "serving"
            try:
                res = diet.lookup_delivery(c, name, runner=_delivery_runner(w))
            except diet.LookupFailed as e:
                return RedirectResponse(f"/diet?date={d}&error={_q(str(e))}#add", status_code=303)
            if res["food"]:  # 개인 영양표에 이미 있음 → Claude 없이 바로 넣는다(1개 무게를 모르면 그것만 추정)
                try:
                    note = ensure_piece(c, res["food"]["id"], unit, piece_g)
                    diet.add_meal(c, d, meal, res["food"]["id"], amount, unit, eaten=(mode != "plan"),
                                  via="plan" if mode == "plan" else "manual", piece_g=piece_g)
                except (ValueError, LookupError, diet.LookupFailed) as e:
                    return RedirectResponse(f"/diet?date={d}&error={_q(str(e))}#add", status_code=303)
                return RedirectResponse(_back_note(_date_back(d, f"meal-{meal}"), note), status_code=303)
            log.info("diet delivery: found")  # 음식 이름·값은 남기지 않는다
            return w.render(request, "diet_delivery.html", c, f=res["found"], asked=res["asked"], day=d, meal=meal,
                            amount=amount, unit=unit, piece_g=piece_g, mode=mode, MEALS=diet.MEALS, MEAL_KO=diet.MEAL_KO,
                            UNITS=diet.UNITS, UNIT_KO=diet.UNIT_KO)
        finally:
            c.close()

    @r.post("/diet/delivery/save")
    def delivery_save(request: Request, date: str = Form(""), meal: str = Form("lunch"), name: str = Form(""), asked: str = Form(""),
                      kcal: str = Form(""), carb: str = Form(""), protein: str = Form(""), fat: str = Form(""), sugar: str = Form(""),
                      serving_g: str = Form(""), amount: str = Form("1"), mode: str = Form("eaten"), liquid: str = Form(""),
                      unit: str = Form("serving"), piece_g: str = Form("")):
        c = open_conn(request)
        try:
            d = date or dt.date.today().isoformat()
            unit = unit if unit in diet.UNITS else "serving"
            try:  # 양이 틀렸으면 음식도 저장하지 않는다(1인분 무게는 add_ai_food가 다시 확인)
                try:
                    sg = float(serving_g.replace(",", "."))
                except ValueError:
                    sg = 100
                diet.to_grams({"serving_g": sg, "piece_g": None}, amount, unit, piece_g if unit == "piece" else None)
                fid = diet.add_ai_food(c, name, kcal, carb, protein, fat, sugar, serving_g, alias=asked, liquid=bool(liquid),
                                       piece_g=piece_g or None)
                note = ensure_piece(c, fid, unit, piece_g)  # 1개 무게를 비웠으면 이름으로 추정
                diet.add_meal(c, d, meal, fid, amount, unit if unit in diet.UNITS else "serving", eaten=(mode != "plan"),
                              via="plan" if mode == "plan" else "manual", piece_g=piece_g)
            except (ValueError, LookupError, diet.LookupFailed) as e:
                return RedirectResponse(f"/diet?date={d}&error={_q(str(e))}#add", status_code=303)
            return RedirectResponse(_back_note(_date_back(d, f"meal-{meal}"), note), status_code=303)
        finally:
            c.close()

    # ---- 사진 분석 (PC·폰) ----
    @r.post("/diet/photo", response_class=HTMLResponse)
    async def photo(request: Request):
        """폰 화면 JS는 줄인 사진을 본문 그대로(Content-Type: image/*) 보낸다 → 메모리에서만 읽음.
        JS가 안 될 때의 폼 전송(multipart)은 Starlette가 1 MB 넘는 파일을 임시 파일에 잠깐 두었다가 닫을 때 지운다."""
        c = open_conn(request)
        try:
            ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype.startswith("image/"):
                date, meal = request.query_params.get("date", ""), request.query_params.get("meal", "")
                buf = bytearray()
                async for chunk in request.stream():
                    buf += chunk
                    if len(buf) > diet.PHOTO_MAX_BYTES:
                        break
                data, mtype = bytes(buf), ctype
                buf = bytearray()
            else:
                form = await request.form()
                date, meal = str(form.get("date") or ""), str(form.get("meal") or "")
                # 폰은 카메라·앨범 두 칸이 같은 이름 — 고른 파일(이름 있는 것) 하나만 쓴다
                up = next((f for f in form.getlist("photo") if isinstance(f, UploadFile) and f.filename), None)
                if isinstance(up, UploadFile):
                    data = await up.read(diet.PHOTO_MAX_BYTES + 1)
                    mtype = (up.content_type or "").split(";")[0].strip().lower()
                else:
                    data, mtype = b"", ""
                await form.close()
            d = date or dt.date.today().isoformat()
            try:
                items = diet.analyze_photo(c, data, mtype, runner=_photo_runner(w))
                err = None
            except diet.PhotoError as e:
                items, err = [], str(e)
            finally:
                data = b""  # 사진은 여기서 버린다(저장하지 않음)
            log.info("diet photo: %d items, error=%s", len(items), bool(err))  # 건강 값·음식 이름은 남기지 않는다
            return w.render(request, "diet_photo.html", c, items=items, error=err, day=d,
                            meal=meal if meal in diet.MEALS else _guess_meal(), MEALS=diet.MEALS, MEAL_KO=diet.MEAL_KO,
                            foods=diet.all_foods(c))
        finally:
            c.close()

    def _serving(g) -> float | None:
        """사진에서 본 양을 1인분으로 (영양표 1인분 범위 1~3000 g)."""
        try:
            return min(max(float(g), 1), 3000)
        except (TypeError, ValueError):
            return None

    def _photo_food(c, form, i: int) -> int:
        """영양표 이름이 맞으면 그 음식. 아니면 사용자가 확인한 Claude 추정값(est_use)으로 개인 영양표(user:ai:*)에 넣는다."""
        fname = str(form.get(f"food_name{i}") or "").strip()
        try:
            return resolve_food(c, str(form.get(f"food_id{i}") or ""), fname)
        except ValueError:
            if not form.get(f"est_use{i}"):
                raise
        name = fname or str(form.get(f"pname{i}") or "").strip()
        v = {k: form.get(f"est_{k}{i}") for k in ("kcal", "carb", "protein", "fat", "sugar")}
        return diet.add_ai_food(c, name, v["kcal"], v["carb"], v["protein"], v["fat"], v["sugar"],
                                _serving(form.get(f"grams{i}")), liquid=bool(form.get(f"liquid{i}")))

    @r.post("/diet/photo/save")
    async def photo_save(request: Request):
        form = await request.form()
        c = open_conn(request)
        try:
            d = str(form.get("date") or dt.date.today().isoformat())
            meal = str(form.get("meal") or "lunch")
            n = int(str(form.get("n") or "0")) if str(form.get("n") or "0").isdigit() else 0
            saved, errors = 0, []
            for i in range(min(n, 12)):
                if not form.get(f"use{i}"):
                    continue
                try:
                    fid = _photo_food(c, form, i)
                    diet.add_meal(c, d, meal, fid, form.get(f"grams{i}"), "g", eaten=True, via="photo")
                    saved += 1
                except (ValueError, LookupError) as e:
                    errors.append(str(e))
            if errors:
                return RedirectResponse(f"/diet?date={d}&error={_q(errors[0])}#meal-{meal}", status_code=303)
            return RedirectResponse(_date_back(d, f"meal-{meal}"), status_code=303)
        finally:
            c.close()

    # ---- 지난 식사 (체중은 /weight로 옮김, v0.14.0) ----
    @r.get("/diet/log", response_class=HTMLResponse)
    def log_page(request: Request):
        c = open_conn(request)
        try:
            prof = diet.get_profile(c)
            return w.render(request, "diet_log.html", c, hist=diet.history(c, 30), MEALS=diet.MEALS, MEAL_KO=diet.MEAL_KO,
                            tg=diet.targets(prof, diet.current_weight(c)))
        finally:
            c.close()

    @r.get("/diet/week", response_class=HTMLResponse)
    def week_page(request: Request, date: str | None = None):
        c = open_conn(request)
        try:
            today = dt.date.today()
            try:
                d = min(diet.parse_date(date), today)  # 앞으로 올 주는 볼 것이 없다
            except ValueError:
                d = today
            return w.render(request, "diet_week.html", c, wk=diet.week(c, d, today))
        finally:
            c.close()

    # ---- 체중 (생활 메뉴, 사용자 지시 2026-12-10) ----
    @r.get("/weight", response_class=HTMLResponse)
    def weight_page(request: Request, days: str = "90", view: str = "both", error: str | None = None):
        c = open_conn(request)
        try:
            days = int(days) if days.isdigit() and int(days) in dict(diet.WEIGHT_RANGES) else 90
            view = view if view in ("both", *diet.SLOTS) else "both"
            prof = diet.get_profile(c) or {}
            if view == "both":
                lines = {s: diet.weight_series(c, days or None, slot=s) for s in diet.SLOTS}
                series = diet.weight_series(c, days or None)  # 요약: 아침 값(없는 날은 저녁)
            else:
                series = diet.weight_series(c, days or None, slot=view)
                lines = {view: series}
            today = dt.date.today().isoformat()
            return w.render(request, "weight.html", c, days=days, view=view, RANGES=diet.WEIGHT_RANGES, series=series,
                            chart=diet.weight_chart(lines, prof.get("target_kg")), st=diet.weight_stats(series, prof),
                            day=diet.weight_day(c, today), slot=diet.guess_slot(), SLOT_KO=diet.SLOT_KO,
                            table=diet.weight_table(c), today=today,
                            min_day=(dt.date.today() - dt.timedelta(days=diet.EDIT_DAYS)).isoformat(),
                            has_height=bool(prof.get("height_cm")), error=error)
        finally:
            c.close()

    @r.post("/diet/weights")
    @r.post("/weight")
    def add_weight(request: Request, date: str = Form(""), kg: str = Form(""), days: str = Form(""),
                   slot: str = Form(""), view: str = Form("")):
        c = open_conn(request)
        qs = "&".join(x for x in (f"days={days}" if days.isdigit() else "", f"view={view}" if view in diet.SLOTS else "") if x)
        back = "/weight" + (f"?{qs}" if qs else "")
        try:
            try:
                diet.add_weight(c, date or None, kg, slot=slot or None)
            except ValueError as e:
                sep = "&" if "?" in back else "?"
                return RedirectResponse(f"{back}{sep}error={_q(str(e))}", status_code=303)
            return RedirectResponse(back, status_code=303)
        finally:
            c.close()

    @r.post("/diet/weights/{wid}/delete")
    @r.post("/weight/{wid}/delete")
    def del_weight(request: Request, wid: int):
        c = open_conn(request)
        try:
            return run(lambda: diet.delete_weight(c, wid), "/weight#records")
        finally:
            c.close()

    # ---- 프로필 (생활 메뉴: 간단 입력 + 상세 입력) ----
    @r.get("/diet/profile")
    def old_profile(request: Request):
        open_conn(request).close()
        return RedirectResponse("/profile", status_code=301)

    @r.get("/profile", response_class=HTMLResponse)
    def profile(request: Request, saved: str | None = None, error: str | None = None, edit: str | None = None):
        c = open_conn(request)
        try:
            prof = diet.get_profile(c) or {}
            # 저장된 값이 있으면 먼저 보기 화면, '수정'(?edit=1)·오류·첫 입력이면 입력 폼 (v0.40.0)
            editing = bool(edit) or bool(error) or not prof
            cur = diet.current_weight(c)
            last = diet.recent_weights(c, 1)
            return w.render(request, "profile.html", c, prof=prof, tg=diet.targets(prof or None, cur), cur=cur,
                            last_weight=last[0] if last else None, bmi=diet.bmi(cur, prof.get("height_cm")),
                            fill=diet.profile_fill(prof, cur), st=diet.weight_stats(diet.weight_series(c, None), prof),
                            ACTIVITY_KO=diet.ACTIVITY_KO, GOAL_KO=diet.GOAL_KO, saved=saved, error=error, editing=editing,
                            today=dt.date.today().isoformat())
        finally:
            c.close()

    @r.post("/diet/profile")
    @r.post("/profile")
    async def profile_save(request: Request):
        form = await request.form()
        c = open_conn(request)
        try:
            data = {k: str(v) for k, v in form.items()}
            try:
                diet.save_profile(c, data)
                if data.get("log_weight") and data.get("weight_kg", "").strip():
                    kg = float(data["weight_kg"].replace(",", "."))
                    cur = diet.current_weight(c)
                    if cur is None or abs(cur - kg) >= 0.05:  # 바뀌었을 때만 (최근 기록값이 미리 채워져 있음)
                        diet.add_weight(c, None, kg)
            except ValueError as e:
                return RedirectResponse(f"/profile?error={_q(str(e))}", status_code=303)
            return RedirectResponse("/profile?saved=1", status_code=303)
        finally:
            c.close()

    return r


def _photo_runner(w: Web):
    """테스트는 Web에 photo_runner를 붙여 가짜 분석기를 쓴다."""
    return w.photo_runner or diet.run_claude_image


def _delivery_runner(w: Web):
    return w.delivery_runner or diet.run_claude_search


def _piece_runner(w: Web):
    return w.piece_runner or diet.run_claude_piece


def _meal_day(c, mid: int) -> str:
    row = c.execute("SELECT date FROM meals WHERE id = ?", (mid,)).fetchone()
    if not row:
        raise HTTPException(404, "식사 기록 없음")
    return row[0]


def _guess_meal(now: dt.datetime | None = None) -> str:
    h = (now or dt.datetime.now()).hour
    return "breakfast" if 4 <= h < 11 else "lunch" if h < 16 else "dinner" if h < 21 else "snack"


def _q(s: str) -> str:
    from urllib.parse import quote
    return quote(s[:200])
