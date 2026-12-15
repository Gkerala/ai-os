"""주간 점검 — 사용 지표(브리핑·할 일·습관 등)를 숫자로 모은다.

숫자만 모은다(메일 제목·주소 같은 내용은 넣지 않음). 결과는 logs/weekly.md(git 제외)에 쌓을 수 있다.

    .venv\\Scripts\\python scripts/weekly_check.py          # 지난 7일 보기
    .venv\\Scripts\\python scripts/weekly_check.py --save   # logs/weekly.md에 덧붙이기
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path


def _jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _day(iso: str) -> dt.date:
    return dt.datetime.fromisoformat(iso).date()


def report(conn: sqlite3.Connection, logs: Path, end: dt.date) -> dict:
    """end를 포함한 지난 7일."""
    start = end - dt.timedelta(days=6)
    days = [start + dt.timedelta(days=i) for i in range(7)]
    weekdays = [d for d in days if d.weekday() < 5]
    inside = lambda d: start <= d <= end  # noqa: E731

    opens = [o for o in _jsonl(logs / "opens.jsonl") if inside(_day(o["at"]))]
    open_days = sorted({_day(o["at"]) for o in opens})
    runs = [r for r in _jsonl(logs / "runs.jsonl") if inside(_day(r["at"]))]
    failed = [r for r in runs if (r.get("status") or {}).get("classify") != "ok"
              or any(v != "ok" for v in ((r.get("status") or {}).get("accounts") or {}).values())
              or r.get("error")]
    usage = [u for u in _jsonl(logs / "claude_usage.jsonl") if inside(_day(u["at"]))]
    brief_days = {r[0] for r in conn.execute("SELECT date FROM briefs WHERE date BETWEEN ? AND ?",
                                             (start.isoformat(), end.isoformat()))}
    unanswered = conn.execute("SELECT count(*) FROM emails WHERE label IN ('reply_needed', 'action_needed') AND replied = 0").fetchone()[0]
    stale = conn.execute(
        "SELECT count(*) FROM emails e WHERE label IN ('reply_needed', 'action_needed') AND replied = 0 AND received_at < ? "
        "AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.account = e.account AND t.email_id = e.id AND t.status = 'done')",
        ((dt.datetime.combine(end, dt.time()) - dt.timedelta(days=3)).isoformat(),)).fetchone()[0]
    try:  # 습관(PRD v2): 기록을 남긴 날 수. 습관 테이블이 없거나 습관이 없으면 None
        has_habits = conn.execute("SELECT count(*) FROM habits").fetchone()[0] > 0
        habit_days = conn.execute(
            "SELECT count(DISTINCT date) FROM habit_logs WHERE date BETWEEN ? AND ? AND (done = 1 OR value > 0)",
            (start.isoformat(), end.isoformat())).fetchone()[0] if has_habits else None
    except sqlite3.OperationalError:
        habit_days = None
    try:  # 사람이 고친 메일 칸(정확도 기록). 컬럼이 없는 옛 DB면 빈 목록
        from .brief import mailview
        fixes = mailview.user_fixes(conn, start.isoformat())
    except sqlite3.OperationalError:
        fixes = []
    records = conn.execute("SELECT count(*) FROM records WHERE kind IN ('memo','decision') AND date BETWEEN ? AND ?",
                           (start.isoformat(), end.isoformat())).fetchone()[0]
    return {
        "start": start.isoformat(), "end": end.isoformat(),
        "open_weekdays": sum(d in open_days for d in weekdays), "weekdays": len(weekdays),
        "open_days": len(open_days), "opens": len(opens),
        "phone_opens": sum(o.get("via") == "phone" for o in opens),
        "brief_days": len(brief_days), "runs": len(runs), "failed_runs": len(failed),
        "claude_calls": len(usage), "claude_failed": sum(not u.get("ok", True) for u in usage),
        "claude_list_usd": round(sum(u.get("cost_usd_list") or 0 for u in usage), 2),
        "unanswered": unanswered, "stale_3d": stale, "new_records": records, "habit_days": habit_days,
        "label_fixes": fixes,
    }


def to_markdown(r: dict) -> str:
    ok = lambda b: "✅" if b else "⚠️"  # noqa: E731
    return "\n".join([
        f"## {r['start']} ~ {r['end']}",
        "",
        "| 지표 | 목표 | 실제 | |",
        "|---|---|---|---|",
        f"| 평일에 개요를 연 날 | 주 5일 이상 | {r['open_weekdays']}/{r['weekdays']}일 (전체 {r['open_days']}일, {r['opens']}회, 폰 {r['phone_opens']}회) "
        f"| {ok(r['open_weekdays'] >= min(5, r['weekdays']))} |",
        f"| 3일 넘게 답 안 한 '답장 필요' | 0 | {r['stale_3d']}건 (전체 미답 {r['unanswered']}건) | {ok(r['stale_3d'] == 0)} |",
        f"| 브리핑 생성 | 매일 (PC 켜진 날) | {r['brief_days']}/7일, 실행 {r['runs']}회, 실패 {r['failed_runs']}회 | {ok(r['failed_runs'] == 0)} |",
        f"| Claude 호출 | 구독 안 (추가 0원) | {r['claude_calls']}회, 실패 {r['claude_failed']}회 (정가 환산 ${r['claude_list_usd']}) | {ok(r['claude_failed'] == 0)} |",
        f"| 새 메모·결정 | (참고) | {r['new_records']}건 | |",
        f"| 사람이 고친 메일 칸 | 0에 가깝게 | {sum(x['n'] for x in r.get('label_fixes') or [])}건"
        + ("".join(f", {x['model'] or '미분류'}→{x['user']} {x['n']}" for x in r.get('label_fixes') or []))
        + f" | {ok(not r.get('label_fixes'))} |",
        *([f"| 습관 기록을 남긴 날 | 주 5일 이상 | {r['habit_days']}/7일 | {ok(r['habit_days'] >= 5)} |"]
          if r.get("habit_days") is not None else []),
        "",
        "- 금요일 수동 대조: 받은편지함과 '답장 필요' 목록 비교 → 놓친 메일 __건",
        "- 불편했던 점·메모: ",
        "",
    ])
