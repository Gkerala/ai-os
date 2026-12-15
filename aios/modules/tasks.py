"""할 일 모듈: 칸반(요청·진행·검토·완료), 세부 항목, 진행도 (F13·F14)."""
from __future__ import annotations

import datetime as dt
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import tasks


def _links(c, rows):
    """플러그인 진행도 링크. 이름을 훅(progress_links)과 다르게 둔다 — 같으면 이 모듈도 훅으로 불린다."""
    from . import progress_links  # 모듈 목록(플러그인 포함)은 불러온 뒤에 정해진다
    return progress_links(c, rows)

from ..web.common import Card, Web

ID = "tasks"


def _back(back: str) -> str:
    """폼 처리 뒤 돌아갈 곳. 할 일 화면(/tasks, /tasks/<단계>)만 허용 — 외부 주소로 보내지 않는다.
    필터(?area=&tag=)는 유지한다."""
    u = urlsplit(back or "")
    if u.scheme or u.netloc or not (u.path == "/tasks" or u.path.removeprefix("/tasks/") in tasks.STATUSES):
        return "/tasks"
    q = [(k, v) for k, v in parse_qsl(u.query) if k in ("area", "tag")]
    return u.path + ("?" + urlencode(q) if q else "")


def _filters(c, rows: list[dict], area: str | None, tag: str | None) -> dict:
    """필터 줄에 쓸 값: 분야별 건수(태그 필터 적용 뒤), 자유 태그 목록, 지금 고른 것, 이 필터를 담은 back 꼬리."""
    area = area if area in tasks.AREA_KO else None
    tag = (tag or "").strip() or None
    by_tag = tasks.filter_tasks(rows, None, tag)
    q = urlencode([(k, v) for k, v in (("area", area), ("tag", tag)) if v])
    return {"area": area, "tag": tag, "query": ("?" + q) if q else "",
            "area_counts": {a: sum(t["area"] == a for t in by_tag) for a in tasks.AREAS},
            "tags": tasks.tag_counts(c)}


def open_tasks(c) -> tuple[list, list]:
    rows = tasks.all_tasks(c)
    opened = [t for t in rows if t["status"] != "done"]
    # 진행·검토 중인 것 먼저, 그다음 마감 빠른 순
    opened.sort(key=lambda t: ({"doing": 0, "review": 1}.get(t["status"], 2), t["due"] or "9999", t["created_at"]))
    return rows, opened


def cards(c, ctx) -> list[Card]:
    ov = ctx["overview"](c)
    rows, opened = open_tasks(c)
    doing = [t for t in opened if t["status"] == "doing"]
    return [
        Card("completion", "cards/completion.html", {"ov": ov}, order=10, slot="top"),
        Card("board", "cards/board.html", {"ov": ov}, order=20, slot="top"),
        Card("pipeline", "cards/pipeline.html", {"ov": ov}, order=30, slot="top"),
        Card("mytasks", "cards/mytasks.html", {"open_tasks": opened, "today": ctx["today"]}, order=50, slot="stack"),
        Card("progress", "cards/progress.html",
             {"progress_cards": tasks.progress_cards(doing, _links(c, rows))}, order=60, slot="mid"),
    ]


def router(w: Web) -> APIRouter:
    r = APIRouter()

    @r.get("/tasks", response_class=HTMLResponse)
    def task_board(request: Request, error: str | None = None, area: str | None = None, tag: str | None = None):
        c = w.conn()
        try:
            tasks.sync_from_mail(c)
            all_rows = tasks.all_tasks(c)
            f = _filters(c, all_rows, area, tag)
            rows = tasks.filter_tasks(all_rows, f["area"], f["tag"])
            cols = {s: [t for t in rows if t["status"] == s] for s in tasks.STATUSES}
            done = tasks.group_done(cols["done"])  # 완료 칸: 분야별 묶음, 최근 7일, 메일 처리는 접기
            return w.render(request, "tasks.html", c, cols=cols, done=done, f=f,
                            today=dt.date.today().isoformat(), error=error)
        finally:
            c.close()

    @r.get("/tasks/stats", response_class=HTMLResponse)
    def task_stats(request: Request, period: str = "7d"):
        """처리율·보드·진행 단계 카드의 자세히 페이지 (F33). /tasks/{stage}보다 먼저 등록해야 한다."""
        c = w.conn()
        try:
            tasks.sync_from_mail(c)
            ov = tasks.overview(c, period)
            return w.render(request, "tasks_stats.html", c, ov=ov, lists=tasks.stats_lists(c, ov["period"]),
                            periods=tasks.PERIOD_KO, today=dt.date.today().isoformat())
        finally:
            c.close()

    @r.get("/progress", response_class=HTMLResponse)
    def progress_page(request: Request):
        """진행도 카드의 자세히 페이지 (F33): 진행·검토 중 할 일 전부의 세부 항목 진행도."""
        c = w.conn()
        try:
            rows, opened = open_tasks(c)
            active = [t for t in opened if t["status"] in ("doing", "review")]
            pcs = tasks.progress_cards(active, _links(c, rows))
            status = {t["id"]: t["status"] for t in active}
            for p in pcs:
                p["status"] = status.get(p["task_id"])
            return w.render(request, "progress_page.html", c, progress_cards=pcs)
        finally:
            c.close()

    @r.get("/tasks/{stage}", response_class=HTMLResponse)
    def task_stage(request: Request, stage: str, area: str | None = None, tag: str | None = None):
        """단계 하나만 보는 화면 (개요 '진행 단계'에서 누르면 여기로). 완료는 기간 제한 없이 분야별 묶음."""
        if stage not in tasks.STATUSES:
            raise HTTPException(404, "없는 단계")
        c = w.conn()
        try:
            tasks.sync_from_mail(c)
            all_rows = tasks.all_tasks(c)
            f = _filters(c, all_rows, area, tag)
            rows = tasks.filter_tasks(all_rows, f["area"], f["tag"])
            counts = {s: sum(t["status"] == s for t in rows) for s in tasks.STATUSES}
            items = [t for t in rows if t["status"] == stage]
            done = None
            if stage == "done":
                items.sort(key=lambda t: t["updated_at"], reverse=True)
                items = items[:300]
                done = tasks.group_done(items, recent_days=None)
            else:
                items.sort(key=lambda t: (t["due"] or "9999", t["created_at"]))
            return w.render(request, "tasks_stage.html", c, stage=stage, items=items, counts=counts, done=done, f=f,
                            today=dt.date.today().isoformat())
        finally:
            c.close()

    @r.post("/tasks")
    def task_add(title: str = Form(...), due: str = Form(""), status: str = Form("todo"), back: str = Form("/tasks"),
                 area: str = Form("etc"), tags: str = Form("")):
        if status not in tasks.STATUSES or status == "done":
            raise HTTPException(400, "단계는 요청·진행·검토 중 하나")
        if area not in tasks.AREA_KO or area == "mail":  # '메일'은 메일 동기화만 붙인다
            raise HTTPException(400, "분야는 " + ", ".join(v for k, v in tasks.AREA_KO.items() if k != "mail") + " 중 하나")
        c = w.conn()
        try:
            tid = tasks.add(c, title, due or None, area=area, tags=tasks.parse_tags(tags))
            if status != "todo":
                tasks.move(c, tid, status)
        except ValueError as e:
            raise HTTPException(400, str(e) if "제목" in str(e) else "마감은 YYYY-MM-DD") from None
        finally:
            c.close()
        return RedirectResponse(_back(back), status_code=303)

    @r.post("/tasks/{tid}/tags")
    def task_tags(tid: int, area: str = Form(...), tags: str = Form(""), back: str = Form("/tasks")):
        """카드의 '태그' 펼침: 분야(1개)와 자유 태그를 통째로 바꾼다."""
        if area not in tasks.AREA_KO:
            raise HTTPException(400, "분야는 " + ", ".join(tasks.AREA_KO.values()) + " 중 하나")
        c = w.conn()
        try:
            ok = tasks.set_tags(c, tid, area, tasks.parse_tags(tags))
        finally:
            c.close()
        if not ok:
            raise HTTPException(404, "할 일 없음")
        return RedirectResponse(f"{_back(back)}#task-{tid}", status_code=303)

    @r.post("/tasks/{tid}/edit")
    def task_edit(tid: int, title: str = Form(...), due: str = Form(""), back: str = Form("/tasks")):
        """카드의 '수정' 펼침: 제목·마감 고치기(마감 비우면 없앰)."""
        c = w.conn()
        try:
            ok = tasks.edit(c, tid, title, due or None)
        except ValueError as e:
            raise HTTPException(400, str(e) if "제목" in str(e) else "마감은 YYYY-MM-DD") from None
        finally:
            c.close()
        if not ok:
            raise HTTPException(404, "할 일 없음")
        return RedirectResponse(f"{_back(back)}#task-{tid}", status_code=303)

    @r.post("/tasks/{tid}/move")
    def task_move(tid: int, status: str = Form(...), back: str = Form("/tasks")):
        c = w.conn()
        try:
            ok = tasks.move(c, tid, status)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        finally:
            c.close()
        if not ok:
            raise HTTPException(404, "할 일 없음")
        return RedirectResponse(_back(back), status_code=303)

    @r.post("/tasks/{tid}/delete")
    def task_delete(tid: int, back: str = Form("/tasks")):
        """직접 넣은 할 일 지우기(처리율·완료 수에 안 남음). 메일 할 일은 404."""
        c = w.conn()
        try:
            ok = tasks.delete(c, tid)
        finally:
            c.close()
        if not ok:
            raise HTTPException(404, "지울 수 있는 할 일 없음 (메일 할 일은 메일 화면에서 처리)")
        return RedirectResponse(_back(back), status_code=303)

    # 세부 항목: 추가·체크/해제·삭제 → 같은 화면의 그 카드로
    @r.post("/tasks/{tid}/items")
    def item_add(tid: int, title: str = Form(...), back: str = Form("/tasks")):
        c = w.conn()
        try:
            tasks.add_item(c, tid, title)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except LookupError:
            raise HTTPException(404, "할 일 없음") from None
        finally:
            c.close()
        return RedirectResponse(f"{_back(back)}#task-{tid}", status_code=303)

    @r.post("/tasks/items/{iid}/{action}")
    def item_change(iid: int, action: str, back: str = Form("/tasks")):
        if action not in ("toggle", "delete"):
            raise HTTPException(404, "없는 동작")
        c = w.conn()
        try:
            tid = (tasks.toggle_item if action == "toggle" else tasks.delete_item)(c, iid)
        finally:
            c.close()
        if tid is None:
            raise HTTPException(404, "세부 항목 없음")
        return RedirectResponse(f"{_back(back)}#task-{tid}", status_code=303)

    return r
