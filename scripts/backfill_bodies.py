"""예전 메일의 본문(F39)과 외국어 메일의 한국어 제목을 채운다. 한 번 직접 실행 (읽기 전용):

    .venv\\Scripts\\python scripts/backfill_bodies.py              # 최근 30일
    .venv\\Scripts\\python scripts/backfill_bodies.py --days 90
    .venv\\Scripts\\python scripts/backfill_bodies.py --no-subjects  # 한국어 제목은 건너뜀(claude -p 안 부름)

- Gmail: 본문이 없는 메일을 id로 다시 읽는다(format=full, 읽음 표시 안 바뀜). 지워진 메일(404)은 건너뜀.
- IMAP(네이버 등): 받은편지함을 그 날짜부터 EXAMINE으로 다시 훑어 같은 메일(Message-ID)의 본문만 채운다. 지점(state)은 안 건드린다.
- 이미 본문이 있는 메일은 그대로. 몇 번 실행해도 안전하다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aios import db  # noqa: E402
from aios.brief.mailtext import from_gmail_payload, save_body  # noqa: E402
from aios.collect import gmail, imap  # noqa: E402
from aios.google_auth import load_accounts  # noqa: E402


def missing(conn, role: str, since: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT e.id FROM emails e LEFT JOIN email_bodies b ON b.account = e.account AND b.id = e.id "
        "WHERE e.account = ? AND e.received_at >= ? AND b.id IS NULL ORDER BY e.received_at", (role, since))]


def fill_gmail(conn, role: str, since: str, svc) -> dict:
    out = {"filled": 0, "gone": 0}
    for mid in missing(conn, role, since):
        try:
            m = svc.users().messages().get(userId="me", id=mid, format="full").execute()
        except Exception as e:  # noqa: BLE001
            if gmail._is_not_found(e):
                out["gone"] += 1
                continue
            raise
        text = from_gmail_payload(m.get("payload") or {})
        if text:
            save_body(conn, role, mid, text)
            out["filled"] += 1
    return out


def fill_imap(conn, acc, since: dt.datetime, box) -> dict:
    need = set(missing(conn, acc.role, since.isoformat()))
    if not need:
        return {"filled": 0}
    validity, _ = box.examine(imap.INBOX)
    uids = box.search(f"SINCE {imap.imap_date(since)}")
    n = 0
    for r in imap._fetch_records(box, imap.INBOX, validity, uids):
        if r["id"] in need and r["body"]:
            save_body(conn, acc.role, r["id"], r["body"])
            n += 1
    return {"filled": n}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser()
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--no-subjects", action="store_true")
    a = p.parse_args()
    since = dt.datetime.now().astimezone() - dt.timedelta(days=a.days)
    conn = db.connect()
    try:
        for acc in load_accounts().accounts:
            try:
                if acc.is_gmail:
                    res = fill_gmail(conn, acc.role, since.isoformat(), gmail.build_service(acc.role))
                else:
                    box = imap.open_mailbox(acc)
                    try:
                        res = fill_imap(conn, acc, since, box)
                    finally:
                        box.logout()
                print(f"[{acc.role}] 본문 채움 {res}")
            except Exception as e:  # noqa: BLE001 - 한 계정 실패가 나머지를 멈추지 않게
                print(f"[{acc.role}] 실패: {type(e).__name__}: {str(e)[:200]}")
        if not a.no_subjects:
            from aios.brief import classify
            total = 0
            while True:  # 한 번에 60건씩, 더 없을 때까지
                n = classify.translate_subjects(conn)["translated"]
                total += n
                if not n:
                    break
            print(f"한국어 제목 {total}건")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
