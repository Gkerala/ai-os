import datetime as dt
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from aios import db, jobs, tasks
from aios.web.app import create_app
from aios_restore import restore, restore_status


def make_restore(root):
    base = root / "restore"
    (base / "app-a" / "docs" / "restore").mkdir(parents=True)
    (base / "app-a" / "docs" / "restore" / "STATE.md").write_text(
        "# 복원 상태: ABC — 예시 앱\n\n## 현재 단계\n3단계 — 재구현\n\n## 다음 할 일\n- T4 로그인\n\n"
        "## 미해결\n- 사진 인식 → **I-22 진행 중**: 수집 끝\n| 표 | 진행 중 |\n", encoding="utf-8")
    (base / "notes").mkdir()  # STATE 없는 폴더는 무시
    (base / "CATALOG.md").write_text(
        "| # | 폴더 | 선택 |\n|---|---|---|\n| 1 | `a` | ✅ |\n| 2 | `b` | |\n| 3 | `c` | |\n", encoding="utf-8")


def test_restore_status(tmp_path):
    make_restore(tmp_path)
    p = restore_status.project(tmp_path / "restore" / "app-a")
    assert (p["name"], p["title"], p["stage"], p["next"]) == ("app-a", "ABC — 예시 앱", "3단계 — 재구현", "T4 로그인")
    assert p["active"] == ["사진 인식 → I-22 진행 중: 수집 끝"]  # 표 줄은 빼고
    assert (p["last_commit"], p["dirty"]) == ("", False)  # git 저장소가 아니면 비움
    assert restore_status.project(tmp_path / "restore" / "notes") is None


def test_restore_reads_git(tmp_path):
    make_restore(tmp_path)
    d = tmp_path / "restore" / "app-a"
    run = lambda *a: subprocess.run(["git", *a], cwd=d, check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "I-23: 테스트 커밋")
    p = restore_status.project(d)
    assert p["last_commit"] == "I-23: 테스트 커밋" and p["dirty"] is False
    (d / "new.txt").write_text("x", encoding="utf-8")
    assert restore_status.project(d)["dirty"] is True


IMP = """| ID | 내용 | 이유 | 비용 | 효과 | 상태 |
|---|---|---|---|---|---|
| I-01 | 원본 기능 | - | - | - | 복원에 포함 |
| I-02 | **로그인** 개선 | a | 하 | 상 | 완료 (12-08) |
| I-03 | 사진 인식 | b | 중 | 상 | 진행 중 |
| I-04 | 배포 | c | 상 | 중 | 보류 |
| I-05 | 다크 모드 | d | 하 | 하 | 완료 |
"""
LOG = """# CHANGELOG

## 결정 기록

- 2026-12-07: 방침 <b>정함</b>

## I-02 로그인 개선 — 2026-12-08

- 추가: `login.py`, **합격**
| 항목 | 전 | 후 |
|---|---|---|
| 감량 | 0.85 | 0.80 |
"""


def add_improvements(root):
    d = root / "restore" / "app-a" / "docs" / "restore"
    (d / "improvements.md").write_text(IMP, encoding="utf-8")
    (d / "CHANGELOG.md").write_text(LOG, encoding="utf-8")


def test_restore_progress_and_detail(tmp_path):
    make_restore(tmp_path)
    add_improvements(tmp_path)
    p = restore_status.project(tmp_path / "restore" / "app-a")
    assert p["progress"] == {"done": 2, "active": 1, "held": 1, "waiting": 0, "total": 4, "left": 2, "pct": 50}
    assert [i["id"] for i in p["active_items"]] == ["I-03"]
    d = restore_status.detail(tmp_path, "app-a")
    assert d["improvements"][0]["title"] == "로그인 개선"
    assert [(s["title"], s["date"]) for s in d["changelog"]] == [("결정 기록", ""), ("I-02 로그인 개선", "2026-12-08")]
    assert restore_status.detail(tmp_path, "..") is None and restore_status.detail(tmp_path, "notes") is None


def test_restore_page_and_home_donut(tmp_path):
    make_restore(tmp_path)
    add_improvements(tmp_path)
    c = TestClient(create_app(tmp_path / "t.db", lambda *a: "없음", guard=False, projects_root=tmp_path))
    c.post("/tasks", data={"title": "[복원·개선] abc 예시 앱 (1-1)", "due": "", "status": "doing"})
    c.post("/tasks/1/items", data={"title": "세부 항목은 무시됨", "back": "/tasks"})  # 복원 진행도가 우선
    jobs.run_all(tmp_path / "t.db", tmp_path)  # 화면은 캐시만 읽으므로 주기 작업을 한 번 돌림
    home = c.get("/").text
    section = home.split('id="progress"')[1].split("</section>")[0]
    assert 'href="/restore/app-a"' in section and "진행도 50%" in section and "개선 목록 기준" in section
    assert 'href="/tasks/doing#task-1"' in section and "abc 예시 앱 (1-1)" in section
    assert "세부 항목 기준" not in section and "더 보기" not in section
    assert "후보" not in section and "최근 커밋" not in section and "3단계" not in section
    assert 'id="task-1"' in c.get("/tasks/doing").text
    page = c.get("/restore/app-a").text
    assert "I-02 로그인 개선" in page and "<code>login.py</code>" in page and "<b>합격</b>" in page
    assert "&lt;b&gt;정함&lt;/b&gt;" in page  # 원문 HTML은 글자로
    assert "<th>항목</th>" in page and "<td>감량</td>" in page
    assert c.get("/restore/notes").status_code == 404 and c.get("/restore/..%2F..").status_code == 404


def test_home_open_tasks_capped_at_five(tmp_path):
    """'오늘' 큐: 진행·검토 중(또는 오늘 마감) 할 일만 5줄까지, 요청 상태는 건수만."""
    c = TestClient(create_app(tmp_path / "t.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none"))
    for i in range(7):
        c.post("/tasks", data={"title": f"할 일 {i}", "due": "", "status": "doing"})
    c.post("/tasks", data={"title": "요청만", "due": ""})
    page = c.get("/").text
    section = page.split('id="mytasks"')[1].split("</section>")[0]
    assert section.count('class="q plain"') == 5 and "2건 더 보기" in section and "요청만" not in section
    assert "요청 상태인 할 일 1건" in section
    assert 'data-view="table"' in page or "chan-toggle" not in page


def make_working(root, n):
    """improvements.md가 있는 복원 프로젝트 n개 (P0…)."""
    for i in range(n):
        d = root / "restore" / f"proj-{i}" / "docs" / "restore"
        d.mkdir(parents=True)
        (d / "STATE.md").write_text(f"# 복원 상태: P{i} — 프로젝트 {i}\n", encoding="utf-8")
        (d / "improvements.md").write_text(IMP, encoding="utf-8")


def test_restore_working_matches_doing_tasks(tmp_path):
    make_working(tmp_path, 2)
    rows = [{"id": 1, "title": "[복원·개선] P1 앱", "status": "doing"},
            {"id": 2, "title": "[복원·개선] P0 앱", "status": "todo"},  # 진행 아님
            {"id": 3, "title": "P0 메모", "status": "doing"},  # 복원 할 일 아님
            {"id": 4, "title": "[복원·개선] 없는 프로젝트", "status": "doing"}]
    m = restore_status.match(tmp_path, rows)
    assert list(m) == [1] and (m[1]["name"], m[1]["short"]) == ("proj-1", "P1")
    assert m[1]["progress"]["pct"] == 50
    assert restore_status.match(tmp_path / "none", rows) == {}
    assert restore_status.short_name("ABC — 식단 앱", "diet") == "ABC"
    assert restore_status.short_name("제목만", "diet") == "diet"


def progress_section(c):
    return c.get("/").text.split('id="progress"')[1].split("</section>")[0]


def test_home_progress_caps_at_three(tmp_path):
    make_working(tmp_path, 4)
    c = TestClient(create_app(tmp_path / "t.db", lambda *a: "없음", guard=False, projects_root=tmp_path))
    for i in range(4):
        c.post("/tasks", data={"title": f"[복원·개선] P{i} 앱", "due": "", "status": "doing"})
    c.post("/tasks", data={"title": "요청 단계는 안 셈", "due": ""})
    jobs.run_all(tmp_path / "t.db", tmp_path)  # 화면은 캐시만 읽으므로 주기 작업을 한 번 돌림
    section = progress_section(c)
    assert section.count('class="pgt-row"') == 4 and "진행도 50%" in section and "더 보기" not in section
    assert "/restore/proj-3" in section and "요청 단계" not in section


def test_home_progress_items_and_empty(tmp_path):
    c = TestClient(create_app(tmp_path / "t.db", lambda *a: "없음", guard=False, projects_root=tmp_path / "none"))
    c.post("/tasks", data={"title": "채널 점검", "due": "", "status": "doing"})
    c.post("/tasks", data={"title": "업데이트", "due": "", "status": "doing"})
    section = progress_section(c)
    assert section.count('class="pgt-row"') == 2 and section.count("세부 항목 없음") == 2
    assert 'class="meta" href="/tasks/doing#task-1"' in section
    for t in ("a", "b", "c", "d"):
        c.post("/tasks/1/items", data={"title": t, "back": "/tasks/doing"})
    c.post("/tasks/items/1/toggle", data={"back": "/tasks/doing"})
    section = progress_section(c)
    assert "채널 점검 진행도 25%" in section and "세부 항목 기준" in section
    assert section.count("세부 항목 없음") == 1  # 업데이트는 아직 없음
    assert "더 보기" not in section


def test_restore_off_when_projects_root_empty(tmp_path):
    """projects_root를 비워 두면(설정 기본값) 복원 현황을 아예 읽지 않는다."""
    assert restore_status.restore_dir("") is None and restore_status.restore_dir(None) is None
    assert restore_status.restore_dir(".") is None and restore_status.restore_dir(Path("")) is None  # 앱은 빈 값을 Path("")로 넘긴다
    assert restore.scan_restore("") == {}
    assert restore_status.match("", [{"id": 1, "title": "[복원·개선] P0", "status": "doing"}]) == {}
    assert restore_status.detail("", "app-a") is None


def test_home_wide_details_restore(tmp_path):
    make_restore(tmp_path)
    add_improvements(tmp_path)
    c = TestClient(create_app(tmp_path / "t.db", lambda *a: "없음", guard=False, projects_root=tmp_path))
    c.post("/tasks", data={"title": "[복원·개선] ABC 앱", "due": "", "status": "doing"})
    jobs.run_all(tmp_path / "t.db", tmp_path)
    prog = c.get("/").text.split('id="progress"')[1].split("</section>")[0]
    assert "I-03 사진 인식" in prog  # 복원: 진행 중 개선


def setup(tmp_path):
    make_restore(tmp_path)
    (tmp_path / "restore" / "app-a" / "docs" / "restore" / "improvements.md").write_text(IMP, encoding="utf-8")
    path = tmp_path / "t.db"
    c = TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path), follow_redirects=False)
    c.post("/tasks", data={"title": "[복원·개선] ABC 앱", "due": "", "status": "doing"})
    c.post("/tasks/1/items", data={"title": "손으로 넣은 항목", "back": "/tasks"})
    return path, c


def test_get_requests_do_not_touch_restore_folders(tmp_path, monkeypatch):
    path, c = setup(tmp_path)
    jobs.run_all(path, tmp_path)

    def boom(*a, **k):
        raise AssertionError("화면 요청 중 밖 폴더/git 접근")
    for mod, name in ((subprocess, "run"), (restore_status, "detail"), (restore_status, "match"),
                      (restore_status, "project")):
        monkeypatch.setattr(mod, name, boom)
    for url in ("/", "/tasks", "/tasks/doing", "/restore/app-a"):
        assert c.get(url).status_code == 200, url
    assert "/restore/app-a" in c.get("/").text


def test_restore_items_sync_one_way(tmp_path):
    path, c = setup(tmp_path)
    jobs.run_all(path, tmp_path)
    conn = db.connect(path)
    items = tasks.all_tasks(conn)[0]["items"]
    restore = [i for i in items if i["source"] == "restore"]
    assert [(i["ext_ref"], i["done"]) for i in restore] == [
        ("app-a:I-02", 1), ("app-a:I-03", 0), ("app-a:I-04", 0), ("app-a:I-05", 1)]
    assert any(i["source"] == "manual" for i in items)
    # 복원 항목은 화면에서 못 바꾼다
    assert c.post(f"/tasks/items/{restore[0]['id']}/toggle", data={"back": "/tasks"}).status_code == 404
    assert c.post(f"/tasks/items/{restore[0]['id']}/delete", data={"back": "/tasks"}).status_code == 404
    page = c.get("/tasks").text
    assert "개선 목록" in page and f'action="/tasks/items/{restore[0]["id"]}/toggle"' not in page
    # 파일이 바뀌면 다음 주기 작업에 반영: I-03 완료, I-04 사라짐
    imp = tmp_path / "restore" / "app-a" / "docs" / "restore" / "improvements.md"
    imp.write_text(IMP.replace("| 진행 중 |", "| 완료 |").replace("| I-04 | 배포 | c | 상 | 중 | 보류 |\n", ""), encoding="utf-8")
    jobs.run_all(path, tmp_path)
    restore = [i for i in tasks.all_tasks(conn)[0]["items"] if i["source"] == "restore"]
    assert [(i["ext_ref"], i["done"]) for i in restore] == [("app-a:I-02", 1), ("app-a:I-03", 1), ("app-a:I-05", 1)]
    # 진행도 카드는 복원 항목만으로 100%
    home = c.get("/").text.split('id="progress"')[1].split("</section>")[0]
    assert "진행도 100%" in home and "개선 목록 기준" in home
    conn.close()


def test_git_hides_console_window(tmp_path, monkeypatch):
    from aios.proc import NO_WINDOW
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda a, **k: seen.append(k.get("creationflags")) or subprocess.CompletedProcess(a, 1, "", ""))
    restore_status._git(tmp_path, "status")
    assert seen == [NO_WINDOW]
