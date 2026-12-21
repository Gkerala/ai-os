"""복원 프로젝트 모듈: restore/<폴더>의 STATE·improvements·CHANGELOG를 캐시로 읽고 (F19·T22·T23),
진행 중 [복원·개선] 할 일의 세부 항목으로 improvements.md를 한 방향 동기화한다.

웹을 켤 때 + 30분마다 + '지금 새로 고침'. 화면 요청 중에는 restore 폴더를 읽지 않는다 — 캐시만.
연동 형식은 docs/dev-flow/integrations.md.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from aios import db, jobs, tasks
from aios.web.common import Card, Web

from . import restore_status

ID = "restore"
TEMPLATES = Path(__file__).with_name("templates")
NAV_GROUPS = {"progress": ["/restore"]}  # /restore/<폴더>는 왼쪽 메뉴 '진행' 묶음으로 표시
ITEM_SOURCES = {"restore": ("개선 목록", "복원 프로젝트 improvements.md에서 옴")}
# PREF·NAV 없음: 끌 수 없고(예전과 같음), 화면은 '진행' 묶음(/projects 아래 칸, 진행도 카드 링크)으로 들어간다

log = logging.getLogger("aios_restore.restore")
_lock = threading.Lock()


# ---------- 주기 작업 ----------
def scan_restore(root: Path | str) -> dict:
    """restore 아래 프로젝트마다 상세(개선 목록·CHANGELOG 포함)와 짧은 이름."""
    base = restore_status.restore_dir(root)
    out = {}
    if base is None or not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        if not d.is_dir():
            continue
        info = restore_status.detail(root, d.name)
        if info:
            info["short"] = restore_status.short_name(info["title"], d.name)
            out[d.name] = info
    return out


def sync_restore_items(c: sqlite3.Connection, projects: dict) -> int:
    """진행 중 [복원·개선] 할 일 ↔ 프로젝트 짝마다 improvements.md 항목을 세부 항목(source='restore')으로.
    파일 → DB 한 방향: 상태가 바뀌면 done을 바꾸고, 파일에서 사라진 항목은 지운다. 손으로 넣은 항목은 건드리지 않는다."""
    links = restore_status.match_projects(projects, tasks.all_tasks(c))
    n = 0
    now = jobs._now()
    with c:
        for tid, p in links.items():
            seen = set()
            for i in p["improvements"]:
                ref = f"{p['name']}:{i['id']}"
                seen.add(ref)
                title = f"{i['id']} {i['title']}"
                done = 1 if i["kind"] == "done" else 0
                cur = c.execute("UPDATE task_items SET title = ?, done = ? WHERE task_id = ? AND ext_ref = ?",
                                (title, done, tid, ref))
                if not cur.rowcount:
                    c.execute("INSERT INTO task_items(task_id, title, done, created_at, source, ext_ref) "
                              "VALUES (?, ?, ?, ?, 'restore', ?)", (tid, title, done, now, ref))
                n += 1
            for (iid, ref) in c.execute("SELECT id, ext_ref FROM task_items WHERE task_id = ? AND source = 'restore'",
                                        (tid,)).fetchall():
                if ref not in seen:
                    c.execute("DELETE FROM task_items WHERE id = ?", (iid,))
    return n


def run_restore(c: sqlite3.Connection, root: Path | str) -> None:
    try:
        projects = scan_restore(root)
    except OSError as e:
        jobs.put(c, "restore", jobs.get(c, "restore")["data"] or {}, f"{type(e).__name__}: {e}")
        return
    jobs.put(c, "restore", projects)
    sync_restore_items(c, projects)


def refresh_restore(db_path, root: Path | str) -> None:
    """restore 캐시 한 번. 동시에 두 번 돌지 않는다."""
    if not _lock.acquire(blocking=False):
        return
    try:
        c = db.connect(db_path)
        try:
            run_restore(c, root)
        except Exception:  # noqa: BLE001
            log.exception("주기 작업 실패: restore")
        finally:
            c.close()
    finally:
        _lock.release()


on_start = periodic = refresh = refresh_restore


# ---------- 화면 ----------
def progress_links(c, rows) -> dict:
    """진행도 카드: 짝이 맞는 [복원·개선] 할 일 → /restore/<폴더>."""
    links = restore_status.match_projects(jobs.get(c, "restore")["data"] or {}, rows)
    return {tid: {**p, "href": f"/restore/{p['name']}", "label": "개선 목록"} for tid, p in links.items()}


def project_sections(c) -> list[Card]:
    cache = jobs.get(c, "restore")
    restore = sorted((cache["data"] or {}).values(), key=lambda p: p.get("title", ""))
    return [Card("restore-all", "restore_section.html", {"restore": restore, "fetched_at": cache["fetched_at"]})]


def router(w: Web) -> APIRouter:
    r = APIRouter()

    @r.get("/restore/{name}", response_class=HTMLResponse)
    def restore_view(request: Request, name: str):
        """복원 프로젝트 하나: 개선 진행도, 개선 목록, CHANGELOG(한 일 기록). restore 아래 실제 폴더 이름만 받는다."""
        c = w.conn()
        try:
            cache = jobs.get(c, "restore")
            info = (cache["data"] or {}).get(name)
            if not info:
                raise HTTPException(404, "없는 복원 프로젝트")
            return w.render(request, "restore_view.html", c, proj=info, fetched_at=cache["fetched_at"])
        finally:
            c.close()

    return r
