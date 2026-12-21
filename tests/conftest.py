"""테스트 공통: 개발자 PC의 config/settings.json(git 제외)을 읽지 않는다.

create_app()은 설정 파일을 읽어 할 일 분야(task_areas)·플러그인을 정한다. 개발 폴더에 개인 설정이 있으면
테스트가 그 값(다른 분야 목록, 개인 플러그인)으로 돌아 깨끗한 저장소와 결과가 달라진다. 그래서 테스트에서는
늘 기본값만 쓴다. 설정 일부가 필요한 테스트는 create_app(settings={...})로 넘긴다.
"""
from __future__ import annotations

import pytest

from aios import config, plugins, tasks
from aios.web import app as web_app

plugins.bundled()  # 저장소 안 플러그인(aios_health 등)을 테스트에서 import 할 수 있게


@pytest.fixture(autouse=True)
def _no_local_settings(tmp_path_factory, monkeypatch):
    missing = tmp_path_factory.getbasetemp() / "no-settings.json"
    real = config.load_settings
    monkeypatch.setattr(web_app, "load_settings", lambda path=None: real(path or missing))
    yield
    tasks.set_areas(None)  # 테스트가 바꾼 분야 목록을 기본값으로 되돌림


@pytest.fixture(autouse=True)
def _no_real_riot(monkeypatch, tmp_path):
    """롤 휴면 플러그인: 진짜 Riot API를 부르지 않고, 키 파일은 임시 폴더에."""
    from aios_lol import riot

    def boom(url, key):
        raise AssertionError(f"테스트에서 진짜 Riot API 호출: {url}")
    monkeypatch.setattr(riot, "http_get", boom)
    monkeypatch.setattr(riot, "key_path", lambda: tmp_path / "secrets" / "riot_api_key.txt")
    yield
