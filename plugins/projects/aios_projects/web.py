"""프로젝트 현황: 수집(웹 시작 때·30분마다·'지금 새로 고침'·매일 브리핑)과 /projects 화면. STATE.md 읽기만(git 없음)."""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from aios import db
from aios.web.common import Web

from . import projects

ID = "projects"
TEMPLATES = Path(__file__).parent / "templates"
log = logging.getLogger("aios.projects")
_lock = threading.Lock()  # 같은 수집이 동시에 두 번 돌지 않게


def _refresh(db_path, root) -> None:
    if not _lock.acquire(blocking=False):
        return
    try:
        c = db.connect(db_path)
        try:
            projects.collect(c, Path(root) if root else None)
        except Exception:  # noqa: BLE001
            log.exception("주기 작업 실패: projects")
        finally:
            c.close()
    finally:
        _lock.release()


on_start = periodic = refresh = _refresh  # 화면이 기다리지 않게 미리 읽어 둔다 (0.11.3)


def collect(conn, settings: dict) -> None:
    """매일 브리핑(pipeline) 직전에 한 번."""
    projects.collect(conn, Path(settings.get("projects_root") or ""))


def router(w: Web) -> APIRouter:
    r = APIRouter()

    @r.get("/projects", response_class=HTMLResponse)
    def projects_page(request: Request):
        """프로젝트 현황 카드의 자세히 페이지 (F33): STATE.md에서 읽은 프로젝트 전부 + 플러그인 칸."""
        from aios.modules import project_sections
        c = w.conn()
        try:
            rows = [{"name": Path(r["path"]).name, **dict(r)} for r in c.execute("SELECT * FROM projects ORDER BY path")]
            return w.render(request, "projects.html", c, projects=rows, sections=project_sections(c))
        finally:
            c.close()

    return r
