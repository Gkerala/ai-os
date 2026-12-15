"""F6 놓친 일 (규칙 기반, AI 안 씀).

- unanswered: `reply_needed`·`action_needed`인데 처리하지 않았고(replied=0) 받은 지 UNANSWERED_DAYS일이 넘은 메일
  (확인 필요 — 결제 실패·보안 경고 — 도 빠지지 않게. PRD F35)
- overdue:    마감(due)이 오늘보다 앞이고 답장하지 않은 메일 (라벨 무관, 단 `spam_suspect`는 제외 — 피싱의 가짜 기한)
같은 메일이 둘 다에 해당하면 overdue에만 넣는다(한 번만 보이게).
사용자가 할 일 화면에서 '완료'로 옮긴 메일은 답장하지 않았어도 빼낸다.
"""
from __future__ import annotations

import datetime as dt
import sqlite3

UNANSWERED_DAYS = 3
PENDING_LABELS = ("reply_needed", "action_needed")


def find(conn: sqlite3.Connection, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now().astimezone()
    today = now.date().isoformat()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM emails e WHERE replied = 0 AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.account = e.account "
        "AND t.email_id = e.id AND t.status = 'done') ORDER BY received_at")]
    overdue = [r for r in rows if r["due"] and r["due"] < today and r["label"] != "spam_suspect"]
    od_keys = {(r["account"], r["id"]) for r in overdue}
    cutoff = now - dt.timedelta(days=UNANSWERED_DAYS)
    unanswered = [r for r in rows if r["label"] in PENDING_LABELS and (r["account"], r["id"]) not in od_keys
                  and dt.datetime.fromisoformat(r["received_at"]) < cutoff]
    for r in unanswered:
        r["days"] = (now - dt.datetime.fromisoformat(r["received_at"])).days
    for r in overdue:
        r["days_over"] = (now.date() - dt.date.fromisoformat(r["due"])).days
    return {"unanswered": unanswered, "overdue": overdue}
