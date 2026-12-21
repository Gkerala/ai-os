"""플러그인: 코어를 고치지 않고 내 기능을 더하는 방법.

`config/settings.json`의 `plugins`에 파이썬 패키지 이름을 적으면, 그 패키지의 `MODULES`를 코어 모듈 뒤에 붙인다.
패키지가 ai-os 폴더 밖에 있으면 `plugin_paths`에 그 폴더를 적는다(파이썬 import 경로에 더해짐).

    {"plugins": ["my_aios"], "plugin_paths": ["C:/path/to/my-aios"]}

저장소 안 `plugins/` 폴더의 플러그인(BUNDLED: 건강·시스템 모니터·프로젝트·롤 휴면·복원)은 폴더가 있으면 설정과 상관없이 켜진다.
빼려면 그 폴더를 지운다. 켜고 끄기·원격 보이기는 설정 화면에서 모듈마다 고른다.

플러그인 모듈은 코어 모듈(`aios/modules/*`)과 같은 모양이고, 모두 선택이다:

- ID: str                                   — 모듈 이름 (필수)
- PREF: (이름, 묶음, 기본 켜짐, 원격 기본 보임, 끌 수 있음) — 설정 화면의 켜기/끄기 항목
- router(w) -> APIRouter                    — 자기 화면 경로
- cards(c, ctx) -> list[Card]               — 개요(/) 카드 (코어 카드 아래에 order 순, 템플릿에서 card.data)
- TEMPLATES: Path                           — 자기 템플릿 폴더 (코어 템플릿 다음에 찾는다)
- NAV: list[dict]                           — 왼쪽 메뉴 '일' 묶음에 붙는 링크 {"href", "label", "icon"}
                                              (icon: base.html의 아이콘 이름, 예: play·bars·box)
- project_sections(c) -> list[Card]         — /projects 화면 아래에 붙는 칸 (템플릿에서 card.data)
- progress_links(c, rows) -> {task_id: dict} — 진행도 카드 링크 {"href", "short", "next", "label"}
                                              (밖에서 동기화한 세부 항목이 있는 할 일)
- NAV_GROUPS: {"progress": [경로 접두어]}    — 그 경로 화면을 왼쪽 메뉴 '진행' 묶음으로 표시 (예: {"progress": ["/restore"]})
- ITEM_SOURCES: {source: (꼬리표, 설명)}      — 플러그인이 넣은 세부 항목(task_items.source)의 화면 꼬리표
- nav_info(c, visible) -> dict              — base.html의 nav.* 값에 합칠 것 (메뉴 숫자 배지 등)
- on_start(db_path, root)                   — 웹이 켜질 때 한 번 (뒤 스레드)
- periodic(db_path, root)                   — 웹이 켜져 있는 동안 30분마다
- refresh(db_path, root)                    — '지금 새로 고침'(/jobs/refresh) 때
- collect(conn, settings)                   — 매일 브리핑(pipeline.run) 수집 단계에서 한 번

화면 요청 중에는 느린 일(git·네트워크)을 하지 말고, 주기 작업에서 `jobs.put`으로 캐시에 넣은 뒤
화면에서는 `jobs.get`으로 읽기만 하는 것을 권한다.
"""
from __future__ import annotations

import importlib
import logging
import sys
from pathlib import Path
from types import ModuleType

log = logging.getLogger("aios.plugins")


class PluginError(RuntimeError):
    pass


ROOT = Path(__file__).resolve().parent.parent
BUNDLED = {"aios_health": "plugins/health", "aios_sysmon": "plugins/sysmon", "aios_projects": "plugins/projects",
           "aios_restore": "plugins/restore", "aios_lol": "plugins/lol"}  # restore 먼저(로컬 파일), 롤(Riot API)은 뒤에


def bundled() -> list[str]:
    """저장소에 같이 든 플러그인 중 폴더가 있는 것: import 경로에 더하고 패키지 이름 목록을 돌려준다."""
    out = []
    for name, rel in BUNDLED.items():
        path = ROOT / rel
        if (path / name).is_dir():
            if str(path) not in sys.path:
                sys.path.insert(0, str(path))
            out.append(name)
    return out


def load(settings: dict, strict: bool = True) -> list[ModuleType]:
    """설정의 plugins를 불러와 모듈 목록을 돌려준다. 없는 패키지·잘못된 모양·불러오다 난 오류는 PluginError.
    strict=False(웹 앱)면 그 플러그인만 빼고 로그를 남긴다 — 플러그인 하나 때문에 화면 전체가 안 뜨지 않게."""
    for p in settings.get("plugin_paths") or []:
        path = str(Path(p).resolve())
        if path not in sys.path:
            sys.path.insert(0, path)
    out: list[ModuleType] = []
    names = settings.get("plugins") or []
    for name in [n for n in bundled() if n not in names] + list(names):
        try:
            out.extend(_load_one(name))
        except PluginError:
            if strict:
                raise
            log.exception("플러그인을 빼고 켭니다: %s", name)
    return out


def _load_one(name: str) -> list[ModuleType]:
    from .modules import CORE
    try:
        pkg = importlib.import_module(name)
    except Exception as e:  # noqa: BLE001 - ImportError뿐 아니라 플러그인 안의 오류도
        raise PluginError(f"플러그인 '{name}'을(를) 불러오지 못했어요: {type(e).__name__}: {e}") from e
    mods = getattr(pkg, "MODULES", None)
    if not isinstance(mods, (list, tuple)):
        raise PluginError(f"플러그인 '{name}'에 MODULES 목록이 없어요")
    core_ids = {m.ID for m in CORE}
    for m in mods:
        if not isinstance(getattr(m, "ID", None), str):
            raise PluginError(f"플러그인 '{name}'의 모듈 {m!r}에 ID가 없어요")
        if m.ID in core_ids:
            raise PluginError(f"플러그인 '{name}'의 모듈 ID '{m.ID}'가 코어 모듈과 겹쳐요")
    return list(mods)


def call_all(modules, hook: str, *args) -> None:
    """모듈마다 hook(*args)를 부른다. 하나가 실패해도 나머지는 돈다."""
    for m in modules:
        fn = getattr(m, hook, None)
        if fn is None:
            continue
        try:
            fn(*args)
        except Exception:  # noqa: BLE001
            log.exception("플러그인 작업 실패: %s.%s", m.ID, hook)
