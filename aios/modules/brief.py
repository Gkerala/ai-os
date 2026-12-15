"""브리핑 모듈: 오늘 브리핑, 놓친 일, 프로젝트(복원) 상세 (F1~F6, F19)."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import jobs, tasks
from ..brief import build, mailview
from ..collect import calendar
from ..google_auth import AuthError
from ..web.common import Card, Web

ID = "brief"


def cards(c, ctx) -> list[Card]:
    return [Card("missed", "cards/missed.html", {"ov": ctx["overview"](c)}, order=40, slot="top"),
            Card("brief", "cards/brief.html", {"b": build.live(c)}, order=90, slot="brief")]  # 메일 칸은 지금 DB 기준


def router(w: Web) -> APIRouter:
    r = APIRouter()

    @r.get("/brief", response_class=HTMLResponse)
    def brief_page(request: Request):
        """오늘 브리핑 전체 + 놓친 일 카드 (F5). 개요의 브리핑 영역과 같은 카드."""
        c = w.conn()
        try:
            tasks.sync_from_mail(c)
            ctx = {"overview": lambda conn: tasks.overview(conn, "7d")}
            return w.render(request, "brief_page.html", c, cards=cards(c, ctx))
        finally:
            c.close()

    @r.get("/brief/missed", response_class=HTMLResponse)
    def missed_page(request: Request):
        """놓친 일 전체 (F6) — 메뉴 '놓친 일'이 오는 곳."""
        c = w.conn()
        try:
            tasks.sync_from_mail(c)
            return w.render(request, "missed.html", c, items=tasks.overview(c, "7d")["missed"])
        finally:
            c.close()

    @r.get("/mail", response_class=HTMLResponse)
    def mail_page(request: Request, label: str = "reply_needed", period: str = "7d", account: str | None = None,
                  moved: str | None = None):
        """메일 6칸 (F36). DB만 읽고, Gmail 쪽은 아무것도 바꾸지 않는다."""
        c = w.conn()
        try:
            return w.render(request, "mail.html", c, m=mailview.page(c, label, period, account),
                            moved=moved if moved in mailview.LABELS else None, fetch=jobs.mail_fetch_status(c))
        finally:
            c.close()

    def collector():
        if w.mail_collector:
            return w.mail_collector
        from ..google_auth import load_accounts
        from ..pipeline import collect_mail
        return lambda conn: collect_mail(conn, load_accounts())

    def classifier(conn):
        """매일 브리핑과 같은 분류(claude -p, brief/schema.json, 6칸). 아직 칸이 없는 메일만 보낸다."""
        from ..brief import classify
        return classify.classify_pending(conn, w.runner)

    @r.post("/mail/fetch")
    def mail_fetch(request: Request):
        """'새 메일 받기': 뒤에서 메일을 받고(읽기 전용) 이어서 미분류 메일만 분류한다(claude -p — 사용자 결정 2026-12-14).
        이미 하는 중이면 새로 시작하지 않는다.
        화면 스크립트는 JSON을, 스크립트 없는 폼은 /mail로 돌아가 받는 중 표시를 본다."""
        c = w.conn()  # 먼저 열어 스키마를 올려 둔다(뒤의 받기 스레드와 마이그레이션이 겹치지 않게)
        try:
            started = jobs.start_mail_fetch(w.db_path, collector(), classifier)
            if "application/json" in request.headers.get("accept", ""):
                return {"started": started, **jobs.mail_fetch_status(c)}
        finally:
            c.close()
        return RedirectResponse("/mail", status_code=303)

    @r.get("/mail/fetch/status")
    def mail_fetch_status():
        c = w.conn()
        try:
            return jobs.mail_fetch_status(c)
        finally:
            c.close()

    @r.get("/mail/{account}/{mail_id}", response_class=HTMLResponse)
    def mail_detail(request: Request, account: str, mail_id: str):
        """메일 상세 (F39): 저장된 본문. 외국어 메일은 화면이 번역을 따로 불러 먼저 보인다. Gmail·네이버는 건드리지 않는다."""
        c = w.conn()
        try:
            try:
                m = mailview.detail(c, account, mail_id)
            except LookupError:
                raise HTTPException(404, "메일 없음") from None
            return w.render(request, "mail_detail.html", c, m=m)
        finally:
            c.close()

    @r.post("/mail/{account}/{mail_id}/translate")
    def mail_translate(account: str, mail_id: str):
        """외국어 메일 번역 (F39, CLAUDE.md 2절 예외): 이 메일 한 통의 제목·본문만 claude -p로. 결과는 메모리에만."""
        from .. import claude
        c = w.conn()
        try:
            try:
                return mailview.translate(c, account, mail_id, w.runner, cache_key=str(w.db_path))
            except LookupError:
                raise HTTPException(404, "메일 없음") from None
            except mailview.NotForeign as e:
                return JSONResponse({"error": str(e)}, status_code=400)
            except claude.ClaudeUnavailable:  # 메시지에 번역된 글자가 섞일 수 있어 돌려주지 않는다
                return JSONResponse({"error": "지금은 번역할 수 없어요 (Claude 사용 한도나 실행 문제). 원문을 보세요."},
                                    status_code=503)
            except ValueError as e:
                return JSONResponse({"error": f"번역에 실패했어요 — {e}. 다시 시도하거나 원문을 보세요."}, status_code=502)
        finally:
            c.close()

    @r.post("/mail/label")
    def mail_relabel(account: str = Form(...), id: str = Form(...), label: str = Form(...),
                     tab: str = Form("reply_needed"), period: str = Form("7d"), acc: str = Form("")):
        """메일 행의 칸 고르기: ai-os 화면의 칸만 바꾼다(Gmail 라벨은 그대로). 사람이 고친 칸은 다시 분류해도 유지."""
        c = w.conn()
        try:
            res = mailview.relabel(c, account, id, label)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except LookupError:
            raise HTTPException(404, "메일 없음") from None
        finally:
            c.close()
        q = urlencode([("label", tab if tab in mailview.LABELS or tab == "none" else "reply_needed"),
                       ("period", period if period in mailview.PERIODS else "7d")]
                      + ([("account", acc)] if acc else []) + [("moved", res["to"])])
        return RedirectResponse(f"/mail?{q}", status_code=303)

    @r.post("/mail/replied")
    def mail_replied(account: str = Form(...), id: str = Form(...), back: str = Form("mail"),
                     tab: str = Form("reply_needed"), period: str = Form("7d"), acc: str = Form("")):
        """'답장함'·'확인함': ai-os DB에 처리했다고 표시(replied=1)하고 연결된 할 일을 완료로. Gmail은 그대로."""
        c = w.conn()
        try:
            mailview.mark_replied(c, account, id)
        except LookupError:
            raise HTTPException(404, "메일 없음") from None
        finally:
            c.close()
        if back in ("/", "/brief"):
            return RedirectResponse(back + "#reply", status_code=303)
        q = urlencode([("label", tab if tab in mailview.LABELS or tab == "none" else "reply_needed"),
                       ("period", period if period in mailview.PERIODS else "7d")] + ([("account", acc)] if acc else []))
        return RedirectResponse(f"/mail?{q}", status_code=303)

    @r.get("/calendar", response_class=HTMLResponse)
    def calendar_page(request: Request, days: int = 7, error: str | None = None, added: str | None = None,
                      edited: str | None = None):
        """오늘 일정 카드의 자세히 페이지 (F33): DB에 모인 일정을 오늘부터 날짜별로 + 일정 추가 폼(2026-12-14)."""
        c = w.conn()
        try:
            days = days if days in (7, 14, 30) else 7
            return w.render(request, "calendar.html", c, groups=calendar.upcoming(c, days=days), days=days,
                            roles=_google_roles(), error=error, added=added, edited=edited, today=dt.date.today().isoformat())
        finally:
            c.close()

    @r.post("/calendar/events")
    def calendar_add(request: Request, title: str = Form(""), date: str = Form(""), start: str = Form(""), end: str = Form(""),
                     location: str = Form(""), role: str = Form(""), days: str = Form("7")):
        """사용자가 폼에 넣은 일정만 기본 캘린더에 만든다(지우기 없음, 고치기는 calendar_edit). 로그에 제목·시각을 남기지 않는다."""
        back = f"/calendar?days={days if days in ('7', '14', '30') else '7'}"
        roles = _google_roles()
        role = role if role in roles else (roles[0] if roles else "")
        c = w.conn()
        try:
            try:
                if not role:
                    raise ValueError("연결된 Google 계정이 없어요")
                body = calendar.event_body(title, date, start, end, location)
                svc = (w.calendar_writer or _calendar_writer)(role)
                calendar.add_event(c, role, svc, body)
            except (ValueError, AuthError) as e:
                return RedirectResponse(f"{back}&error={quote(str(e)[:300])}#add", status_code=303)
            except Exception as e:  # noqa: BLE001 — Google API 오류
                return RedirectResponse(f"{back}&error={quote('일정을 만들지 못했어요: ' + type(e).__name__)}#add", status_code=303)
            return RedirectResponse(f"{back}&added={quote(date)}#calendar-all", status_code=303)
        finally:
            c.close()

    @r.post("/calendar/events/edit")
    def calendar_edit(request: Request, id: str = Form(""), account: str = Form(""), title: str = Form(""), date: str = Form(""), start: str = Form(""),
                      end: str = Form(""), location: str = Form(""), days: str = Form("7")):
        """사용자가 화면에서 고친 일정만 patch(제목·날짜·시각·장소, 초대 메일 없음). 취소·삭제는 없음. 로그에 제목·시각을 남기지 않는다."""
        back = f"/calendar?days={days if days in ('7', '14', '30') else '7'}"
        c = w.conn()
        try:
            # 같은 캘린더가 두 계정에 함께 보이면 id가 겹칠 수 있어 계정까지 맞춘다
            row = c.execute("SELECT * FROM events WHERE id = ? AND account = ?", (id, account)).fetchone() if id and account else None
            if not row:
                raise HTTPException(404, "없는 일정")
            try:
                cal_id, ev_id = calendar.split_event_id(id)
                body = calendar.event_body(title, date, start, end, location)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
            d = calendar.edit_defaults(dict(row))
            if (date, start, end) == (d["date"], d["start"], d["end"]):
                body.pop("start"); body.pop("end")  # 날짜·시각 그대로면 제목·장소만 patch
            elif d["multi_day"]:
                raise HTTPException(400, "여러 날 일정의 날짜·시각은 Google 캘린더에서 고쳐 주세요")
            role = row["account"]
            try:
                svc = (w.calendar_writer or _calendar_writer)(role)
                calendar.update_event(c, role, svc, cal_id, ev_id, body)
            except AuthError as e:  # NeedsLogin 포함 — 다시 로그인 안내를 화면 위 띠로
                return RedirectResponse(f"{back}&error={quote(str(e)[:300])}#calendar-all", status_code=303)
            except Exception as e:  # noqa: BLE001 — Google API 오류(남이 만든 일정 등)
                return RedirectResponse(f"{back}&error={quote('일정을 고치지 못했어요: ' + type(e).__name__)}#calendar-all", status_code=303)
            return RedirectResponse(f"{back}&edited={quote(date)}#calendar-all", status_code=303)
        finally:
            c.close()

    @r.get("/projects", response_class=HTMLResponse)
    def projects_page(request: Request):
        """프로젝트 현황 카드의 자세히 페이지 (F33): STATE.md에서 읽은 프로젝트 전부 + 플러그인 칸."""
        from . import project_sections
        c = w.conn()
        try:
            projects = [{"name": Path(r["path"]).name, **dict(r)} for r in c.execute("SELECT * FROM projects ORDER BY path")]
            return w.render(request, "projects.html", c, projects=projects, sections=project_sections(c))
        finally:
            c.close()

    return r


def _google_roles() -> list[str]:
    from ..google_auth import load_accounts
    try:
        return [a.role for a in load_accounts().accounts if a.is_gmail]
    except (AuthError, OSError, ValueError):
        return []


def _calendar_writer(role: str):
    """일정 추가·수정용 서비스. 토큰에 calendar.events가 없으면 다시 로그인 안내."""
    from googleapiclient.discovery import build

    from ..google_auth import can_add_events, get_credentials
    creds = get_credentials(role)
    if not can_add_events(creds):
        raise AuthError(f"일정 추가·수정 권한이 아직 없어요. 이 PC에서 한 번 다시 로그인해 주세요: "
                        f"ai-os 폴더에서 .venv\\Scripts\\python scripts\\login.py --role {role}")
    return build("calendar", "v3", credentials=creds, cache_discovery=False)
