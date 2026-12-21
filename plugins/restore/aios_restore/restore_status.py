"""프로젝트 복원 현황: `<projects_root>/restore/<폴더>/docs/restore/`의 STATE.md·improvements.md·CHANGELOG.md를 읽는다.

개요 '진행도' 카드(`match`)는 진행 중인 [복원·개선] 할 일과 짝지은 프로젝트의 개선 진행도만 낸다.
상세 화면(`detail`)은 STATE.md 제목(예: "# 복원 상태: ABC — ..."), 현재 단계, 다음 할 일,
"진행 중"이라고 적힌 줄, 그리고 git 마지막 커밋·작업 중(커밋 안 한 변경) 여부를 읽는다.
STATE.md의 '현재 단계' 줄이 늦게 갱신돼도 진행 중 항목과 커밋으로 최신 상황이 보이게 하려는 것.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from aios_projects.projects import _clean, parse_state
from aios.proc import NO_WINDOW

TASK_PREFIX = "[복원·개선]"
_TITLE = re.compile(r"^#\s*(?:복원 상태\s*[:：]\s*)?(.+)$", re.M)
MAX_ACTIVE = 3
_IMP = re.compile(r"^\|\s*(I-\d+)\s*\|")
NOT_IMPROVEMENT = ("복원에 포함", "해당 없음")


def status_kind(status: str) -> str:
    s = status.strip()
    for kind, words in (("done", ("완료",)), ("active", ("진행 중", "진행중")), ("held", ("보류",))):
        if s.startswith(words):
            return kind
    return "waiting"


def improvements(text: str) -> list[dict]:
    """improvements.md 표: | ID | 내용 | 이유 | 비용 | 효과 | 상태 | — 복원에 포함·해당 없음 줄은 개선이 아니라서 뺀다."""
    out = []
    for line in text.splitlines():
        if not _IMP.match(line):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        status = cells[-1]
        if status.startswith(NOT_IMPROVEMENT):
            continue
        out.append({"id": cells[0], "title": re.sub(r"~~|\*\*|`", "", cells[1]), "status": status,
                    "kind": status_kind(status)})
    return out


def progress(items: list[dict]) -> dict:
    n = {k: sum(i["kind"] == k for i in items) for k in ("done", "active", "held", "waiting")}
    total = len(items)
    return {**n, "total": total, "left": total - n["done"], "pct": round(100 * n["done"] / total) if total else 0}


def changelog(text: str) -> list[dict]:
    """CHANGELOG.md의 '## 제목 — 날짜' 절을 순서대로. 본문은 원문 그대로(화면에서 간단히 그림)."""
    parts = re.split(r"^##\s+", text, flags=re.M)[1:]
    out = []
    for part in parts:
        head, _, body = part.partition("\n")
        m = re.match(r"(.+?)\s+—\s+(\d{4}-\d{2}-\d{2})\s*$", head.strip())
        title, date = (m.group(1), m.group(2)) if m else (head.strip(), "")
        out.append({"title": title, "date": date, "body": body.strip()})
    return out


def _git(cwd: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=5,
                           creationflags=NO_WINDOW)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _active(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        if "진행 중" in line and not line.lstrip().startswith(("#", "<!--", "|")):
            out.append(_clean(line))
    return out[:MAX_ACTIVE]


def project(d: Path) -> dict | None:
    state = d / "docs" / "restore" / "STATE.md"
    if not state.exists():
        return None
    text = state.read_text(encoding="utf-8")
    stage, nxt = parse_state(text)
    m = _TITLE.search(text)
    title = _clean(m.group(1)) if m else d.name
    last = _git(d, "log", "-1", "--format=%ad\t%s", "--date=short")
    date, _, subject = last.partition("\t")
    dirty = bool(_git(d, "status", "--porcelain")) if last else False
    imp_file = d / "docs" / "restore" / "improvements.md"
    imps = improvements(imp_file.read_text(encoding="utf-8")) if imp_file.exists() else []
    return {"name": d.name, "title": title, "stage": stage or "?", "next": nxt or "", "active": _active(text),
            "last_date": date, "last_commit": _clean(subject) if subject else "", "dirty": dirty,
            "progress": progress(imps), "active_items": [i for i in imps if i["kind"] == "active"]}


def restore_dir(projects_root: Path | str | None) -> Path | None:
    """`<projects_root>/restore`. projects_root를 비워 두면(설정 기본값) None — 복원 현황을 쓰지 않는다."""
    if not projects_root or str(projects_root) in ("", "."):
        return None
    return Path(projects_root) / "restore"


def detail(projects_root: Path | str, name: str) -> dict | None:
    """자세히 보기: 개선 목록 전체와 CHANGELOG 절. name은 restore 아래 실제 폴더 이름만 받는다."""
    base = restore_dir(projects_root)
    if base is None or not base.is_dir() or name not in {d.name for d in base.iterdir() if d.is_dir()}:
        return None
    d = base / name
    info = project(d)
    if not info:
        return None
    imp_file, log_file = d / "docs" / "restore" / "improvements.md", d / "docs" / "restore" / "CHANGELOG.md"
    info["improvements"] = improvements(imp_file.read_text(encoding="utf-8")) if imp_file.exists() else []
    info["changelog"] = changelog(log_file.read_text(encoding="utf-8")) if log_file.exists() else []
    return info


def short_name(title: str, folder: str) -> str:
    """STATE.md 제목 "ABC — AI 기반 …"의 앞부분(ABC). 구분자가 없으면 폴더 이름."""
    head = re.split(r"\s+[—–-]\s+", title, maxsplit=1)[0].strip()
    return head if head and head != title else folder


def match(projects_root: Path | str, task_rows: list[dict]) -> dict[int, dict]:
    """파일에서 바로 짝짓기(주기 작업·테스트용). 화면은 캐시로 match_projects를 쓴다."""
    base = restore_dir(projects_root)
    if base is None or not base.is_dir():
        return {}
    projects = {}
    for d in sorted(base.iterdir()):
        state, imp = d / "docs" / "restore" / "STATE.md", d / "docs" / "restore" / "improvements.md"
        if not (d.is_dir() and state.exists() and imp.exists()):
            continue
        m = _TITLE.search(state.read_text(encoding="utf-8"))
        projects[d.name] = {"name": d.name, "short": short_name(_clean(m.group(1)) if m else d.name, d.name),
                            "improvements": improvements(imp.read_text(encoding="utf-8"))}
    return match_projects(projects, task_rows)


def match_projects(projects: dict[str, dict], task_rows: list[dict]) -> dict[int, dict]:
    """진행(doing) 중인 [복원·개선] 할 일 id → 짝이 맞는 restore 프로젝트(개선 목록이 있는 것만).

    짝짓기는 할 일 제목에 프로젝트 짧은 이름(또는 폴더 이름)이 들어 있는지로 한다. 할 일 순서대로, 프로젝트당 한 번.
    projects: {폴더: {name, short, improvements}} (jobs.scan_restore 캐시와 같은 모양)
    """
    doing = [t for t in task_rows if t["status"] == "doing" and t["title"].startswith(TASK_PREFIX)]
    projs = []
    for name in sorted(projects):
        p = projects[name]
        imps = p.get("improvements") or []
        if not imps:
            continue
        # 넓은 화면용 '다음': 진행 중 개선 먼저, 없으면 대기 중인 것
        nxt = [i for i in imps if i["kind"] == "active"] or [i for i in imps if i["kind"] == "waiting"]
        projs.append({"name": name, "short": p.get("short") or name, "progress": progress(imps), "improvements": imps,
                      "next": [f"{i['id']} {i['title']}" for i in nxt[:2]]})
    out: dict[int, dict] = {}
    used = set()
    for t in doing:
        title = t["title"].lower()
        for p in projs:
            if p["name"] not in used and (p["short"].lower() in title or p["name"].lower() in title):
                used.add(p["name"])
                out[t["id"]] = p
                break
    return out
