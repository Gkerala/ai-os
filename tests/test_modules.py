"""PRD v2 모듈 구조: 카드 모음 개요, 메뉴·경로, 원격 숨김 (T20·T21)."""
import pytest
from fastapi.testclient import TestClient

from aios import db, prefs
from aios_health import habits_web as habits_module
from aios.web.app import create_app


class FakeSampler:
    calls = 0

    def snapshot(self):
        return {"available": False, "error": "x"}


@pytest.fixture
def path(tmp_path):
    return tmp_path / "m.db"


def client(path, **kw):
    return TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=path.parent / "none",
                                 sampler=FakeSampler(), **kw))


def aside(html):
    return html.split("<aside>")[1].split("</aside>")[0]


def test_card_failure_is_isolated(path, monkeypatch):
    def boom(c, ctx):
        raise RuntimeError("습관 깨짐")
    monkeypatch.setattr(habits_module, "cards", boom)
    r = client(path).get("/")
    assert r.status_code == 200
    assert "이 카드를 불러오지 못했어요" in r.text and "RuntimeError" in r.text
    assert 'id="completion"' in r.text and 'id="missed"' in r.text  # 다른 카드는 그대로


@pytest.mark.parametrize("url,menu", [("/brief", "/"), ("/brief/missed", "/"),  # v0.15: 브리핑·놓친 일은 '오늘' 안
                                      ("/tools/system", "/tools/system"), ("/more", "/more")])
def test_menu_pages_have_real_routes_and_selection(path, url, menu):
    r = client(path).get(url)
    assert r.status_code == 200
    assert f'href="{menu}" class="' in aside(r.text) and "on" in aside(r.text).split(f'href="{menu}" class="')[1][:40]


def test_no_anchor_links_in_menu(path):
    a = aside(client(path).get("/").text)
    assert "/#missed" not in a


def test_brief_page_shows_missed_and_brief(path):
    t = client(path).get("/brief").text
    assert 'id="missed"' in t and "아직 브리핑이 없어요" in t


def test_old_system_url_redirects(path):
    r = client(path).get("/system", follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"] == "/tools/system"


def test_remote_hides_sysmon_by_default(path):
    c = client(path)
    local = c.get("/")
    remote = c.get("/", headers={"host": "pc.example.ts.net"})
    assert 'href="/tools/system"' in aside(local.text)
    assert 'href="/tools/system"' not in aside(remote.text)
    host = {"host": "pc.example.ts.net"}
    assert c.get("/tools/system", headers=host).status_code == 404
    assert c.get("/api/system", headers=host).status_code == 404
    assert c.get("/tools/system").status_code == 200


def test_disabled_module_has_no_card_or_menu(path):
    c = client(path)
    conn = db.connect(path)
    prefs.set_pref(conn, "habits", "enabled", False)
    conn.close()
    t = c.get("/").text
    assert 'href="/habits"' not in aside(t)
    assert c.get("/habits").status_code == 404


def test_prefs_defaults_and_errors(path):
    conn = db.connect(path)
    assert prefs.enabled(conn, "sysmon") and not prefs.remote_ok(conn, "sysmon")
    assert prefs.visible(conn, "tasks", remote=True)
    with pytest.raises(ValueError):
        prefs.set_pref(conn, "tasks", "enabled", False)  # 끌 수 없는 모듈
    with pytest.raises(ValueError):
        prefs.set_pref(conn, "없음", "enabled", False)
    conn.close()


def test_settings_page_toggles_and_remote_readonly(path):
    c = TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=path.parent / "none",
                              sampler=FakeSampler()), follow_redirects=False)
    page = c.get("/tools/settings").text
    assert 'id="pref-sysmon"' in page and "항상 켜짐" in page and 'role="switch"' in page
    r = c.post("/tools/settings", data={"item": "sysmon", "what": "enabled", "on": "0"})
    assert r.status_code == 303
    assert c.get("/tools/system").status_code == 404 and c.get("/api/system").status_code == 404
    assert 'href="/tools/system"' not in aside(c.get("/").text)
    c.post("/tools/settings", data={"item": "sysmon", "what": "enabled", "on": "1"})
    c.post("/tools/settings", data={"item": "sysmon", "what": "remote", "on": "1"})  # 폰에서도 보이게
    assert c.get("/tools/system", headers={"host": "pc.example.ts.net"}).status_code == 200
    assert c.post("/tools/settings", data={"item": "tasks", "what": "enabled", "on": "0"}).status_code == 400
    host = {"host": "pc.example.ts.net"}
    assert c.post("/tools/settings", data={"item": "habits", "what": "enabled", "on": "0"}, headers=host).status_code == 403
    remote = c.get("/tools/settings", headers=host).text
    assert "보기만" in remote and 'role="switch"' not in remote
