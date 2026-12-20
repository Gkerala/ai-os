"""ai-os 모듈 (PRD v2, design.md 'v2 설계' 2절).

각 모듈 파일은 다음을 낸다:
- ID: prefs.ITEMS의 항목 이름(켜기/끄기·원격 보이기 판단에 씀)
- router(web) -> APIRouter: 자기 화면 경로
- cards(c, ctx) -> list[Card]: 개요 카드 (없으면 생략). ctx: period, today, remote, root
개요(/)는 켜진 모듈의 카드를 order 순으로 모아 보여 주기만 한다.

코어 밖 기능은 플러그인으로 더한다 — `aios/plugins.py` 참고.
"""
from __future__ import annotations

from . import brief, record, tasks, tools

CORE = [brief, tasks, record, tools]  # 습관·식단·영양제는 plugins/health
MODULES = list(CORE)  # 코어 + 플러그인. setup()이 플러그인을 붙인다
_loaded_for: tuple | None = None
_core_items: dict | None = None


def setup(settings: dict) -> list:
    """설정의 플러그인을 불러와 MODULES에 붙이고, 설정 항목·템플릿 경로를 등록한다. 같은 설정이면 다시 하지 않는다."""
    global _loaded_for
    key = (tuple(settings.get("plugins") or ()), tuple(settings.get("plugin_paths") or ()))
    if key == _loaded_for:
        return MODULES
    from .. import plugins, prefs
    from ..web.common import add_template_dir
    extra = plugins.load(settings, strict=False)
    MODULES[:] = CORE + extra
    global _core_items
    if _core_items is None:
        _core_items = dict(prefs.ITEMS)
    prefs.ITEMS.clear()
    prefs.ITEMS.update(_core_items)  # 빠진 플러그인의 설정 항목이 남지 않게
    for m in extra:
        if getattr(m, "PREF", None):
            prefs.ITEMS[m.ID] = tuple(m.PREF)
        if getattr(m, "TEMPLATES", None):
            add_template_dir(m.TEMPLATES)
    _loaded_for = key
    return MODULES


def item_sources() -> dict:
    """세부 항목 출처(task_items.source) → (꼬리표, 설명). 플러그인 ITEM_SOURCES를 합친다."""
    out: dict = {}
    for m in MODULES:
        out.update(getattr(m, "ITEM_SOURCES", None) or {})
    return out


def nav_groups() -> dict:
    """메뉴 묶음에 더할 경로 접두어 {"progress": ["/x"]}. 플러그인 NAV_GROUPS를 합친다."""
    out: dict = {}
    for m in MODULES:
        for k, paths in (getattr(m, "NAV_GROUPS", None) or {}).items():
            out.setdefault(k, []).extend(paths)
    return out


def plugin_nav(visible) -> list[dict]:
    """왼쪽 메뉴에 붙을 플러그인 링크 (보이는 모듈만)."""
    out = []
    for m in MODULES:
        if m in CORE or not visible(m.ID):
            continue
        out.extend(getattr(m, "NAV", None) or [])
    return out


def _collect(hook: str, *args):
    """플러그인 모듈의 훅만 부른다(코어 모듈은 함수 이름이 겹쳐도 훅으로 보지 않음)."""
    import logging
    for m in MODULES:
        if m in CORE:
            continue
        fn = getattr(m, hook, None)
        if fn is None:
            continue
        try:
            yield fn(*args)
        except Exception:  # noqa: BLE001 - 플러그인 하나가 실패해도 화면은 나온다
            logging.getLogger("aios.modules").exception("플러그인 훅 실패: %s.%s", m.ID, hook)


def progress_links(c, rows) -> dict:
    """진행도 카드 링크: 플러그인 progress_links 결과를 합친다 {task_id: {"href", "short", "next", "label"}}."""
    out: dict = {}
    for d in _collect("progress_links", c, rows):
        out.update(d or {})
    return out


def project_sections(c) -> list:
    """/projects 아래에 붙는 플러그인 칸(Card 목록)."""
    out: list = []
    for cards in _collect("project_sections", c):
        out.extend(cards or [])
    return out


def plugin_nav_info(c, visible) -> dict:
    """왼쪽 메뉴 숫자 배지 등: 플러그인 nav_info(c, visible) 결과를 합친다."""
    out: dict = {}
    for d in _collect("nav_info", c, visible):
        out.update(d or {})
    return out
