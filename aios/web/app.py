"""웹 화면 (이 PC + Tailscale 내 기기 전용).

화면 경로는 모듈(`aios/modules/*`)이 갖고, 여기서는 접속 검사·static·서비스 워커와 개요(/)만 한다.
개요는 켜진 모듈의 카드를 모아 보여 주기만 한다 (PRD v2 F15, design.md 'v2 설계' 2절).

    .venv\\Scripts\\python scripts/web.py      → http://127.0.0.1:8765
"""
from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .. import ROOT, claude, db, jobs, prefs, sysmon, tasks
from ..config import load_settings
from .. import modules as _modules
from .common import (STATIC, TEMPLATES, Card, Web, allowed_client, allowed_host,  # noqa: F401 (테스트·스크립트가 씀)
                     is_remote, log_open, nav_info)

log = logging.getLogger("aios.web")


def overview_cards(c, w: Web, request: Request | None, period: str) -> list[Card]:
    """켜지고 (원격이면) 원격에서 보이는 모듈의 카드를 order 순으로. 카드 함수가 실패하면 그 모듈 자리에 오류 카드."""
    cache: dict = {}

    def overview(conn):
        if "ov" not in cache:
            cache["ov"] = tasks.overview(conn, period)
        return cache["ov"]

    remote = bool(request) and is_remote(request)
    ctx = {"period": period, "today": dt.date.today().isoformat(), "remote": remote, "root": w.root,
           "overview": overview}
    out: list[Card] = []
    for m in _modules.MODULES:
        if not hasattr(m, "cards") or not prefs.visible(c, m.ID, remote):
            continue
        try:
            out.extend(m.cards(c, ctx))
        except Exception as e:  # 카드 하나가 실패해도 다른 카드는 나온다
            log.exception("개요 카드 실패: %s", m.ID)
            out.append(Card(f"{m.ID}-error", "cards/error.html",
                            {"title": prefs.ITEMS.get(m.ID, (m.ID,))[0], "error": type(e).__name__}, order=99, slot="mid"))
    return sorted(out, key=lambda k: k.order)


def create_app(db_path=db.DB_PATH, runner=claude.run, guard: bool = True, opens_log: Path | None = None,
               projects_root: Path | str | None = None, env: str | None = None, sampler=None,
               run_jobs: bool = False, photo_runner=None, delivery_runner=None, piece_runner=None, calendar_writer=None,
               mail_collector=None, settings: dict | None = None) -> FastAPI:
    """run_jobs: 웹이 켜지면 jobs.start(코어·플러그인 주기 작업)를 뒤에서 돌린다. 테스트는 끔."""
    settings = {**load_settings(), **(settings or {})}  # settings: 테스트가 설정 일부를 바꿀 때
    _modules.setup(settings)
    tasks.set_areas(settings.get("task_areas"))
    w = Web(db_path=db_path, root=Path(projects_root) if projects_root else Path(settings["projects_root"]),
            env=env or settings["env"], runner=runner,
            sampler=sampler or sysmon.Sampler(),  # 테스트는 가짜(snapshot()만 있으면 됨)를 넣는다
            opens_log=opens_log, photo_runner=photo_runner, delivery_runner=delivery_runner, piece_runner=piece_runner,
            calendar_writer=calendar_writer, mail_collector=mail_collector)

    @asynccontextmanager
    async def lifespan(_app):
        t = jobs.start(w.db_path, w.root) if run_jobs else None
        yield
        if t:
            t.stop.set()

    app = FastAPI(title="ai-os", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    if guard:
        @app.middleware("http")
        async def only_my_devices(request: Request, call_next):
            if not (allowed_client(request.client.host if request.client else None)
                    and allowed_host(request.headers.get("host"))):
                return PlainTextResponse("이 PC와 Tailscale로 연결한 내 기기에서만 열 수 있어요.", status_code=403)
            return await call_next(request)

    # 폰 홈 화면 설치(PWA)용: 앱 정보·아이콘·서비스 워커
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():  # 범위가 사이트 전체(/)가 되도록 루트에서 준다
        return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, period: str = "7d"):
        log_open(w.opens_log, request.headers.get("user-agent"))
        c = w.conn()
        try:
            tasks.sync_from_mail(c)
            period = period if period in tasks.PERIOD_KO else "7d"
            cards = overview_cards(c, w, request, period)
            return w.render(request, "overview.html", c, cards=cards, period=period, today_date=dt.date.today())
        finally:
            c.close()

    @app.post("/jobs/refresh")
    def jobs_refresh(request: Request, back: str = "/"):
        """'지금 새로 고침': 주기 작업을 한 번 바로 돌린다. 이 PC에서만."""
        if is_remote(request):
            raise HTTPException(403, "이 PC에서만 할 수 있어요")
        jobs.run_all(w.db_path, w.root)
        return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/", status_code=303)

    for m in _modules.MODULES:
        if hasattr(m, "router"):
            app.include_router(m.router(w))

    return app


app = create_app(opens_log=ROOT / "logs" / "opens.jsonl", run_jobs=True)
