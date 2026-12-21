"""도구 모듈: 설정(F25)과 폰의 '더보기'. 개요 카드는 없다. 시스템 모니터는 plugins/sysmon.

설정은 원격에서 보기만 하고 바꾸기는 이 PC에서만."""
from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import prefs
from ..web.common import Web, is_remote

ID = "tools"


def router(w: Web) -> APIRouter:
    r = APIRouter()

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
