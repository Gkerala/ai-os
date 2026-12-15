"""도구 모듈: 시스템 모니터(읽기 전용, F24)와 설정(F25). 개요 카드는 없다 — 필요할 때 메뉴 아래쪽 '도구'에서 연다.

시스템 모니터를 끄거나(설정) 원격 접속에서 숨기면(기본) 메뉴·화면·`/api/system`이 모두 404 — 측정도 하지 않는다.
설정은 원격에서 보기만 하고 바꾸기는 이 PC에서만."""
from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import prefs
from ..web.common import Web, is_remote

ID = "sysmon"


def router(w: Web) -> APIRouter:
    r = APIRouter()

    def guard(request: Request):
        c = w.conn()
        try:
            if not w.visible(c, request)(ID):
                raise HTTPException(404, "꺼진 도구")
        finally:
            c.close()

    @r.get("/api/system")
    def api_system(request: Request, summary: bool = False):
        guard(request)
        snap = w.sampler.snapshot()
        if summary:
            # 개요 카드용: 전체 %와 넓은 화면에서만 보이는 짧은 세부 값(메모리 GB, GPU 온도, CPU 상위 프로세스 1개)
            d, procs = snap.get("detail") or {}, snap.get("procs") or []
            top = max(procs, key=lambda p: p.get("cpu") or 0, default=None)
            short = {"mem": f"{d['mem_used_gb']}/{d['mem_total_gb']} GB" if d.get("mem_total_gb") else None,
                     "gpu": f"{d['gpu']['temp']:.0f}°C" if (d.get("gpu") or {}).get("temp") is not None else None,
                     "net": f"↑{d['net']['up_mbps']} ↓{d['net']['down_mbps']} Mbps" if d.get("net") else None,
                     "cpu": f"{top['name']} {top['cpu']}%" if top else None}
            snap = {**{k: snap.get(k) for k in ("available", "error", "at", "total")}, "short": short}
        return JSONResponse(snap, headers={"Cache-Control": "no-store"})

    @r.get("/tools/system", response_class=HTMLResponse)
    def system_view(request: Request):
        guard(request)
        c = w.conn()
        try:
            return w.render(request, "system.html", c)
        finally:
            c.close()

    @r.get("/system", include_in_schema=False)
    def system_old():  # 옛 주소 (v0.4.x 북마크·홈 화면)
        return RedirectResponse("/tools/system", status_code=308)

    @r.get("/tools/settings", response_class=HTMLResponse)
    def settings_page(request: Request, saved: str | None = None):
        c = w.conn()
        try:
            return w.render(request, "settings.html", c, items=prefs.table(c), saved=saved, can_edit=not is_remote(request))
        finally:
            c.close()

    @r.post("/tools/settings")
    def settings_save(request: Request, item: str = Form(...), what: str = Form(...), on: str = Form("0")):
        if is_remote(request):
            raise HTTPException(403, "설정은 이 PC에서만 바꿀 수 있어요")
        c = w.conn()
        try:
            prefs.set_pref(c, item, what, on == "1")
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        finally:
            c.close()
        return RedirectResponse(f"/tools/settings?saved={item}", status_code=303)

    @r.get("/more", response_class=HTMLResponse)
    def more(request: Request):
        """폰 아래 탭의 '더보기' — 탭에 없는 메뉴 목록."""
        c = w.conn()
        try:
            return w.render(request, "more.html", c)
        finally:
            c.close()

    return r
