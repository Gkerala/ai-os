"""Stop 훅: 파이썬 코드가 바뀐 채로 턴을 끝내려 하면 pytest를 돌려, 실패하면 끝내지 못하게 한다.

Claude Code 공식 best practices의 "스스로 검증하는 고리"를 ai-os에 적용한 것(2026-12-10).
- 작업 트리에 바뀐 .py 파일(aios/, tests/, scripts/)이 없으면 아무것도 하지 않는다.
- 실패하면 {"decision": "block", "reason": ...}을 내서 Claude가 실패 내용을 보고 고치게 한다.
- 같은 세션에서 연달아 3번 막았는데도 실패하면 더는 막지 않고 경고만 남긴다
  (다른 세션이 고치는 중인 파일 때문에 끝없이 막히는 것을 피한다).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

MAX_BLOCKS = 3
WATCHED = ("aios/", "tests/", "scripts/")


def _changed_py(root: Path) -> list[str]:
    out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=root,
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    files = []
    for line in out.stdout.splitlines():
        path = line[3:].strip().strip('"').split(" -> ")[-1]
        if path.endswith(".py") and path.startswith(WATCHED):
            files.append(path)
    return files


def main() -> int:
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
    if not _changed_py(root):
        return 0

    py = root / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        return 0
    state = Path(tempfile.gettempdir()) / f"aios_stop_{data.get('session_id', 'x')}.txt"
    try:
        res = subprocess.run([str(py), "-m", "pytest", "-q", "-x", "-p", "no:warnings",
                              "-p", "no:cacheprovider"], cwd=root, capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=240)
    except subprocess.TimeoutExpired:
        print("verify_tests: pytest가 240초 안에 끝나지 않아 검사를 건너뜀", file=sys.stderr)
        return 0

    if res.returncode == 0:
        state.unlink(missing_ok=True)
        return 0

    blocks = int(state.read_text()) if state.exists() else 0
    tail = "\n".join((res.stdout + res.stderr).strip().splitlines()[-25:])
    if blocks >= MAX_BLOCKS:
        state.unlink(missing_ok=True)
        print(f"verify_tests: 테스트가 아직 실패하지만 {MAX_BLOCKS}번 막아서 더는 막지 않음.\n{tail}",
              file=sys.stderr)
        return 0
    state.write_text(str(blocks + 1))
    print(json.dumps({
        "decision": "block",
        "reason": ("바뀐 파이썬 코드가 있어 pytest를 돌렸더니 실패했습니다. 고치고 다시 확인한 뒤 끝내세요. "
                   "다른 세션이 고치는 중인 파일 때문이라면 그렇다고 보고하고 끝내도 됩니다.\n" + tail),
    }))  # ASCII 이스케이프: 콘솔 인코딩(cp949)과 무관하게 깨지지 않는다
    return 0


if __name__ == "__main__":
    sys.exit(main())
