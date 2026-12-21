"""Riot API 읽기 (롤 휴면 계산용): 계정(Riot ID → puuid), 솔랭 티어, 솔랭 경기 시각. 표준 라이브러리만 쓴다.

키: 코어 폴더의 secrets/riot_api_key.txt (git 제외). 개발용 키는 24시간마다 만료 → /lol 화면에서 새 키를 넣는다.
서버: 계정·경기는 asia, 티어는 kr.
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

REGION, PLATFORM = "asia", "kr"
SOLO_QUEUE_ID, SOLO_QUEUE = 420, "RANKED_SOLO_5x5"
WINDOW_DAYS = 150  # 이만큼 거슬러 경기를 받는다. 45일로는 마스터(1판 +1일) 계정의 시작 저축을 못 정해 범위로만 나왔다
PAGE = 100  # match-v5 ids 한 번에 최대 100개 → 넘으면 start를 옮겨 더 받는다
MAX_GAMES = 600
CACHE_V = 2


class RiotError(RuntimeError):
    pass


class RiotKeyError(RiotError):
    """키가 없거나 만료·잘못됨 (401/403)."""


def key_path() -> Path:
    from aios import ROOT
    return ROOT / "secrets" / "riot_api_key.txt"


def read_key(path: Path | None = None) -> str | None:
    p = path or key_path()
    try:
        k = p.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return k or None


def save_key(key: str, path: Path | None = None) -> None:
    p = path or key_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(key.strip() + "\n", encoding="utf-8")


Http = Callable[[str, str], object]  # (url, key) -> JSON


def http_get(url: str, key: str, tries: int = 3):
    req = urllib.request.Request(url, headers={"X-Riot-Token": key, "User-Agent": "ai-os"})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RiotKeyError("Riot API 키가 없거나 만료됐어요 (개발용 키는 24시간마다 만료)") from e
            if e.code == 404:
                raise RiotError("찾을 수 없어요 (Riot ID를 확인해 주세요)") from e
            if e.code == 429 and i + 1 < tries:
                time.sleep(min(float(e.headers.get("Retry-After") or 10), 120))
                continue
            raise RiotError(f"Riot API 오류 {e.code}") from e
    raise RiotError("Riot API 요청 한도에 걸렸어요")


def _url(host: str, path: str, params: dict | None = None) -> str:
    q = "?" + urllib.parse.urlencode(params) if params else ""
    return f"https://{host}.api.riotgames.com{path}{q}"


def split_riot_id(riot_id: str) -> tuple[str, str]:
    name, sep, tag = (riot_id or "").strip().rpartition("#")
    if not sep or not name.strip() or not tag.strip():
        raise RiotError("Riot ID는 '이름#태그' 모양이에요 (예: Hide on bush#KR1)")
    return name.strip(), tag.strip()


def fetch(key: str, riot_id: str, now: dt.datetime, known: dict | None = None,
          http: Http = http_get, pause: float = 0.0) -> dict:
    """반환 {'riot_id', 'puuid', 'tier', 'rank', 'lp', 'inactive', 'games': {match_id: 끝난 시각 ISO}}.
    known: 지난번 결과 — 같은 Riot ID면 puuid와 이미 받은 경기 시각을 다시 받지 않는다."""
    known = known or {}
    same = known.get("riot_id") == riot_id and known.get("puuid")
    if same:
        puuid = known["puuid"]
    else:
        name, tag = split_riot_id(riot_id)
        acc = http(_url(REGION, f"/riot/account/v1/accounts/by-riot-id/{urllib.parse.quote(name)}/{urllib.parse.quote(tag)}"), key)
        puuid = acc["puuid"]
    entries = http(_url(PLATFORM, f"/lol/league/v4/entries/by-puuid/{puuid}"), key) or []
    solo = next((e for e in entries if e.get("queueType") == SOLO_QUEUE), None)
    start = int((now - dt.timedelta(days=WINDOW_DAYS)).timestamp())
    ids: list[str] = []
    offset = 0
    while offset < MAX_GAMES:
        page = http(_url(REGION, f"/lol/match/v5/matches/by-puuid/{puuid}/ids",
                         {"queue": SOLO_QUEUE_ID, "type": "ranked", "startTime": start,
                          "start": offset, "count": PAGE}), key) or []
        offset += PAGE
        ids += [m for m in page if m not in ids]
        if len(page) < PAGE:
            break
    # v2: 다시하기(remake) 판을 None으로 기억 — v1 캐시에는 다시하기도 시각으로 들어 있어 처음부터 다시 받는다
    old = (known.get("games") or {}) if same and known.get("v") == CACHE_V else {}
    games = {}
    for mid in ids:
        if mid in old:
            games[mid] = old[mid]
            continue
        info = (http(_url(REGION, f"/lol/match/v5/matches/{mid}"), key) or {}).get("info") or {}
        if any(p.get("gameEndedInEarlySurrender") for p in info.get("participants") or []):
            games[mid] = None  # 다시하기는 휴면 저축에 안 들어간다 (실제 계정 값으로 확인 2026-12-16)
            if pause:
                time.sleep(pause)
            continue
        ms = info.get("gameEndTimestamp") or ((info.get("gameStartTimestamp") or info.get("gameCreation") or 0)
                                              + 1000 * int(info.get("gameDuration") or 0))
        if ms:
            games[mid] = dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat()
        if pause:
            time.sleep(pause)
    return {"v": CACHE_V, "riot_id": riot_id, "puuid": puuid,
            "tier": solo.get("tier") if solo else None, "rank": solo.get("rank") if solo else None,
            "lp": solo.get("leaguePoints") if solo else None, "inactive": bool(solo and solo.get("inactive")),
            "wins": solo.get("wins") if solo else None, "losses": solo.get("losses") if solo else None,
            "games": games}
