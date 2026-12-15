"""기록 모듈(세컨드 브레인): 보관함·그래프·새 기록·물어보기 (F7·F8·F18)."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import ask as ask_mod
from .. import claude, db, vault
from ..web.common import KIND_KO, Web

ID = "record"


def router(w: Web) -> APIRouter:
    r = APIRouter()

    @r.get("/vault", response_class=HTMLResponse)
    def vault_page(request: Request, kind: str | None = None, tag: str | None = None, q: str = ""):
        c = w.conn()
        try:
            if q.strip():
                notes = [dict(x) for x in db.search_records(c, q.strip(), limit=50)]
                for x in notes:
                    x["tags"] = vault.tags_of(c, x["id"])
            else:
                notes = vault.notes(c, kind, tag)
            return w.render(request, "vault.html", c, notes=notes, folders=vault.folders(c), tags=vault.tag_counts(c),
                            kind=kind if kind in KIND_KO else None, tag=tag, q=q.strip(), q_search=q)
        finally:
            c.close()

    @r.get("/graph", response_class=HTMLResponse)
    def graph_page(request: Request):
        c = w.conn()
        try:
            return w.render(request, "graph.html", c, graph=vault.graph(c))
        finally:
            c.close()

    @r.get("/record", response_class=HTMLResponse)
    def record_form(request: Request, saved: int | None = None):
        c = w.conn()
        try:
            recent = [x for x in vault.notes(c, limit=40) if x["kind"] in ("memo", "decision")][:20]
            return w.render(request, "record.html", c, recent=recent, all_tags=vault.tag_counts(c),
                            today=dt.date.today().isoformat(), saved=saved)
        finally:
            c.close()

    @r.post("/record")
    def record_save(kind: str = Form(...), title: str = Form(...), body: str = Form(""), date: str = Form(""),
                    source_ref: str = Form(""), tags: str = Form("")):
        if kind not in ("memo", "decision"):
            raise HTTPException(400, "kind는 memo 또는 decision")
        title = title.strip()
        if not title:
            raise HTTPException(400, "제목이 비었어요")
        try:
            day = dt.date.fromisoformat(date).isoformat() if date else dt.date.today().isoformat()
        except ValueError:
            raise HTTPException(400, "날짜는 YYYY-MM-DD") from None
        c = w.conn()
        try:
            with c:
                cur = c.execute("INSERT INTO records(kind, date, title, body, source_ref) VALUES (?, ?, ?, ?, ?)",
                                (kind, day, title, body.strip(), source_ref.strip() or "web"))
            rid = cur.lastrowid
            vault.set_tags(c, rid, vault.parse_tags(tags))
        finally:
            c.close()
        return RedirectResponse(f"/record?saved={rid}", status_code=303)

    @r.get("/record/{rid}", response_class=HTMLResponse)
    def record_view(request: Request, rid: int):
        c = w.conn()
        try:
            row = c.execute("SELECT * FROM records WHERE id = ?", (rid,)).fetchone()
            if not row:
                raise HTTPException(404, "기록 없음")
            return w.render(request, "record_view.html", c, r=dict(row), tags=vault.tags_of(c, rid),
                            related=vault.related(c, rid))
        finally:
            c.close()

    @r.post("/record/{rid}/tags")
    def record_tags(rid: int, tags: str = Form("")):
        c = w.conn()
        try:
            if not c.execute("SELECT 1 FROM records WHERE id = ?", (rid,)).fetchone():
                raise HTTPException(404, "기록 없음")
            vault.set_tags(c, rid, vault.parse_tags(tags))
        finally:
            c.close()
        return RedirectResponse(f"/record/{rid}", status_code=303)

    @r.get("/ask", response_class=HTMLResponse)
    def ask(request: Request, q: str = ""):
        result, error = None, None
        c = w.conn()
        try:
            if q.strip():
                try:
                    result = ask_mod.answer(c, q.strip(), w.runner)
                except claude.ClaudeUnavailable as e:
                    error = f"Claude를 쓸 수 없어요: {e}"
            return w.render(request, "ask.html", c, q=q, result=result, error=error)
        finally:
            c.close()

    return r
