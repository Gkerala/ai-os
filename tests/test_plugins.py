"""플러그인: 설정으로 불러오기, 메뉴·카드·화면·설정 항목·주기 작업 훅, 진행도 링크 (예제 플러그인으로 확인)."""
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aios import db, jobs, plugins, prefs, tasks
from aios.web.app import create_app

EXAMPLE = str(Path(__file__).resolve().parent.parent / "examples" / "hello_plugin")
WITH_HELLO = {"plugins": ["hello_aios"], "plugin_paths": [EXAMPLE]}


class FakeSampler:
    def snapshot(self):
        return {"available": False, "error": "x"}


def client(tmp_path, settings=None):
    path = tmp_path / "p.db"
    app = create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path / "none",
                     sampler=FakeSampler(), settings=settings if settings is not None else WITH_HELLO)
    return path, TestClient(app, follow_redirects=False)


def aside(html):
    return html.split("<aside>")[1].split("</aside>")[0]


def test_plugin_adds_menu_card_page_and_pref(tmp_path):
    path, c = client(tmp_path)
    t = c.get("/").text
    assert 'href="/hello"' in aside(t) and 'id="hello"' in t and "아직 인사 전이에요" in t
    assert c.get("/hello").status_code == 200
    assert "hello" in prefs.ITEMS
    assert 'id="hello-projects"' in c.get("/projects").text
    conn = db.connect(path)
    prefs.set_pref(conn, "hello", "enabled", False)
    conn.close()
    t = c.get("/").text
    assert 'href="/hello"' not in aside(t) and 'id="hello"' not in t
    assert c.get("/hello").status_code == 404


def test_without_plugins_core_only(tmp_path):
    client(tmp_path)  # 한 번 불러온 뒤 빼도
    _, c = client(tmp_path, settings={"plugins": [], "plugin_paths": []})
    assert 'href="/hello"' not in aside(c.get("/").text) and "hello" not in prefs.ITEMS
    assert c.get("/hello").status_code == 404


def test_refresh_runs_plugin_hook_and_page_reads_cache(tmp_path, monkeypatch):
    path, c = client(tmp_path)
    jobs.run_all(path, tmp_path)

    def boom(*a, **k):
        raise AssertionError("화면 요청 중 밖 접근")
    monkeypatch.setattr(subprocess, "run", boom)
    assert "에 인사했어요" in c.get("/").text


def test_failing_plugin_hook_does_not_stop_others(tmp_path, caplog):
    calls = []

    class Bad:
        ID = "bad"

        @staticmethod
        def refresh(*a):
            raise RuntimeError("x")

    class Good:
        ID = "good"

        @staticmethod
        def refresh(*a):
            calls.append(a)
    plugins.call_all([Bad, Good], "refresh", 1, 2)
    assert calls == [(1, 2)] and "bad.refresh" in caplog.text


def test_bad_plugin_settings(tmp_path):
    with pytest.raises(plugins.PluginError):
        plugins.load({"plugins": ["no_such_aios_plugin"]})
    with pytest.raises(plugins.PluginError):
        plugins.load({"plugins": ["json"]})  # MODULES 없음
    got = plugins.load({"plugins": ["no_such_aios_plugin"]}, strict=False)  # 웹 앱은 빼고 켠다
    assert {m.__name__.split(".")[0] for m in got} <= set(plugins.BUNDLED)  # 저장소 안 플러그인만 남음


def test_web_starts_without_broken_plugin(tmp_path):
    _, c = client(tmp_path, settings={"plugins": ["no_such_aios_plugin"], "plugin_paths": []})
    assert c.get("/").status_code == 200


def test_plugin_nav_group_marks_progress(tmp_path, monkeypatch):
    import hello_aios.hello as h  # noqa: F401 (client가 경로를 넣은 뒤)
    _, c = client(tmp_path)
    monkeypatch.setattr(h, "NAV_GROUPS", {"progress": ["/hello"]}, raising=False)
    a = aside(c.get("/hello").text)
    assert 'href="/progress" class="on' in a


def test_synced_items_use_plugin_link():
    doing = [{"id": 1, "title": "밖 목록 할 일", "items": [
                {"title": "A", "done": 1, "source": "ext"}, {"title": "B", "done": 0, "source": "ext"},
                {"title": "손으로", "done": 0, "source": "manual"}]},
             {"id": 2, "title": "보통 할 일", "items": [{"title": "x", "done": 1, "source": "manual"}]},
             {"id": 3, "title": "빈 할 일", "items": []}]
    cards = tasks.progress_cards(doing, {1: {"href": "/ext/1", "short": "EXT", "label": "밖 목록", "next": ["B"]}})
    assert [(k["source"], k["href"]) for k in cards] == [("synced", "/ext/1"), ("items", "/tasks/doing#task-2"),
                                                         (None, "/tasks/doing#task-3")]
    assert cards[0]["progress"]["pct"] == 50 and cards[0]["next"] == ["B"] and cards[0]["label"] == "밖 목록"


def test_refresh_button_local_only(tmp_path, monkeypatch):
    path, c = client(tmp_path)
    calls = []
    monkeypatch.setattr(jobs, "run_all", lambda *a, **k: calls.append(a))
    r = c.post("/jobs/refresh?back=/tasks")
    assert r.status_code == 303 and r.headers["location"] == "/tasks" and len(calls) == 1
    assert c.post("/jobs/refresh?back=//evil.example").headers["location"] == "/"
    assert c.post("/jobs/refresh", headers={"host": "pc.example.ts.net"}).status_code == 403
