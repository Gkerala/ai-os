"""F7 브리핑 생성 + 기록 저장.

브리핑 JSON (briefs.json, 화면이 그대로 그린다):
  date, generated_at,
  top3      — 오늘 할 일 3개 (규칙: 지난 마감 → 마감 임박 답장 → 3일 넘은 답장 → 다른 답장 → 오늘 일정 → 프로젝트 다음 할 일)
  reply_needed — 답장 안 한 '답장 필요' 메일 전부 (계정 표시)
  action_needed — 처리 안 한 '확인 필요' 메일 전부 (결제 실패·보안 경고 등, PRD F35)
  events    — {'today': [...], 'tomorrow': [...]}
  missed    — {'unanswered': [...], 'overdue': [...]}
  projects  — [{name, path, stage, next_step}]
  others    — 최근 메일 중 읽기만·광고·자동 알림·스팸 의심 (화면에서 접어서 전부 표시 — 분류가 틀려도 놓치지 않게)
  unclassified — 분류 못 한 메일 (축소 브리핑: Claude 한도·분류 실패 때 목록만)
  status    — {'accounts': {role: 'ok'|'needs_login'|'error'}, 'account_errors': {...}, 'classify': 'ok'|'failed'|'limited'|'skipped'}
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

from ..collect import calendar
from . import missed

RECENT_DAYS = 2
OTHER_LABELS = ("read_only", "newsletter", "notification", "spam_suspect")
EMAIL_FIELDS = ("account", "id", "sender", "subject", "snippet", "received_at", "label", "reason", "due")


def _mail(r: dict) -> dict:
    out = {k: r.get(k) for k in EMAIL_FIELDS}
    if r.get("subject_ko"):  # 외국어 메일은 한국어 제목으로, 원래 제목은 subject_orig (F39)
        out["subject"], out["subject_orig"] = r["subject_ko"], r.get("subject")
    for k in ("days", "days_over"):
        if k in r:
            out[k] = r[k]
    return out


def _sender_name(s: str) -> str:
    s = (s or "").strip()
    if "<" in s:
        s = s.split("<", 1)[0].strip().strip('"') or s
    return s


def pick_top3(reply: list[dict], miss: dict, events: dict, projects: list[dict], action: list[dict] | None = None) -> list[dict]:
    cands = []
    for r in miss["overdue"]:
        cands.append({"title": f"마감 지남: {r['subject']}", "why": f"{r['due']} 마감, {r['days_over']}일 지남", "ref": f"mail:{r['account']}:{r['id']}"})
    for r in sorted((r for r in reply if r.get("due")), key=lambda r: r["due"]):
        cands.append({"title": f"답장: {r['subject']}", "why": f"{r['due']}까지 · {_sender_name(r['sender'])}", "ref": f"mail:{r['account']}:{r['id']}"})
    for r in sorted((r for r in action or [] if r.get("due")), key=lambda r: r["due"]):
        cands.append({"title": f"확인: {r['subject']}", "why": f"{r['due']}까지 · {_sender_name(r['sender'])}", "ref": f"mail:{r['account']}:{r['id']}"})
    for r in miss["unanswered"]:
        verb = "확인" if r.get("label") == "action_needed" else "답장"
        cands.append({"title": f"{verb}: {r['subject']}", "why": f"{r['days']}일째 {verb} 안 함", "ref": f"mail:{r['account']}:{r['id']}"})
    for r in sorted(reply, key=lambda r: r["received_at"]):
        cands.append({"title": f"답장: {r['subject']}", "why": r.get("reason") or _sender_name(r["sender"]), "ref": f"mail:{r['account']}:{r['id']}"})
    for e in events["today"]:
        when = "종일" if e.get("all_day") else e["start_at"][11:16]
        cands.append({"title": f"일정: {e['title']}", "why": f"오늘 {when}", "ref": f"event:{e['account']}:{e['id']}"})
    for p in projects:
        if p.get("next_step"):
            cands.append({"title": f"{p['name']}: {p['next_step']}", "why": p.get("stage") or "", "ref": f"project:{p['path']}"})
    out, seen = [], set()
    for c in cands:
        if c["ref"] not in seen:
            seen.add(c["ref"])
            out.append(c)
        if len(out) == 3:
            break
    return out


def build(conn: sqlite3.Connection, now: dt.datetime | None = None, status: dict | None = None) -> dict:
    now = now or dt.datetime.now().astimezone()
    miss = missed.find(conn, now)
    in_missed = {(r["account"], r["id"]) for k in miss for r in miss[k]}
    rows = [dict(r) for r in conn.execute("SELECT * FROM emails ORDER BY received_at DESC")]
    done = {(r["account"], r["email_id"]) for r in conn.execute("SELECT account, email_id FROM tasks WHERE status = 'done' AND source = 'mail'")}
    reply = [r for r in rows if r["label"] == "reply_needed" and not r["replied"] and (r["account"], r["id"]) not in done]
    action = [r for r in rows if r["label"] == "action_needed" and not r["replied"] and (r["account"], r["id"]) not in done]
    since = (now - dt.timedelta(days=RECENT_DAYS)).isoformat()
    others = [r for r in rows if r["label"] in OTHER_LABELS and r["received_at"] >= since]
    unclassified = [r for r in rows if r["label"] is None]
    events = calendar.merged(conn, now.date())
    projects = [{"name": Path(r["path"]).name, **dict(r)} for r in conn.execute("SELECT * FROM projects ORDER BY path")]
    return {
        "date": now.date().isoformat(),
        "generated_at": now.isoformat(timespec="seconds"),
        "top3": pick_top3(reply, miss, events, projects, action),
        "reply_needed": [_mail(r) | {"missed": (r["account"], r["id"]) in in_missed} for r in reply],
        "action_needed": [_mail(r) | {"missed": (r["account"], r["id"]) in in_missed} for r in action],
        "events": events,
        "missed": {k: [_mail(r) for r in v] for k, v in miss.items()},
        "projects": projects,
        "others": [_mail(r) for r in others],
        "unclassified": [_mail(r) for r in unclassified],
        "status": status or {},
    }


def summary_text(b: dict) -> str:
    lines = [f"오늘 할 일: " + " / ".join(t["title"] for t in b["top3"]) if b["top3"] else "오늘 할 일: 없음"]
    lines += [f"답장 필요 {len(b['reply_needed'])}건: " + "; ".join(f"{m['subject']} ({_sender_name(m['sender'])})" for m in b["reply_needed"])]
    if b.get("action_needed"):
        lines += [f"확인 필요 {len(b['action_needed'])}건: " + "; ".join(m["subject"] for m in b["action_needed"])]
    lines += [f"놓친 일: 답장·확인 3일 넘음 {len(b['missed']['unanswered'])}건, 마감 지남 {len(b['missed']['overdue'])}건"]
    ev = b["events"]["today"]
    lines += ["오늘 일정: " + ("; ".join(e["title"] for e in ev) if ev else "없음")]
    lines += ["프로젝트: " + "; ".join(f"{p['name']} — {p.get('stage') or '?'} / 다음: {p.get('next_step') or '?'}" for p in b["projects"])]
    return "\n".join(lines)


def save(conn: sqlite3.Connection, b: dict) -> None:
    """briefs(날짜별 최신 1개) + records(kind=brief, 날짜별 1개 — 같은 날 다시 만들면 교체)."""
    ref = f"brief:{b['date']}"
    with conn:
        conn.execute("INSERT INTO briefs(date, json, created_at) VALUES (?, ?, ?) "
                     "ON CONFLICT(date) DO UPDATE SET json = excluded.json, created_at = excluded.created_at",
                     (b["date"], json.dumps(b, ensure_ascii=False), b["generated_at"]))
        conn.execute("DELETE FROM records WHERE kind = 'brief' AND source_ref = ?", (ref,))
        conn.execute("INSERT INTO records(kind, date, title, body, source_ref) VALUES ('brief', ?, ?, ?, ?)",
                     (b["date"], f"{b['date']} 브리핑", summary_text(b), ref))


def latest(conn: sqlite3.Connection) -> dict | None:
    """저장된 브리핑 스냅샷(아침에 만든 그대로). 화면에는 live()를 쓴다."""
    r = conn.execute("SELECT json FROM briefs ORDER BY date DESC LIMIT 1").fetchone()
    return json.loads(r["json"]) if r else None


def live(conn: sqlite3.Connection, now: dt.datetime | None = None) -> dict | None:
    """화면용 브리핑: 메일 칸·건수·놓친 일·오늘 할 일 3개를 지금 DB 기준으로 다시 계산한다(0.11.2).
    스냅샷을 그대로 보이면 '칸 바꾸기'·'답장함'이 다음 브리핑까지 반영되지 않았다.
    밖으로 나가는 호출은 없다(DB 읽기만). 수집 상태·브리핑 날짜·생성 시각은 스냅샷 것을 쓴다. 스냅샷이 없으면 None."""
    snap = latest(conn)
    if not snap:
        return None
    b = build(conn, now, status=snap.get("status"))
    b["date"], b["generated_at"], b["live"] = snap["date"], snap["generated_at"], True
    return b
