"""롤 휴면 모듈: 솔랭 티어와 경기 시각(Riot API, 읽기만)으로 휴면까지 남은 일수를 셈한다 (사용자 요청 2026-12-16).

Riot API에는 남은 일수가 없다 → lol_decay가 경기 시각으로 저축 일수를 다시 셈한다.
받기: 웹 시작 때, 30분마다, '지금 새로 고침'·화면 버튼. 화면은 캐시만 읽고 남은 일수는 지금 시각으로 다시 셈한다.
저장: Riot ID는 ext_cache('lol_setup'), 받은 결과는 ext_cache('lol'), 키는 secrets/riot_api_key.txt.
"""
from __future__ import annotations

import datetime as dt
import logging
import threading
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from aios import db, jobs
from aios.web.common import Card, Web

from . import lol_decay, riot

ID = "lol"
PREF = ("롤 휴면", "모듈", True, True, True)
TEMPLATES = Path(__file__).with_name("templates")
NAV = [{"href": "/lol", "label": "롤 휴면", "title": "롤 솔랭 휴면", "icon": "screen"}]

KST = dt.timezone(dt.timedelta(hours=9))
TIER_KO = {"IRON": "아이언", "BRONZE": "브론즈", "SILVER": "실버", "GOLD": "골드", "PLATINUM": "플래티넘",
           "EMERALD": "에메랄드", "DIAMOND": "다이아몬드", "MASTER": "마스터", "GRANDMASTER": "그랜드마스터",
           "CHALLENGER": "챌린저"}

log = logging.getLogger("aios_lol.lol")
_lock = threading.Lock()


MAX_ACCOUNTS = 5


def setup(c) -> dict:
    return jobs.get(c, "lol_setup")["data"] or {}


def riot_ids(c) -> list[str]:
    """저장된 Riot ID 목록 (0.7.0의 riot_id 하나짜리도 읽는다)."""
    s = setup(c)
    ids = s.get("riot_ids")
    if ids is None and s.get("riot_id"):
        ids = [s["riot_id"]]
    return list(ids or [])


def parse_ids(text: str) -> list[str]:
    """줄바꿈·쉼표로 나눈 Riot ID들. 모양이 틀리면 RiotError, 같은 것은 한 번만."""
    out = []
    for part in text.replace(",", "\n").splitlines():
        part = part.strip()
        if not part:
            continue
        riot.split_riot_id(part)
        if part not in out:
            out.append(part)
    if len(out) > MAX_ACCOUNTS:
        raise riot.RiotError(f"계정은 {MAX_ACCOUNTS}개까지 넣을 수 있어요")
    return out


# ---------- 받기 ----------
def refresh_lol(db_path, root=None, now: dt.datetime | None = None, http=None, key: str | None = None) -> dict:
    """모든 계정을 지금 받는다. 반환 {'busy', 'error'}. 계정 하나가 실패해도 나머지는 받는다.
    캐시 'lol' = {'accounts': {riot_id: 받은 결과}, 'errors': {riot_id: 오류}}. 실패한 계정은 지난 결과를 둔다."""
    if not _lock.acquire(blocking=False):
        return {"busy": True, "error": None}
    try:
        c = db.connect(db_path)
        try:
            ids = riot_ids(c)
            if not ids:
                return {"busy": False, "error": None}
            key = key or riot.read_key()
            prev = jobs.get(c, "lol")["data"] or {}
            old = prev.get("accounts") or {}
            if not key:
                err = "Riot API 키가 없어요 — 아래에서 넣어 주세요"
                jobs.put(c, "lol", prev, err)
                return {"busy": False, "error": err}
            now = now or dt.datetime.now(dt.timezone.utc)
            accounts, errors = {}, {}
            for rid in ids:
                try:
                    accounts[rid] = riot.fetch(key, rid, now, old.get(rid), http=http or riot.http_get,
                                               pause=0.0 if http else 1.25)  # 2분에 100회 한도 아래로
                except riot.RiotKeyError as e:  # 키 문제는 모든 계정이 같다 → 바로 멈춤
                    keep = {r: old[r] for r in ids if r in old}
                    jobs.put(c, "lol", {"accounts": keep, "errors": {}}, str(e))
                    return {"busy": False, "error": str(e)}
                except Exception as e:  # noqa: BLE001 - Riot ID 틀림·네트워크 등, 이 계정만
                    if not isinstance(e, riot.RiotError):
                        log.exception("롤 휴면 받기 실패: 계정 하나")
                    errors[rid] = str(e) if isinstance(e, riot.RiotError) else f"{type(e).__name__}: {e}"
                    if rid in old:
                        accounts[rid] = old[rid]
            jobs.put(c, "lol", {"accounts": accounts, "errors": errors}, None)
            return {"busy": False, "error": None}
        finally:
            c.close()
    finally:
        _lock.release()


def on_start(db_path, root) -> None:
    refresh_lol(db_path, root)


periodic = on_start  # 30분마다 (계정마다 호출 2번 + 새 경기만 상세)
refresh = on_start


# ---------- 계산 (화면용) ----------
def account_view(rid: str, data: dict | None, error: str | None, now: dt.datetime) -> dict:
    row = {"riot_id": rid, "name": rid.rpartition("#")[0] or rid, "error": error, "data": None, "decay": None}
    if not data:
        return row
    games = [dt.datetime.fromisoformat(t) for t in (data.get("games") or {}).values() if t]  # None = 다시하기
    d = lol_decay.compute(data.get("tier"), games, now)
    last = max(games) if games else None
    level = None
    if d["applies"]:
        left = d["days_left"] or 0
        level = "red" if left <= 3 else "yellow" if left <= 7 else "green"
    row["data"] = {**data, "tier_ko": TIER_KO.get(data.get("tier") or "", data.get("tier")),
                   "last_game": last.astimezone(KST).strftime("%m-%d %H:%M") if last else None,
                   "last_ago": _days_ago(last, now) if last else None}
    row["decay"] = {**d, "level": level,
                    "days_int": int(d["days_left"]) if d["days_left"] is not None else None,
                    "decay_at": d["decay_at"].astimezone(KST).strftime("%m-%d %H시") if d["decay_at"] else None}
    return row


def _days_ago(t: dt.datetime, now: dt.datetime) -> str:
    """한국 날짜 기준: 오늘 / 어제 / N일 전."""
    n = (now.astimezone(KST).date() - t.astimezone(KST).date()).days
    return "오늘" if n <= 0 else "어제" if n == 1 else f"{n}일 전"


def _urgency(row: dict):
    d = row["decay"]
    if not d or not d["applies"]:
        return (1, 0.0)
    return (0, d["days_left"] or 0.0)


def view(c, now: dt.datetime | None = None) -> dict:
    """계정마다 한 줄, 휴면이 가까운 순. worst = 가장 급한 계정(휴면 대상만)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    cache = jobs.get(c, "lol")
    data = cache["data"] or {}
    accounts, errors = data.get("accounts") or {}, data.get("errors") or {}
    rows = sorted((account_view(r, accounts.get(r), errors.get(r), now) for r in riot_ids(c)), key=_urgency)
    worst = next((r for r in rows if r["decay"] and r["decay"]["applies"]), None)
    return {"accounts": rows, "riot_ids": riot_ids(c), "worst": worst, "has_key": riot.read_key() is not None,
            "error": cache["error"], "fetched_at": cache["fetched_at"], "window_days": riot.WINDOW_DAYS}


def cards(c, ctx) -> list[Card]:
    return [Card("lol", "cards/lol.html", {"lol": view(c)}, order=85, slot="mid")]

# ---------- 화면 ----------
def _guard(w: Web, request: Request) -> None:
    c = w.conn()
    try:
        if not w.visible(c, request)(ID):
            raise HTTPException(404, "꺼진 모듈")
    finally:
        c.close()


def router(w: Web) -> APIRouter:
    r = APIRouter()

    @r.get("/lol", response_class=HTMLResponse)
    def lol_page(request: Request):
        c = w.conn()
        try:
            if not w.visible(c, request)(ID):
                raise HTTPException(404, "꺼진 모듈")
            return w.render(request, "lol.html", c, card=cards(c, {})[0], rules=lol_decay.RULES, tier_ko=TIER_KO,
                            reset_hour=lol_decay.RESET_HOUR_KST)
        finally:
            c.close()

    @r.post("/lol/setup")
    def lol_setup(request: Request, riot_ids_text: str = Form("", alias="riot_ids"), api_key: str = Form("")):
        """Riot ID 목록(한 줄에 하나)·키 저장. 목록은 칸 내용으로 바꾼다(비우면 모두 지움). 키 칸이 비면 키는 그대로.
        저장 뒤 뒤 스레드로 받는다(경기 상세가 많으면 오래 걸림)."""
        _guard(w, request)
        api_key = api_key.strip()
        c = w.conn()
        try:
            try:
                ids = parse_ids(riot_ids_text)
            except riot.RiotError as e:  # 잘못된 모양은 저장하지 않고 화면에 알린다
                cache = jobs.get(c, "lol")
                jobs.put(c, "lol", cache["data"], str(e))
                return RedirectResponse("/lol", status_code=303)
            s = {k: v for k, v in setup(c).items() if k != "riot_id"}
            jobs.put(c, "lol_setup", {**s, "riot_ids": ids})
        finally:
            c.close()
        if api_key:
            riot.save_key(api_key)
        threading.Thread(target=refresh_lol, args=(w.db_path, w.root), daemon=True).start()
        return RedirectResponse("/lol", status_code=303)

    @r.post("/lol/refresh")
    def lol_refresh(request: Request, back: str = "/lol"):
        _guard(w, request)
        refresh_lol(w.db_path, w.root)
        safe = back if back.startswith("/") and not back.startswith("//") else "/lol"
        return RedirectResponse(safe, status_code=303)

    return r
