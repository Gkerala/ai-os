"""시스템 모니터 화면(읽기 전용, F24). 개요 카드는 없다 — 메뉴 아래쪽 '도구'에서 연다.

끄거나(설정) 원격 접속에서 숨기면(기본) 메뉴·화면·`/api/system`이 모두 404 — 측정도 하지 않는다."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from aios.web.common import Web

from . import sysmon

ID = "sysmon"
PREF = ("시스템 모니터", "도구", True, False, True)  # 원격 기본 숨김 (PRD v2 F24)
TEMPLATES = Path(__file__).parent / "templates"
JS = Path(__file__).parent / "sysmon.js"
_sampler: sysmon.Sampler | None = None


def _snapshot(w: Web) -> dict:
    """테스트는 w.sampler에 가짜를 넣는다. 없으면 실제 측정기를 처음 쓸 때 하나 만든다."""
    global _sampler
    if w.sampler is not None:
        return w.sampler.snapshot()
    _sampler = _sampler or sysmon.Sampler()
    return _sampler.snapshot()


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
        snap = _snapshot(w)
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

    @r.get("/tools/system/sysmon.js", include_in_schema=False)
    def system_js():
        return FileResponse(JS, media_type="text/javascript")

    @r.get("/system", include_in_schema=False)
    def system_old():  # 옛 주소 (v0.4.x 북마크·홈 화면)
        return RedirectResponse("/tools/system", status_code=308)

    return r
