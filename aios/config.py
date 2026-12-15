"""설정 읽기. config/settings.json(git 제외)이 있으면 기본값 위에 덮어쓴다."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import ROOT

DEFAULTS: dict = {
    "brief_time": "08:00",  # 매일 브리핑 시각 (HH:MM, 24시간). 바꾼 뒤 scripts/setup_task.ps1 다시 실행
    # 프로젝트 현황을 읽을 폴더. 그 아래 docs/dev-flow/STATE.md 등이 있는 폴더를 찾는다. 비우면 쓰지 않음
    "projects_root": "",
    # true면 웹 화면을 Tailscale로 연결한 내 기기(폰 등)에서도 열 수 있다. 그 밖의 접속은 앱이 403으로 막는다.
    "web_remote": False,
    "web_port": 8765,  # 개발용 폴더를 따로 두면 다른 포트(예: 8766)
    # prod: 실제로 쓰는 폴더. dev: 개발 폴더 — 화면에 "개발" 표시, 작업 스케줄러 등록 거부
    "env": "prod",
    # 플러그인(파이썬 패키지 이름)과 그 폴더 — aios/plugins.py 참고
    "plugins": [],
    "plugin_paths": [],
    # 할 일 분야 [{"key", "label", "color"}]. 비우면 aios/tasks.py DEFAULT_AREAS
    "task_areas": None,
}

_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class ConfigError(ValueError):
    pass


def load_settings(path: Path | None = None) -> dict:
    path = path or ROOT / "config" / "settings.json"
    settings = dict(DEFAULTS)
    if path.exists():
        try:
            user = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ConfigError(f"{path} 형식이 잘못됐어요: {e}") from e
        if not isinstance(user, dict):
            raise ConfigError(f"{path} 는 JSON 객체여야 해요")
        settings.update(user)
    if not _TIME.match(str(settings["brief_time"])):
        raise ConfigError(f"brief_time 은 HH:MM(24시간) 형식이어야 해요: {settings['brief_time']!r}")
    if not isinstance(settings["web_remote"], bool):
        raise ConfigError(f"web_remote 는 true 또는 false 여야 해요: {settings['web_remote']!r}")
    port = settings["web_port"]
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ConfigError(f"web_port 는 1024~65535 사이 정수여야 해요: {port!r}")
    if settings["env"] not in ("prod", "dev"):
        raise ConfigError(f"env 는 \"prod\" 또는 \"dev\" 여야 해요: {settings['env']!r}")
    for k in ("plugins", "plugin_paths"):
        if not isinstance(settings[k], list) or not all(isinstance(x, str) for x in settings[k]):
            raise ConfigError(f"{k} 는 문자열 목록이어야 해요: {settings[k]!r}")
    if settings["task_areas"] is not None and not isinstance(settings["task_areas"], list):
        raise ConfigError(f"task_areas 는 목록이어야 해요: {settings['task_areas']!r}")
    return settings
