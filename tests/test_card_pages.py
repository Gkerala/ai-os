"""개요 카드마다 자기 페이지 (PRD F33) + 메뉴 묶음 (F34)."""
import datetime as dt
import re

from fastapi.testclient import TestClient

from aios import db
from aios.brief import build
from aios.collect import calendar
from aios.web.app import create_app


def app(tmp_path, seed=None):
    path = tmp_path / "t.db"
    c = db.connect(path)
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    if seed:
        seed(c)
    c.commit()
    build.save(c, build.build(c, None, {"accounts": {"personal": "ok"}, "classify": "ok"}))
    c.close()
    return TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path / "no-root", env="prod"))


def test_every_overview_card_links_to_its_page(tmp_path):
    cl = app(tmp_path)
    t = cl.get("/").text
    for sec, href in [("completion", "/tasks/stats"), ("board", "/tasks/stats#board"), ("pipeline", "/tasks/stats#pipeline"),
                      ("missed", "/brief/missed"), ("mytasks", "/tasks"), ("progress", "/progress"),
                      ("events", "/calendar"), ("projects", "/projects"), ("reply", "/mail?label=reply_needed")]:
        block = t.split(f'id="{sec}"', 1)[1][:600]
        assert f'href="{href}' in block, sec  # v0.15 '오늘' 화면: 줄·묶음마다 자기 화면 링크 ('자세히 →' 문구는 없앰)
    for href in ("/tasks/stats", "/progress", "/calendar", "/projects", "/mail", "/brief/missed", "/habits", "/more"):
        assert cl.get(href).status_code == 200, href


def test_today_screen_and_merged_menu(tmp_path):
    """v0.15 디자인 개편: 개요 = '오늘'(히어로 + 지금 큐 + 흐름), 메뉴 20 → 14, 합친 묶음은 화면 위 탭."""
    cl = app(tmp_path)
    t = cl.get("/").text
    assert 'class="hero"' in t and 'id="now"' in t and 'class="flow"' in t
    side = t.split("<aside>", 1)[1].split("</aside>", 1)[0]
    for gone in ('href="/brief"', 'href="/brief/missed"', 'href="/tasks/stats"', 'href="/projects"', 'href="/weight"',
                 'href="/profile"', 'href="/graph"', 'href="/record"'):
        assert gone not in side, gone
    for page, tabs in (("/tasks/stats", ("/progress", "/tasks/stats", "/projects")), ("/projects", ("/progress",)),
                       ("/graph", ("/vault", "/record")), ("/weight", ("/diet", "/profile"))):
        r = cl.get(page)
        assert r.status_code == 200, page
        sub = r.text.split('class="subnav"', 1)[1].split("</nav>", 1)[0]
        assert all(f'href="{h}"' in sub for h in tabs), page
    assert 'class="subnav"' not in cl.get("/mail").text
    assert "OVERVIEW" not in t and "자세히 →" not in t


def test_menu_groups(tmp_path):
    t = app(tmp_path).get("/").text
    heads = re.findall(r'<div class="navh">([^<]+)</div>', t)
    assert heads[:4] == ["일", "생활", "기록", "도구"]
    for href in ("/mail", "/calendar", "/progress", "/projects"):
        assert f'href="{href}"' in t


def _task(c, title, status, due=None, updated="2026-12-09T10:00:00+09:00"):
    c.execute("INSERT INTO tasks(title, status, due, source, created_at, updated_at) VALUES (?, ?, ?, 'manual', ?, ?)",
              (title, status, due, "2026-12-01T09:00:00+09:00", updated))


def test_tasks_stats_page_lists_and_period(tmp_path):
    today = dt.date.today()
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")

    def seed(c):
        _task(c, "오늘 마감", "todo", today.isoformat())
        _task(c, "다음 주 안", "doing", (today + dt.timedelta(days=3)).isoformat())
        _task(c, "언젠가", "todo")
        _task(c, "어제 끝냄", "done", updated=now)
        _task(c, "옛날에 끝냄", "done", updated="2026-01-01T09:00:00+09:00")
    cl = app(tmp_path, seed)
    t = cl.get("/tasks/stats").text
    board = t.split('id="board"', 1)[1].split('id="done"', 1)[0]
    assert board.index("오늘 마감") < board.index("다음 주 안") < board.index("언젠가")
    done = t.split('id="done"', 1)[1]
    assert "어제 끝냄" in done and "옛날에 끝냄" not in done
    assert "옛날에 끝냄" not in cl.get("/tasks/stats?period=30d").text
    assert cl.get("/tasks/stats?period=bogus").status_code == 200
    assert cl.get("/tasks/doing").status_code == 200 and cl.get("/tasks/nope").status_code == 404


def test_progress_page_shows_all_active(tmp_path):
    def seed(c):
        for i in range(5):
            _task(c, f"진행 {i}", "doing")
        _task(c, "검토 중", "review")
        _task(c, "아직", "todo")
    t = app(tmp_path, seed).get("/progress").text
    body = t.split('id="progress-all"', 1)[1]
    assert all(f"진행 {i}" in body for i in range(5)) and "검토 중" in body and "아직" not in body


def test_calendar_upcoming_groups_and_hides_past(tmp_path):
    today = dt.date(2026, 12, 10)

    def seed(c):
        rows = [("e1", "지난 일정", "2026-12-09T10:00:00+09:00"), ("e2", "오늘 오후", "2026-12-10T15:00:00+09:00"),
                ("e3", "오늘 종일", "2026-12-10"), ("e4", "다음 주", "2026-12-15T09:00:00+09:00"), ("e5", "먼 미래", "2027-01-30")]
        for i, title, start in rows:
            c.execute("INSERT INTO events VALUES ('personal', ?, ?, ?, NULL, NULL, '개인')", (i, title, start))
    path = tmp_path / "c.db"
    c = db.connect(path)
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    seed(c)
    c.commit()
    g = calendar.upcoming(c, today, days=7)
    assert [x["date"] for x in g] == ["2026-12-10", "2026-12-15"]
    assert [e["title"] for e in g[0]["items"]] == ["오늘 종일", "오늘 오후"]
    assert [x["date"] for x in calendar.upcoming(c, today, days=30)][-1] == "2026-12-15"
    c.close()
    assert app(tmp_path).get("/calendar?days=99").status_code == 200


def test_projects_page_lists_db_projects(tmp_path):
    def seed(c):
        c.execute("INSERT INTO projects VALUES ('C:/projects/demo', '3 구현', 'T9 다음 일', '2026-12-10')")
    t = app(tmp_path, seed).get("/projects").text
    body = t.split('id="projects-all"', 1)[1]
    assert "demo" in body and "3 구현" in body and "T9 다음 일" in body


def _mail(c, i, subject, label="reply_needed", days=0, due=None):
    at = (dt.datetime.now().astimezone() - dt.timedelta(days=days, hours=1)).isoformat(timespec="seconds")
    c.execute("INSERT INTO emails(account, id, thread_id, sender, subject, snippet, received_at, label, due) "
              "VALUES ('personal', ?, ?, '보낸이', ?, '', ?, ?, ?)", (f"m{i}", f"t{i}", subject, at, label, due))


def test_today_missed_mails_shown_once_with_button(tmp_path):
    """놓친 메일은 '놓친 일' 묶음에 한 번, 처리 버튼과 함께. 최신 메일이 많아도 밀려나지 않는다 (검증 지적 v0.16.0)."""
    def seed(c):
        for i in range(10):
            _mail(c, i, f"새 메일 {i}")
        _mail(c, 50, "오래된 메일", days=10)
        _mail(c, 51, "기한 지난 메일", due=(dt.date.today() - dt.timedelta(days=2)).isoformat())
    t = app(tmp_path, seed).get("/").text
    now = t.split('id="now"', 1)[1].split('class="flow-col"', 1)[0]
    missed_g = now.split('id="missed"', 1)[1].split('id="reply"', 1)[0]
    for subj, mid in (("오래된 메일", "m50"), ("기한 지난 메일", "m51")):
        assert subj in missed_g and f'name="id" value="{mid}"' in missed_g, subj
        assert now.count(f">{subj}<") == 1, subj


def test_today_missed_mail_without_brief(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect(path)
    c.execute("INSERT INTO accounts VALUES ('personal', 'p@example.com')")
    _mail(c, 1, "브리핑 전 놓친 메일", days=10)
    c.commit()
    c.close()
    cl = TestClient(create_app(path, lambda *a: "없음", guard=False, projects_root=tmp_path / "no-root", env="prod"))
    t = cl.get("/").text
    assert "브리핑 전 놓친 메일" in t.split('id="missed"', 1)[1] and "지금 처리할 것은 없어요" not in t


def test_font_bundled_and_missed_link(tmp_path):
    cl = app(tmp_path)
    t = cl.get("/").text
    assert '@font-face { font-family:"Pretendard Variable"' in t and "fonts.googleapis" not in t and "jsdelivr" not in t
    r = cl.get("/static/fonts/PretendardVariable.woff2")
    assert r.status_code == 200 and r.content[:4] == b"wOF2"
