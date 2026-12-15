"""예제 모듈: 주기 작업이 캐시에 넣은 값을 화면에서 읽기만 한다."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from aios import db, jobs
from aios.web.common import Card, Web

ID = "hello"
PREF = ("인사 (예제 플러그인)", "모듈", True, True, True)  # 이름, 묶음, 기본 켜짐, 원격 기본 보임, 끌 수 있음
TEMPLATES = Path(__file__).with_name("templates")
NAV = [{"href": "/hello", "label": "인사", "icon": "box"}]
CACHE = "hello"


def _tick(db_path, root) -> None:
    c = db.connect(db_path)
    try:
        jobs.put(c, CACHE, {"said_at": dt.datetime.now().isoformat(timespec="seconds")})
    finally:
        c.close()


on_start = _tick   # 웹이 켜질 때
periodic = _tick   # 30분마다
refresh = _tick    # '지금 새로 고침'


def cards(c, ctx) -> list[Card]:
    return [Card("hello", "hello_card.html", {"hello": jobs.get(c, CACHE)}, order=90, slot="mid")]


def project_sections(c) -> list[Card]:
    return [Card("hello-projects", "hello_section.html", {"note": "플러그인이 붙인 칸"})]


def progress_links(c, rows) -> dict:
    return {}  # 밖 목록을 세부 항목으로 옮기는 플러그인이라면 {task_id: {"href", "short", "next", "label"}}


def router(w: Web) -> APIRouter:
    r = APIRouter()

    @r.get("/hello", response_class=HTMLResponse)
    def hello_page(request: Request):
        c = w.conn()
        try:
            if not w.visible(c, request)(ID):
                raise HTTPException(404, "꺼진 모듈")
            return w.render(request, "hello_page.html", c, hello=jobs.get(c, CACHE))
        finally:
            c.close()

    return r
