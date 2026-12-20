"""습관 모듈: 매일 반복 항목 체크·수치, 연속·달성률 (F20~F23)."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from aios import prefs
from . import diet, habits, nutrients, supplements
from aios.web.common import Card, Web

ID = "habits"
PREF = ("습관", "모듈", True, True, True)
TEMPLATES = Path(__file__).parent / "templates"  # 건강 플러그인 템플릿 전부


def _back(back: str) -> str:
    """처리 뒤 돌아갈 곳: 개요·습관·영양제 화면만."""
    return back if back in ("/", "/habits", "/supplements") else "/habits"


def _hide_diet(rows: list[dict], diet_visible: bool) -> list[dict]:
    """식단이 꺼졌거나 원격에서 숨겨졌으면 식단이 채우는 습관도 안 보인다 (건강 데이터, CLAUDE.md 2절)."""
    return rows if diet_visible else [h for h in rows if h["source"] == "manual"]


def cards(c, ctx) -> list[Card]:
    t = dt.date.fromisoformat(ctx["today"])
    items = _hide_diet(habits.today_list(c, t), prefs.visible(c, "diet", ctx["remote"]))
    for h in items:
        h["streak"] = habits.stats(c, h, t)["streak"]
    return [Card("habits", "cards/habits.html", {"items": items, "today": ctx["today"]}, order=58, slot="mid")]


def router(w: Web) -> APIRouter:
    r = APIRouter()

    def guard(c, request):
        if not w.visible(c, request)(ID):
            raise HTTPException(404, "꺼진 모듈")

    @r.get("/habits", response_class=HTMLResponse)
    def page(request: Request, edit: int | None = None, error: str | None = None):
        c = w.conn()
        try:
            guard(c, request)
            t = dt.date.today()
            rows = _hide_diet(habits.all_habits(c), w.visible(c, request)("diet"))
            for h in rows:
                h["stats"] = habits.stats(c, h, t)
                h["days_label"] = habits.days_label(h["days"], h.get("every"))
                h["next_due"] = habits.next_due(h, t)
                h["due_today"] = habits.due_on(h, t)
                lg = next((g for g in h["stats"]["grid"] if g["date"] == t.isoformat()), None)
                h["today_value"] = lg["value"] if lg else None
            # 넓은 화면에서 습관 카드 안에 묶인 영양제를 보인다 (영양제 모듈이 보일 때만)
            supp: dict[int, list[dict]] = {}
            if w.visible(c, request)("supplements"):
                for sp in supplements.all_supplements(c, t):
                    if sp["habit_id"]:
                        supp.setdefault(sp["habit_id"], []).append(sp)
            hf = nutrients.habit_foods(c)
            for h in rows:
                h["supps"] = supp.get(h["id"], [])
                h["food"] = hf.get(h["id"])
            week = [(t - dt.timedelta(days=k)).isoformat() for k in range(habits.EDIT_DAYS, -1, -1)]
            return w.render(request, "habits.html", c, rows=rows, archived=habits.all_habits(c, archived=True),
                            today=t.isoformat(), week=week, edit=edit, error=error, DAY_KO=habits.DAY_KO,
                            NUT=nutrients.INFO, ALL_KEYS=nutrients.ALL_KEYS, GROUP_KO=nutrients.GROUP_KO, fmt=nutrients.fmt,
                            foods=diet.all_foods(c) if w.visible(c, request)("diet") else [],
                            VALUE_UNITS=nutrients.VALUE_UNITS)
        finally:
            c.close()

    def run(fn, back="/habits"):
        try:
            fn()
        except LookupError:
            raise HTTPException(404, "습관 없음") from None
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return RedirectResponse(back, status_code=303)

    @r.post("/habits")
    async def add(request: Request):
        form = await request.form()
        c = w.conn()
        try:
            guard(c, request)
            return run(lambda: habits.add(c, form.get("title", ""), form.get("kind", "check"), form.get("unit"),
                                          form.get("target"), habits.parse_days(form.getlist("days")),
                                          every=habits.parse_every(form.get("every")), start_on=form.get("start_on") or None))
        finally:
            c.close()

    @r.post("/habits/{hid}/edit")
    async def edit(request: Request, hid: int):
        form = await request.form()
        c = w.conn()
        try:
            guard(c, request)

            def go():
                if not habits.update(c, hid, form.get("title", ""), form.get("kind", "check"), form.get("unit"),
                                     form.get("target"), habits.parse_days(form.getlist("days")),
                                     every=habits.parse_every(form.get("every")), start_on=form.get("start_on") or None):
                    raise LookupError
            return run(go, f"/habits#habit-{hid}")
        finally:
            c.close()

    @r.post("/habits/{hid}/log")
    def log(request: Request, hid: int, date: str = Form(""), value: str = Form(""), back: str = Form("/habits")):
        c = w.conn()
        try:
            guard(c, request)
            dest = _back(back)
            return run(lambda: habits.log(c, hid, date or None, value if value != "" else None),
                       dest + ("#habits" if dest == "/" else f"#habit-{hid}"))
        finally:
            c.close()

    @r.post("/habits/{hid}/food")
    async def food(request: Request, hid: int):
        """습관으로 먹는 음식(예: 우유 300 ml) — 체크한 날 식단의 영양소 섭취에 더한다."""
        form = await request.form()
        c = w.conn()
        try:
            guard(c, request)
            if form.get("clear") == "1":
                return run(lambda: nutrients.clear_habit_food(c, hid), f"/habits#habit-{hid}")
            return run(lambda: nutrients.set_habit_food(c, hid, form.get("food_name", ""), form.get("grams"),
                                                        nutrients.parse_form(form, nutrients.ALL_KEYS)), f"/habits#habit-{hid}")
        finally:
            c.close()

    @r.post("/habits/{hid}/{action}")
    def change(request: Request, hid: int, action: str):
        if action not in ("archive", "restore", "up", "down"):
            raise HTTPException(404, "없는 동작")
        c = w.conn()
        try:
            guard(c, request)

            def go():
                if action in ("up", "down"):
                    if not habits.get(c, hid):
                        raise LookupError
                    habits.move(c, hid, -1 if action == "up" else 1)
                elif not habits.set_archived(c, hid, action == "archive"):
                    raise LookupError
            return run(go)
        finally:
            c.close()

    @r.post("/tasks/{tid}/to-habit")
    def task_to_habit(request: Request, tid: int):
        """칸반 카드를 습관으로 옮기기 (F23): 같은 제목의 매일 체크형 습관을 만들고 카드는 완료로."""
        c = w.conn()
        try:
            guard(c, request)
            box = {}
            resp = run(lambda: box.update(hid=habits.from_task(c, tid)))
            return RedirectResponse(f"/habits?edit={box['hid']}#habit-{box['hid']}", status_code=303) if box else resp
        finally:
            c.close()

    return r


def nav_info(c, visible) -> dict:
    """왼쪽 메뉴 숫자 배지(base.html의 nav.habits_left·nav.supp_low)."""
    return {"habits_left": habits.left_today(c) if visible("habits") else 0,
            "supp_low": supplements.low_count(c) if visible("supplements") else 0}
