"""영양제 모듈: 알약별 남은 수(모름 포함)·습관 연결 (사용자 지시 2026-12-10)."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import habits, nutrients, supplements
from aios.web.common import Web

ID = "supplements"
PREF = ("영양제", "모듈", True, True, True)  # 건강 데이터 — 원격 보임을 끌 수 있음


def router(w: Web) -> APIRouter:
    r = APIRouter()

    def guard(c, request):
        if not w.visible(c, request)(ID):
            raise HTTPException(404, "꺼진 모듈")

    @r.get("/supplements", response_class=HTMLResponse)
    def page(request: Request, edit: int | None = None):
        c = w.conn()
        try:
            guard(c, request)
            t = dt.date.today()
            rows = supplements.all_supplements(c, t)
            groups: list[dict] = []
            for s in rows:
                key = s["habit_id"]
                if not groups or groups[-1]["habit_id"] != key:
                    groups.append({"habit_id": key, "title": s["habit_title"], "archived": s["habit_archived"],
                                   "days": habits.days_label(s["habit_days"], s.get("habit_every")) if s["habit_days"] else None,
                                   "kind": s["habit_kind"], "taken": s["taken_today"], "pills": []})
                groups[-1]["pills"].append(s)
            return w.render(request, "supplements.html", c, groups=groups, count=len(rows),
                            habit_list=habits.all_habits(c), edit=edit, today=t.isoformat(),
                            low_days=supplements.LOW_DAYS, nut=nutrients.all_supplement_nutrients(c),
                            NUT=nutrients.INFO, SUPP_KEYS=nutrients.SUPP_KEYS, GROUP_KO=nutrients.GROUP_KO,
                            fmt=nutrients.fmt, today_intake=nutrients.intake(c, t.isoformat(), 1, nutrients.profile_sex(c)))
        finally:
            c.close()

    def run(fn, back="/supplements"):
        try:
            fn()
        except LookupError:
            raise HTTPException(404, "영양제 없음") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return RedirectResponse(back, status_code=303)

    @r.post("/supplements")
    async def add(request: Request):
        f = await request.form()
        c = w.conn()
        try:
            guard(c, request)
            def go():
                amounts = nutrients.parse_form(f)  # 먼저 확인해서 성분이 틀리면 영양제도 넣지 않는다
                sid = supplements.add(
                    c, f.get("name", ""), f.get("brand"), f.get("per_dose") or 1, f.get("unit") or "알",
                    supplements.parse_remaining(f.get("remaining"), f.get("unknown") == "1"), f.get("habit_id"), f.get("timing"))
                nutrients.set_supplement(c, sid, amounts)
            return run(go)
        finally:
            c.close()

    @r.post("/supplements/{sid}/{action}")
    async def change(request: Request, sid: int, action: str):
        if action not in ("edit", "count", "refill", "delete"):
            raise HTTPException(404, "없는 동작")
        f = await request.form()
        c = w.conn()
        try:
            guard(c, request)

            def go():
                if action == "edit":
                    amounts = nutrients.parse_form(f)
                    ok = supplements.update(c, sid, f.get("name", ""), f.get("brand"), f.get("per_dose") or 1,
                                            f.get("unit") or "알", f.get("habit_id"), f.get("timing"))
                    if ok:
                        nutrients.set_supplement(c, sid, amounts)
                elif action == "count":
                    ok = supplements.set_remaining(c, sid, supplements.parse_remaining(f.get("remaining"), f.get("unknown") == "1"))
                elif action == "refill":
                    ok = supplements.refill(c, sid, f.get("amount")) is not None
                else:
                    ok = supplements.delete(c, sid)
                if not ok:
                    raise LookupError
            return run(go, "/supplements" if action == "delete" else f"/supplements#supp-{sid}")
        finally:
            c.close()

    return r
