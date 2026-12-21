"""웹 공통: 접속 검사, 렌더링 문맥(Web), 개요 카드(Card), 메뉴 정보.

모듈(`aios/modules/*`)은 여기의 `Web`을 받아 자기 라우터를 만들고, `Card`로 개요 카드를 낸다.
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from fastapi import Request
from fastapi.templating import Jinja2Templates

from .. import __version__, db, mdlite, prefs, tasks
from ..brief import build, mailview, missed

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))
TEMPLATES.env.filters["md"] = mdlite.render
TEMPLATES.env.filters["defang"] = mailview.defang  # 스팸·의심 메일의 링크·주소 가림 (F36)


def linkify(text: str | None):
    """메일 본문(글자) → 줄바꿈 유지, http(s) 주소만 새 창 링크 (F39). 스팸·의심 메일에는 쓰지 않는다(먼저 가림)."""
    import html as _h
    import re as _re
    from markupsafe import Markup
    out, last = [], 0
    s = text or ""
    for m in _re.finditer(r"https?://[^\s<>()\[\]\"']+[^\s<>()\[\]\"'.,;:!?]", s):
        out.append(_h.escape(s[last:m.start()]))
        url = _h.escape(m.group(0))
        out.append(f'<a href="{url}" target="_blank" rel="noopener noreferrer nofollow">{url}</a>')
        last = m.end()
    out.append(_h.escape(s[last:]))
    return Markup("".join(out))


TEMPLATES.env.filters["linkify"] = linkify


def add_template_dir(path) -> None:
    """플러그인 템플릿 폴더를 코어 템플릿 다음에 찾게 한다."""
    p = str(Path(path))
    if p not in TEMPLATES.env.loader.searchpath:
        TEMPLATES.env.loader.searchpath.append(p)
STATIC = Path(__file__).with_name("static")
KIND_KO = {"brief": "브리핑", "memo": "메모", "decision": "결정"}
STATUS_KO = {"needs_login": "재로그인 필요", "error": "수집 실패"}
# 메일 6칸 (PRD F35) — 순서 = 중요도(애매하면 위쪽 칸)
LABEL_KO = {"reply_needed": "답장 필요", "action_needed": "확인 필요", "read_only": "읽기만",
            "newsletter": "광고·뉴스레터", "notification": "자동 알림", "spam_suspect": "스팸·의심"}

# 들어올 수 있는 곳: 이 PC와 Tailscale 사설망(내 기기)만. 그 밖(공유기 안 다른 기기, 인터넷)은 403.
ALLOWED_NETS = [ipaddress.ip_network(n) for n in
                ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48")]
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "testserver")


def allowed_client(ip: str | None) -> bool:
    try:
        addr = ipaddress.ip_address(ip or "")
    except ValueError:
        return False
    return any(addr in n for n in ALLOWED_NETS)


def _host_only(host: str | None) -> str:
    h = (host or "").strip().lower()
    if h.startswith("["):  # [IPv6]:port
        return h[1:h.find("]")] if "]" in h else ""
    if h.count(":") == 1:
        return h.split(":")[0]
    return h


def allowed_host(host: str | None) -> bool:
    """Host 헤더 검사 — 다른 사이트가 DNS 리바인딩으로 이 서버를 부르는 걸 막는다."""
    h = _host_only(host)
    # 점 없는 이름(Tailscale 짧은 기기 이름)은 공개 도메인이 될 수 없어 리바인딩에 못 쓴다
    if h == "localhost" or h.endswith(".ts.net") or (h and "." not in h and ":" not in h):
        return True
    return allowed_client(h)


def is_remote(request: Request) -> bool:
    """이 PC가 아닌 기기(폰 등 Tailscale)에서 왔는가.
    tailscale serve를 거치면 접속 주소는 127.0.0.1이지만 Host가 tailnet 이름이라 Host로도 본다."""
    ip = request.client.host if request.client else ""
    try:
        loop = ipaddress.ip_address(ip).is_loopback
    except ValueError:
        loop = ip == "testclient"  # TestClient 기본값
    return not (loop and _host_only(request.headers.get("host")) in LOCAL_HOSTS)


def log_open(path: Path | None, user_agent: str | None) -> None:
    """개요를 연 기록(도그푸딩 지표: 브리핑을 주 5일 이상 여는가). 시각과 폰/PC만 남긴다.
    tailscale serve를 거치면 접속 주소가 모두 127.0.0.1이라 브라우저 정보로 폰을 가린다."""
    if path is None:
        return
    ua = user_agent or ""
    via = "phone" if any(k in ua for k in ("Android", "iPhone", "Mobile")) else "pc"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "via": via}) + "\n")


@dataclass
class Card:
    """개요 카드 하나. slot: top(4칸 줄) / mid(3칸 줄) / wide(한 줄 전체). data는 템플릿에서 card.data."""
    id: str
    template: str
    data: dict = field(default_factory=dict)
    order: int = 50
    slot: str = "mid"


def nav_info(c: sqlite3.Connection, visible: Callable[[str], bool] = lambda _id: True) -> dict:
    """왼쪽 메뉴: 배지(열린 할 일·놓친 일·오늘 남은 습관), 소스 연결 상태, 마지막 브리핑 시각, 보이는 메뉴."""
    tasks.sync_from_mail(c)
    b = build.latest(c)
    accounts = (b or {}).get("status", {}).get("accounts") or {}
    if not accounts:
        state, note = "unk", "브리핑 기록 없음"
    elif all(v == "ok" for v in accounts.values()):
        state, note = "", "정상"
    else:
        state, note = "bad", ", ".join(f"{k}: {STATUS_KO.get(v, v)}" for k, v in accounts.items() if v != "ok")
    miss = missed.find(c)
    return {
        "open_tasks": c.execute("SELECT count(*) FROM tasks WHERE status != 'done'").fetchone()[0],
        "missed": len(miss["unanswered"]) + len(miss["overdue"]),
        "habits_on": True,
        "diet_on": True,
        "settings_on": True,
        "habits_left": 0,
        "supp_low": 0,
        "sources": [{"name": "Gmail", "icon": "✉", "state": state, "note": note},
                    {"name": "Calendar", "icon": "▦", "state": state, "note": note}],
        "brief_at": b["generated_at"][5:16].replace("T", " ").replace("-", "/") if b else None,
        "show": {k: visible(k) for k in prefs.ITEMS},
        "plugins": _plugin_nav(visible),
        "groups": _nav_groups(),
    } | _plugin_nav_info(c, visible)


def _plugin_nav_info(c, visible) -> dict:
    from ..modules import plugin_nav_info
    return plugin_nav_info(c, visible)


def _nav_groups() -> dict:
    from ..modules import nav_groups
    return nav_groups()


def _item_sources() -> dict:
    from ..modules import item_sources
    return item_sources()


def _plugin_nav(visible) -> list[dict]:
    from ..modules import plugin_nav
    return plugin_nav(visible)


@dataclass
class Web:
    """모듈 라우터가 함께 쓰는 것: DB 연결, 렌더링, 설정 값."""
    db_path: Any
    root: Path
    env: str
    runner: Callable
    sampler: Any  # 시스템 모니터 측정기 (None이면 플러그인이 만든다)
    opens_log: Path | None = None
    photo_runner: Callable | None = None  # 식단 사진 분석기 (테스트는 가짜)
    delivery_runner: Callable | None = None  # 배달음식 영양 검색기 (테스트는 가짜)
    piece_runner: Callable | None = None  # 1개 무게 추정기 (테스트는 가짜)
    calendar_writer: Callable | None = None  # role → 일정 추가용 Calendar 서비스 (테스트는 가짜)
    mail_collector: Callable | None = None  # conn → 메일 받기 결과 ('새 메일 받기' 버튼, 테스트는 가짜)

    def conn(self) -> sqlite3.Connection:
        return db.connect(self.db_path)

    def visible(self, c: sqlite3.Connection, request: Request | None) -> Callable[[str], bool]:
        remote = bool(request) and is_remote(request)
        return lambda item: prefs.visible(c, item, remote)

    def render(self, request: Request, name: str, c: sqlite3.Connection, **ctx):
        return TEMPLATES.TemplateResponse(request, name, {
            "KIND_KO": KIND_KO, "STATUS_KO": STATUS_KO, "LABEL_KO": LABEL_KO,
            "TASK_KO": tasks.STATUS_KO, "STATUSES": tasks.STATUSES, "PERIOD_KO": tasks.PERIOD_KO,
            "STATUS_DESC": tasks.STATUS_DESC, "AREAS": tasks.AREAS, "AREA_KO": tasks.AREA_KO, "AREA_COLOR": tasks.AREA_COLOR, "VERSION": __version__, "ENV": self.env,
            "REMOTE": is_remote(request), "ITEM_SOURCES": _item_sources(),
            "nav": nav_info(c, self.visible(c, request)), **ctx})
