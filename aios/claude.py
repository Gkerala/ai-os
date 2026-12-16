"""`claude -p` 호출 (Claude 구독). API 키 경로는 만들지 않는다(design.md 결정).

- 사용량: 호출마다 logs/claude_usage.jsonl 한 줄.
- 한도 도달·실행 실패는 ClaudeUnavailable → 호출한 쪽이 축소 브리핑으로 대체.
- 모델: 환경변수 AIOS_CLAUDE_MODEL (기본 sonnet).
- LEAN_FLAGS: 사용자의 MCP 커넥터·플러그인·설정을 싣지 않는다. 안 붙이면 "1+1" 한 번에도
  도구 정의로 13만 토큰 넘게 들고, 붙이면 3천 토큰대(2026-12-16 측정).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
from pathlib import Path

from . import ROOT
from .proc import NO_WINDOW

USAGE_LOG = ROOT / "logs" / "claude_usage.jsonl"
LEAN_FLAGS = ["--strict-mcp-config", "--setting-sources", "", "--no-session-persistence"]
LIMIT_MARKERS = ("usage limit", "limit reached", "rate limit", "out of extra usage", "credit balance")


class ClaudeUnavailable(RuntimeError):
    def __init__(self, msg: str, limit: bool = False):
        super().__init__(msg)
        self.limit = limit


def claude_bin() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
    return str(fallback) if fallback.exists() else None


def log_usage(purpose: str, data: dict, ok: bool, path: Path = USAGE_LOG) -> None:
    u = data.get("usage") or {}
    rec = {
        "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "purpose": purpose,
        "models": sorted((data.get("modelUsage") or {}).keys()),
        "input": u.get("input_tokens", 0),
        "cache_read": u.get("cache_read_input_tokens", 0),
        "output": u.get("output_tokens", 0),
        "cost_usd_list": round(data.get("total_cost_usd") or 0, 4),
        "duration_s": round((data.get("duration_ms") or 0) / 1000, 1),
        "ok": ok,
    }
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def run(prompt: str, instruction: str, purpose: str, timeout: int = 900) -> str:
    """프롬프트(stdin) + 지시문으로 claude -p 실행, 결과 텍스트 반환."""
    exe = claude_bin()
    if not exe:
        raise ClaudeUnavailable("claude 실행 파일을 찾지 못했어요")
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)  # 구독 로그인만 쓴다
    try:
        r = subprocess.run(
            [exe, "-p", instruction, "--output-format", "json", "--model", os.environ.get("AIOS_CLAUDE_MODEL", "sonnet"),
             "--tools", "", *LEAN_FLAGS],
            input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=timeout, env=env, cwd=str(ROOT),
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ClaudeUnavailable(f"claude 실행 실패: {e}") from e
    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError:
        data = {}
    out = str(data.get("result") or r.stdout).strip()
    head = (out[:300] + r.stderr[:300]).lower()
    limit = any(m in head for m in LIMIT_MARKERS)
    ok = r.returncode == 0 and not data.get("is_error") and not limit
    if data:
        log_usage(purpose, data, ok)
    if not ok:
        raise ClaudeUnavailable(f"claude 응답 실패 (exit {r.returncode}): {(r.stderr or out)[:200]}", limit=limit)
    return out
