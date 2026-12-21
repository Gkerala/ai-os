"""프로젝트 현황에서 같은 프로젝트의 git worktree 사본 빼기 (v0.11.3). 폴더는 합성."""
from pathlib import Path

from aios import db, jobs
from aios.collect import projects

STATE = "- 현재 단계: 3 구현\n- 다음 할 일: T1\n"


def make(root: Path, name: str, gitdir: str | None = None) -> Path:
    p = root / name
    (p / "docs" / "dev-flow").mkdir(parents=True)
    (p / "docs" / "dev-flow" / "STATE.md").write_text(STATE, encoding="utf-8")
    if gitdir is None:
        (p / ".git").mkdir()
    else:
        (p / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    return p


def test_worktree_copy_dropped_only_when_main_listed(tmp_path):
    main = make(tmp_path, "app")
    make(tmp_path, "app-live", gitdir=f"{main.as_posix()}/.git/worktrees/app-live")       # 본 저장소가 목록에 있음 → 뺌
    make(tmp_path, "solo-wt", gitdir=f"{(tmp_path / 'elsewhere' / 'solo').as_posix()}/.git/worktrees/solo-wt")  # 본 저장소가 밖 → 남김
    make(tmp_path, "other")
    c = db.connect(tmp_path / "t.db")
    rows = projects.collect(c, tmp_path)
    assert sorted(Path(r["path"]).name for r in rows) == ["app", "other", "solo-wt"]
    assert projects.worktree_main(tmp_path / "app") is None
    assert projects.worktree_main(tmp_path / "app-live") == main


def test_old_rows_disappear_on_web_start_refresh(tmp_path):
    main = make(tmp_path, "app")
    live = make(tmp_path, "app-live", gitdir=f"{main}\\.git\\worktrees\\app-live")  # Windows 경로 모양
    c = db.connect(tmp_path / "t.db")
    with c:  # 예전 수집이 넣어 둔 사본 줄
        c.execute("INSERT INTO projects(path, stage, next_step, updated_at) VALUES (?, 's', 'n', 't')", (str(live),))
    c.close()
    jobs.run_all(tmp_path / "t.db", tmp_path)  # 웹 시작 때·30분마다 도는 작업 (플러그인 훅)
    c = db.connect(tmp_path / "t.db")
    assert [Path(r[0]).name for r in c.execute("SELECT path FROM projects")] == ["app"]
