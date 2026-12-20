"""매일 실행 흐름: 수집(메일·일정·플러그인 collect 훅) → 분류 → 브리핑 생성·저장 → logs/runs.jsonl.

Claude 한도·실행 실패면 분류 없이 축소 브리핑(미분류 메일 목록)을 저장하고, 다음 실행 때 미분류 메일을 다시 분류한다.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

from . import ROOT, claude, modules
from .brief import build, classify
from .collect import calendar, gmail, imap

RUN_LOG = ROOT / "logs" / "runs.jsonl"


def collect_mail(conn: sqlite3.Connection, cfg, gmail_factory=gmail.build_service,
                 imap_opener=imap.open_mailbox) -> dict:
    """메일만 수집(읽기 전용, 분류는 따로). 반환 {role: 결과 또는 {'error', 'needs_login'}}.
    매일 브리핑과 메일 화면의 '새 메일 받기' 버튼이 함께 쓴다."""
    mail = gmail.collect_all(conn, cfg, gmail_factory)
    mail.update(imap.collect_all(conn, cfg, imap_opener))  # 네이버 등 imap 계정 (F38)
    return mail


def run(conn: sqlite3.Connection, cfg, settings: dict, gmail_factory=gmail.build_service,
        calendar_factory=calendar.build_service, runner=claude.run, now: dt.datetime | None = None,
        log_path: Path = RUN_LOG, imap_opener=imap.open_mailbox) -> dict:
    now = now or dt.datetime.now().astimezone()
    mail = collect_mail(conn, cfg, gmail_factory, imap_opener)
    cal = calendar.collect_all(conn, cfg, calendar_factory, now.date())
    modules.setup(settings)
    list(modules._collect("collect", conn, settings))  # 플러그인 수집(프로젝트 현황 등). 실패해도 브리핑은 만든다
    accounts, errors = {}, {}
    for role in [a.role for a in cfg.accounts]:
        bad = [r for r in (mail.get(role, {}), cal.get(role, {})) if "error" in r]
        if any(r.get("needs_login") for r in bad):
            accounts[role] = "needs_login"
        elif bad:
            accounts[role] = "error"
        else:
            accounts[role] = "ok"
        if bad:
            errors[role] = "; ".join(r["error"] for r in bad)[:300]
    try:
        cls = classify.classify_pending(conn, runner)
        cls_status = "failed" if cls["failed"] else "ok"
    except claude.ClaudeUnavailable as e:
        cls = {"classified": 0, "failed": 0, "error": str(e)[:200]}
        cls_status = "limited" if e.limit else "failed"
    try:  # 예전 외국어 메일의 한국어 제목 (F39) — 실패해도 분류 결과·상태는 그대로
        cls.update(classify.translate_subjects(conn, runner))
    except Exception as e:  # noqa: BLE001
        cls["subject_ko_error"] = type(e).__name__  # 번역된 글자가 섞일 수 있어 메시지는 남기지 않는다
    status = {"accounts": accounts, "account_errors": errors, "classify": cls_status}
    b = build.build(conn, now, status)
    build.save(conn, b)
    from .db import set_state
    set_state(conn, "last_run_at", now.isoformat(timespec="seconds"))
    rec = {"at": now.isoformat(timespec="seconds"), "mail": mail, "calendar": cal, "projects": conn.execute("SELECT count(*) FROM projects").fetchone()[0],
           "classify": cls, "status": status, "top3": len(b["top3"]), "reply_needed": len(b["reply_needed"])}
    log_path.parent.mkdir(exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return b
