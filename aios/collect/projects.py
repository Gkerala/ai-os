"""F4 프로젝트 현황: projects_root 아래 `docs/dev-flow/STATE.md`·`docs/restore/STATE.md`에서
현재 단계·다음 할 일을 한 줄씩 읽는다.

두 형식을 읽는다.
- dev-flow:  `- 현재 단계: 3 구현` / `- 다음 할 일: T5 ...`
- restore:   `## 현재 단계` 다음 문단 / `## 다음 할 일` 다음 첫 항목
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sqlite3
from pathlib import Path

STATE_FILES = ("docs/dev-flow/STATE.md", "docs/restore/STATE.md")
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "build", "data", "sources", "extracted", ".gradle"}
MAX_DEPTH = 3
LINE_MAX = 160


def _clean(s: str) -> str:
    s = re.sub(r"\*\*|`", "", s).strip()
    s = re.sub(r"^[-*]\s+", "", s)
    return s if len(s) <= LINE_MAX else s[:LINE_MAX - 1] + "…"


def parse_state(text: str) -> tuple[str | None, str | None]:
    stage = nxt = None
    m = re.search(r"^\s*-\s*현재 단계\s*[:：]\s*(.+)$", text, re.M)
    if m:
        stage = _clean(m.group(1))
    m = re.search(r"^\s*-\s*다음 할 일\s*[:：]\s*(.+)$", text, re.M)
    if m:
        nxt = _clean(m.group(1))

    def section(title):
        m = re.search(rf"^##\s*{title}\s*$\n(.*?)(?=^##\s|\Z)", text, re.M | re.S)
        if not m:
            return None
        for line in m.group(1).splitlines():
            if line.strip():
                return _clean(line)
        return None

    stage = stage or section("현재 단계")
    nxt = nxt or section("다음 할 일")
    return stage, nxt


def find_state_files(root: Path) -> list[Path]:
    found = []
    root = Path(root)
    for dirpath, dirnames, _ in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        if depth >= MAX_DEPTH:
            dirnames[:] = []
        for rel in STATE_FILES:
            p = Path(dirpath) / rel
            if p.is_file():
                found.append(p)
    return found


def project_root_of(state_file: Path) -> Path:
    return state_file.parent.parent.parent


def worktree_main(project: Path) -> Path | None:
    """git worktree(`.git`이 폴더가 아니라 'gitdir: <본 저장소>/.git/worktrees/<이름>' 파일)이면 본 저장소 폴더, 아니면 None."""
    g = Path(project) / ".git"
    if not g.is_file():
        return None
    try:
        line = g.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    m = re.match(r"gitdir:\s*(.+?)[\\/]\.git[\\/]worktrees[\\/][^\\/]+\s*$", line)
    return Path(m.group(1)) if m else None


def drop_worktree_copies(roots: list[Path]) -> list[Path]:
    """같은 프로젝트의 worktree 사본을 뺀다: 본 저장소도 목록에 있을 때만 (예: 개발 폴더 + 운영용 worktree → 개발 폴더만).
    본 저장소가 목록에 없는 worktree는 그 프로젝트의 유일한 줄이므로 남긴다 (0.11.3)."""
    keys = {os.path.normcase(os.path.abspath(r)) for r in roots}
    out = []
    for r in roots:
        main = worktree_main(r)
        if main is not None and os.path.normcase(os.path.abspath(main)) in keys:
            continue
        out.append(r)
    return out


def collect(conn: sqlite3.Connection, root: Path) -> list[dict]:
    """projects 표를 통째로 다시 쓴다(지운 뒤 넣음) — 빠진 프로젝트(예: worktree 사본)의 옛 줄도 이때 사라진다."""
    rows = []
    if not root or str(root) in ("", "."):  # projects_root를 비워 두면 프로젝트 현황을 쓰지 않는다
        return rows
    files = find_state_files(root)
    keep = {os.path.normcase(os.path.abspath(p)) for p in drop_worktree_copies(list(dict.fromkeys(project_root_of(f) for f in files)))}
    for f in files:
        if os.path.normcase(os.path.abspath(project_root_of(f))) not in keep:
            continue
        stage, nxt = parse_state(f.read_text(encoding="utf-8", errors="replace"))
        updated = dt.datetime.fromtimestamp(f.stat().st_mtime).astimezone().isoformat(timespec="seconds")
        rows.append({"path": str(project_root_of(f)), "stage": stage, "next_step": nxt, "updated_at": updated})
    with conn:
        conn.execute("DELETE FROM projects")
        conn.executemany("INSERT OR REPLACE INTO projects(path, stage, next_step, updated_at) "
                         "VALUES (:path, :stage, :next_step, :updated_at)", rows)
    return rows
