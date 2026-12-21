import datetime as dt

import pytest
from fastapi.testclient import TestClient

from aios import ask, db
from aios.brief import build
from aios.web.app import create_app

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 12, 10, 10, 0, tzinfo=KST)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "t.db"


def client(path, runner=lambda *a: "없음"):
    return TestClient(create_app(path, runner, guard=False, projects_root=path.parent / "no-root", env="prod"))


def seed_brief(path, status=None, extra=None):
    c = db.connect(path)
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    c.execute("INSERT INTO emails(account, id, thread_id, sender, subject, received_at, label, reason) VALUES "
              "('personal', 'm1', 't', '브랜드 <b@example.com>', '협찬 제안', ?, 'reply_needed', '협찬 문의')",
              ((NOW - dt.timedelta(days=4)).isoformat(),))
    # 홈은 일정을 실제 오늘 기준으로 다시 계산한다(build.live) — 날짜가 바뀌어도 깨지지 않게 오늘 날짜로 넣는다
    c.execute("INSERT INTO events VALUES ('personal', 'e1', '촬영', ?, NULL, '스튜디오', '개인')",
              (f"{dt.date.today().isoformat()}T15:00:00+09:00",))
    c.execute("INSERT INTO projects VALUES ('C:/projects/ai-os', '3 구현', 'T12 웹 화면', '2026-12-10')")
    if extra:
        extra(c)
    c.commit()
    build.save(c, build.build(c, NOW, status or {"accounts": {"personal": "ok"}, "classify": "ok"}))
    c.close()


def test_home_without_brief(path):
    r = client(path).get("/")
    assert r.status_code == 200 and "아직 브리핑이 없어요" in r.text


def test_home_shows_five_areas_and_time(path):
    seed_brief(path)
    t = client(path).get("/").text
    for area in ('id="top3"', 'id="reply"', 'id="events"', 'id="missed"', 'id="projects"'):
        assert area in t
    assert "2026-12-10 · 10:00 생성" in t
    # 홈은 놓친 일 날수도 실제 오늘 기준으로 다시 센다 — 메일은 NOW 4일 전에 받음
    # 앱은 받은 때부터 지금까지 꽉 찬 24시간 단위로 센다(missed.py) — 날짜 차이로 세면 자정~받은 시각 사이에 하루 어긋남
    days = (dt.datetime.now().astimezone() - (NOW - dt.timedelta(days=4))).days
    assert "협찬 제안" in t and "15:00 촬영" in t and f"{days}일째 답장 안 함" in t and "T12 웹 화면" in t


def test_home_shows_relogin_and_classify_failure(path):
    def unclassified(c):
        c.execute("INSERT INTO emails(account, id, thread_id, subject, received_at) VALUES ('personal', 'u1', 'u', '미분류 메일', ?)",
                  (NOW.isoformat(),))
    seed_brief(path, {"accounts": {"personal": "ok", "youtube": "needs_login"},
                      "account_errors": {"youtube": "토큰 없음"}, "classify": "limited"}, unclassified)
    t = client(path).get("/").text
    assert "[youtube] 재로그인 필요" in t and "메일 분류 한도 도달" in t and "미분류 메일" in t


def test_record_save_and_list(path):
    c = client(path)
    r = c.post("/record", data={"kind": "decision", "title": "독서 모임 중단", "body": "조회수 기준 미달", "date": "2026-12-01"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/record?saved=")
    t = c.get("/record").text
    assert "독서 모임 중단" in t and "결정" in t
    rid = r.headers["location"].split("=")[1]
    v = c.get(f"/record/{rid}").text
    assert "조회수 기준 미달" in v and "2026-12-01" in v
    conn = db.connect(path)  # 앱을 다시 켜도 남아 있음
    assert conn.execute("SELECT source_ref FROM records").fetchone()[0] == "web"
    conn.close()


@pytest.mark.parametrize("data", [{"kind": "brief", "title": "x"}, {"kind": "memo", "title": "  "},
                                  {"kind": "memo", "title": "x", "date": "12/01"}])
def test_record_rejects_bad_input(path, data):
    assert client(path).post("/record", data=data).status_code == 400


def test_stems():
    assert ask.stems("독서 모임은 왜 중단했지?") == ["독서", "모임", "중단"]
    assert ask.stems("독서모임 중단이유") == ["독서모임", "중단"]  # 붙여 쓴 불용어 떼기


@pytest.mark.parametrize("q", ["독서모임 중단이유", "독서 모임 중단 이유", "독서모임은 왜 중단했지"])
def test_candidates_ignore_spacing(path, q):
    c = db.connect(path)
    c.execute("INSERT INTO records(kind, date, title, body, source_ref) VALUES "
              "('decision', '2026-12-01', '독서 모임 중단', '목표 미달', 'web')")
    c.commit()
    assert [r["title"] for r in ask.candidates(c, q)] == ["독서 모임 중단"]


def test_vault_search_ignores_spacing(path):
    c = db.connect(path)
    c.execute("INSERT INTO records(kind, date, title, body, source_ref) VALUES "
              "('decision', '2026-12-01', '독서 모임 중단', '목표 미달 100%', 'web')")
    c.commit()
    assert [r["title"] for r in db.search_records(c, "독서모임")] == ["독서 모임 중단"]
    assert [r["title"] for r in db.search_records(c, "독서 모임")] == ["독서 모임 중단"]
    assert db.search_records(c, "50%") == []  # % 는 글자 그대로


def test_ask_no_candidates_says_none_without_calling_claude(path):
    def boom(*a):
        raise AssertionError("후보가 없으면 Claude를 부르지 않는다")
    db.connect(path).close()
    t = client(path, boom).get("/ask", params={"q": "화성 이주 계획은?"}).text
    assert '<div class="answer">없음</div>' in t


def test_ask_answers_with_sources(path):
    c = client(path, lambda prompt, *a: "조회수 기준에 못 미쳐 12월 1일에 중단하기로 했어요 [1].")
    c.post("/record", data={"kind": "decision", "title": "독서 모임 중단", "body": "12/1 판정: 조회수 기준 미달 → 중단"})
    c.post("/record", data={"kind": "memo", "title": "점심 메뉴", "body": "김치찌개"})
    t = c.get("/ask", params={"q": "독서 모임은 왜 중단했지?"}).text
    assert "중단하기로 했어요" in t and "독서 모임 중단" in t and "점심 메뉴" not in t


def test_ask_model_says_none(path):
    c = client(path, lambda *a: "없음")
    c.post("/record", data={"kind": "memo", "title": "모임 아이디어", "body": "요리 쇼츠"})
    r = ask.answer(db.connect(path), "모임 수익은 얼마였지?", lambda *a: "없음")
    assert r == {"answer": "없음", "sources": []}


def test_home_overview_cards_and_period(path):
    seed_brief(path)
    c = client(path)
    t = c.get("/").text
    for card in ('id="completion"', 'id="board"', 'id="pipeline"', 'id="missed"'):
        assert card in t
    assert "협찬 제안" in t  # 답장 필요 메일이 할 일로 들어옴
    assert 'href="/?period=30d" class="on"' in c.get("/?period=30d").text
    assert c.get("/?period=zzz").status_code == 200


def test_sidebar_source_status(path):
    seed_brief(path, {"accounts": {"personal": "needs_login"}, "classify": "ok"})
    t = client(path).get("/tasks").text
    assert 'class="dot bad"' in t and "personal: 재로그인 필요" in t


def test_tasks_add_move_and_reject(path):
    seed_brief(path)
    c = client(path)
    assert c.post("/tasks", data={"title": "썸네일 만들기", "due": "2026-12-12"}, follow_redirects=False).status_code == 303
    t = c.get("/tasks").text
    assert "썸네일 만들기" in t and "협찬 제안" in t and "메일" in t
    conn = db.connect(path)
    tid = conn.execute("SELECT id FROM tasks WHERE title = '썸네일 만들기'").fetchone()[0]
    conn.close()
    assert c.post(f"/tasks/{tid}/move", data={"status": "review"}, follow_redirects=False).status_code == 303
    t = c.get("/tasks").text
    review = t.split('id="col-review"')[1].split("</section>")[0]
    assert "썸네일 만들기" in review
    assert c.post(f"/tasks/{tid}/move", data={"status": "nope"}).status_code == 400
    assert c.post("/tasks/9999/move", data={"status": "done"}).status_code == 404
    assert c.post("/tasks", data={"title": "  "}).status_code == 400
    assert c.post("/tasks", data={"title": "x", "due": "12/12"}).status_code == 400


def test_record_tags_vault_graph(path):
    c = client(path)
    c.post("/record", data={"kind": "decision", "title": "독서 모임 중단", "body": "조회수 미달", "tags": "취미, #독서"})
    r = c.post("/record", data={"kind": "memo", "title": "독서 새 아이디어", "tags": "독서"}, follow_redirects=False)
    rid = r.headers["location"].split("=")[1]
    v = c.get("/vault").text
    assert "#독서 2" in v and "#취미 1" in v and "독서 모임 중단" in v
    v = c.get("/vault", params={"tag": "취미"}).text
    assert "독서 모임 중단" in v and "독서 새 아이디어" not in v.split('id="notes"')[1]
    assert "독서 모임 중단" in c.get("/vault", params={"q": "조회수"}).text
    assert "독서 모임 중단" in c.get(f"/record/{rid}").text  # 같은 태그의 기록
    c.post(f"/record/{rid}/tags", data={"tags": "아이디어"})
    assert "#아이디어" in c.get("/vault").text
    g = c.get("/graph").text
    import json
    data = json.loads(g.split('id="gdata" type="application/json">')[1].split("</script>")[0])
    ids = {n["id"] for n in data["nodes"]}
    assert {"t:독서", "t:아이디어", "t:취미"} <= ids and len(data["links"]) == 3
    assert c.post("/record/9999/tags", data={"tags": "x"}).status_code == 404


# ---------- 접속 허용 범위 (이 PC + Tailscale) ----------
@pytest.mark.parametrize("ip, host, ok", [
    ("127.0.0.1", "127.0.0.1:8765", True),
    ("127.0.0.1", "localhost:8765", True),
    ("100.101.2.3", "100.80.1.1:8765", True),           # Tailscale IPv4
    ("100.101.2.3", "my-pc.tail1234.ts.net:8765", True),  # MagicDNS
    ("100.101.2.3", "my-pc:8765", True),                 # MagicDNS 짧은 이름
    ("fd7a:115c:a1e0::5", "[fd7a:115c:a1e0::9]:8765", True),
    ("192.168.0.20", "192.168.0.10:8765", False),       # 같은 공유기 안 다른 기기
    ("8.8.8.8", "100.80.1.1:8765", False),              # 인터넷
    ("127.0.0.1", "evil.example.com", False),           # DNS 리바인딩
    ("100.101.2.3", "100.200.0.1:8765", False),          # 100.64/10 밖
])
def test_guard(path, ip, host, ok):
    c = TestClient(create_app(path, lambda *a: "없음", projects_root=path.parent / "no-root"), client=(ip, 5000))
    r = c.get("/", headers={"host": host})
    assert (r.status_code == 200) is ok
    if not ok:
        assert r.status_code == 403


# ---------- 폰 홈 화면 설치(PWA) ----------
def test_pwa_files(path):
    import json
    c = client(path)
    m = c.get("/static/manifest.webmanifest")
    assert m.status_code == 200
    info = json.loads(m.text)
    assert info["display"] == "standalone" and info["start_url"] == "/"
    for icon in info["icons"]:
        assert c.get(icon["src"]).headers["content-type"] == "image/png"
    sw = c.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert "caches" not in sw.text  # 메일 데이터를 폰에 캐시하지 않음
    page = c.get("/").text
    assert 'rel="manifest"' in page and "serviceWorker" in page


# ---------- 단계별 화면 ----------
def test_stage_pages(path):
    c = client(path)
    c.post("/tasks", data={"title": "A 요청", "due": ""})
    r = c.post("/tasks", data={"title": "B 검토", "due": "", "status": "review", "back": "/tasks/review"},
               follow_redirects=False)
    assert r.headers["location"] == "/tasks/review"
    review = c.get("/tasks/review").text
    assert 'id="stage-review"' in review and "B 검토" in review and "A 요청" not in review
    assert "회신을 기다리는 일" in review  # 단계 설명
    assert "A 요청" in c.get("/tasks/todo").text
    assert c.get("/tasks/nope").status_code == 404
    full = c.get("/tasks").text  # 합친 화면도 그대로
    assert "A 요청" in full and "B 검토" in full and 'href="/tasks/review"' in full


def test_move_returns_to_stage_page_only(path):
    c = client(path)
    c.post("/tasks", data={"title": "X", "due": ""})
    tid = db.connect(path).execute("SELECT id FROM tasks").fetchone()[0]
    r = c.post(f"/tasks/{tid}/move", data={"status": "doing", "back": "/tasks/todo"}, follow_redirects=False)
    assert r.headers["location"] == "/tasks/todo"
    r = c.post(f"/tasks/{tid}/move", data={"status": "todo", "back": "https://evil.example.com"}, follow_redirects=False)
    assert r.headers["location"] == "/tasks"
    assert c.post("/tasks", data={"title": "Y", "status": "done"}).status_code == 400


def test_pipeline_links_to_stage_pages(path):
    seed_brief(path)
    page = client(path).get("/").text
    for st in ("todo", "doing", "review", "done"):
        assert f'href="/tasks/{st}"' in page


def test_version_in_sidebar_and_dev_badge(tmp_path):
    import aios
    path = tmp_path / "a.db"
    r = client(path).get("/")
    assert f"v{aios.__version__}" in r.text and 'class="envtag"' not in r.text
    dev = TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path / "no-root", env="dev"))
    r = dev.get("/")
    assert 'class="envtag"' in r.text and "<title>[개발]" in r.text


class FakeSampler:
    def __init__(self, snap):
        self.snap, self.calls = snap, 0

    def snapshot(self):
        self.calls += 1
        return self.snap


SNAP = {"available": True, "at": "12:00:00",
        "total": {"cpu": 12.5, "mem": 66.0, "disk": 3.0, "net": 1.2, "gpu": 95.0},
        "detail": {"ncpu": 8, "mem_used_gb": 10.0, "mem_total_gb": 16.0,
                   "net": {"pct": 1.2, "nic": "이더넷", "up_mbps": 0.1, "down_mbps": 1.1},
                   "gpu": {"name": "GPU", "pct": 95.0, "mem_used_mb": 1000, "mem_total_mb": 8000, "mem_pct": 12.5, "temp": 50},
                   "drives": [{"name": "C:", "pct": 70.0, "used_gb": 70, "total_gb": 100}]},
        "procs": [{"pid": 10, "name": "a.exe", "cpu": 5.0, "mem_mb": 100, "mem": 0.6, "io_mbs": 0.1, "gpu": 0.0}]}


def sys_client(tmp_path, snap=SNAP):
    s = FakeSampler(snap)
    return TestClient(create_app(tmp_path / "a.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "no-root",
                                 env="prod", sampler=s)), s


def test_api_system_full_and_summary(tmp_path):
    c, s = sys_client(tmp_path)
    r = c.get("/api/system")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json()["procs"][0]["name"] == "a.exe"
    r = c.get("/api/system?summary=1").json()
    assert set(r) == {"available", "error", "at", "total", "short"} and r["total"]["gpu"] == 95.0
    assert r["short"] == {"mem": "10.0/16.0 GB", "gpu": "50°C", "net": "↑0.1 ↓1.1 Mbps", "cpu": "a.exe 5.0%"}
    assert s.calls == 2
    c2, _ = sys_client(tmp_path / "x", {"available": False, "error": "없음", "at": "12:00:00", "total": None})
    assert c2.get("/api/system?summary=1").json()["short"] == {"mem": None, "gpu": None, "net": None, "cpu": None}


def test_api_system_unavailable_passes_error(tmp_path):
    c, _ = sys_client(tmp_path, {"available": False, "error": "psutil이 설치되지 않았어요"})
    assert c.get("/api/system?summary=1").json()["error"] == "psutil이 설치되지 않았어요"


def test_system_page_and_nav(tmp_path):
    c, s = sys_client(tmp_path)
    r = c.get("/system")
    assert r.status_code == 200
    assert 'id="sys-page"' in r.text and "/tools/system/sysmon.js" in r.text
    assert "프로세스별 네트워크" in r.text  # 측정 한계 안내
    assert 'href="/tools/system" class="on"' in r.text
    assert s.calls == 0  # 화면은 측정하지 않고, 브라우저가 /api/system 을 부른다
    assert "종료" not in r.text  # 읽기 전용: 프로세스 조작 없음


def test_overview_has_no_system_card(tmp_path):
    """PRD v2 F24: 시스템 모니터는 도구 — 개요 카드 없음, 메뉴 아래쪽 도구 묶음에만."""
    c, s = sys_client(tmp_path)
    r = c.get("/")
    assert 'id="system"' not in r.text and 'id="sys-bars"' not in r.text and "/tools/system/sysmon.js" not in r.text
    aside = r.text.split("<aside>")[1].split("</aside>")[0]
    assert aside.index('href="/tools/system"') > aside.index("도구")
    assert s.calls == 0


def test_api_system_guarded(tmp_path):
    c = TestClient(create_app(tmp_path / "a.db", lambda *a: "없음", projects_root=tmp_path / "no-root",
                              env="prod", sampler=FakeSampler(SNAP)), client=("8.8.8.8", 5000))
    assert c.get("/api/system").status_code == 403


def test_sysmon_js_served(tmp_path):
    c, _ = sys_client(tmp_path)
    r = c.get("/tools/system/sysmon.js")
    assert r.status_code == 200 and "/api/system" in r.text
