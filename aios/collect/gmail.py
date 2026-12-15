"""F1 메일 수집 (gmail.readonly).

- 처음 실행: 최근 FIRST_RUN_DAYS일 메일을 목록으로 가져오고, 그 시점 historyId를 저장.
- 다음부터: state `gmail_history_id:<role>` 이후의 history(messageAdded)만 가져온다 → 누락 없음.
  history가 너무 오래돼 404가 나면 마지막 실행 이후(`newer_than`)로 다시 목록 수집.
- 같은 메일은 (account, id) 기본키 + INSERT OR IGNORE → 두 번 처리하지 않는다.
- 보낸 메일(SENT)은 저장하지 않고, 같은 스레드에서 그보다 먼저 받은 메일을 replied=1로 표시한다(F6용).
- 임시보관함·스팸·휴지통은 건너뛴다. 목록용 앞부분은 Gmail snippet, 상세 화면용 본문 전체(글자만)는 email_bodies (F39).
  format=full로 읽는다 — Gmail API 읽기는 '읽음' 표시를 바꾸지 않는다.
- 한 계정이 실패해도 나머지 계정은 계속한다(collect_all).
"""
from __future__ import annotations

import datetime as dt
import sqlite3
from email.utils import parsedate_to_datetime

from ..brief.mailtext import from_gmail_payload, save_body
from ..db import get_state, set_state

FIRST_RUN_DAYS = 7
SKIP_LABELS = {"DRAFT", "SPAM", "TRASH"}
SNIPPET_MAX = 300


def _key(role: str) -> str:
    return f"gmail_history_id:{role}"


def _header(msg: dict, name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _received_at(msg: dict) -> str:
    ms = msg.get("internalDate")
    if ms:
        return dt.datetime.fromtimestamp(int(ms) / 1000, dt.timezone.utc).astimezone().isoformat(timespec="seconds")
    try:
        return parsedate_to_datetime(_header(msg, "Date")).astimezone().isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _list_ids(svc, query: str) -> list[str]:
    ids, token = [], None
    while True:
        r = svc.users().messages().list(userId="me", q=query, pageToken=token, maxResults=500).execute()
        ids += [m["id"] for m in r.get("messages", [])]
        token = r.get("nextPageToken")
        if not token:
            return ids


def _history_ids(svc, start: str) -> tuple[list[str], str | None]:
    ids, token, latest = [], None, None
    while True:
        r = svc.users().history().list(userId="me", startHistoryId=start, historyTypes=["messageAdded"],
                                       pageToken=token).execute()
        for h in r.get("history", []):
            ids += [m["message"]["id"] for m in h.get("messagesAdded", [])]
        latest = r.get("historyId", latest)
        token = r.get("nextPageToken")
        if not token:
            return list(dict.fromkeys(ids)), latest


def _is_not_found(e: Exception) -> bool:
    return getattr(getattr(e, "resp", None), "status", None) == 404


def store_message(conn: sqlite3.Connection, role: str, msg: dict) -> str:
    """메시지 하나 저장. 반환: 'new' | 'dup' | 'sent' | 'skip'."""
    labels = set(msg.get("labelIds", []))
    if labels & SKIP_LABELS:
        return "skip"
    received = _received_at(msg)
    if "SENT" in labels:
        with conn:
            conn.execute("UPDATE emails SET replied = 1 WHERE account = ? AND thread_id = ? AND received_at <= ?",
                         (role, msg["threadId"], received))
        return "sent"
    with conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO emails(account, id, thread_id, sender, subject, snippet, received_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (role, msg["id"], msg["threadId"], _header(msg, "From"), _header(msg, "Subject"),
             (msg.get("snippet") or "")[:SNIPPET_MAX], received),
        )
    save_body(conn, role, msg["id"], from_gmail_payload(msg.get("payload") or {}))  # 이미 있던 메일도 빈 본문은 채움
    return "new" if cur.rowcount else "dup"


def collect(conn: sqlite3.Connection, role: str, email: str, svc, now: dt.datetime | None = None) -> dict:
    """계정 하나 수집. 반환: {'new', 'dup', 'sent', 'skip', 'gone'(목록 뒤 지워짐): n, 'mode': ...}."""
    now = now or dt.datetime.now().astimezone()
    with conn:
        conn.execute("INSERT INTO accounts(role, email) VALUES (?, ?) ON CONFLICT(role) DO UPDATE SET email = excluded.email",
                     (role, email))
    start = get_state(conn, _key(role))
    latest = None
    mode = "history"
    if start:
        try:
            ids, latest = _history_ids(svc, start)
        except Exception as e:  # noqa: BLE001 - HttpError 404 판별
            if not _is_not_found(e):
                raise
            mode = "relist"
            last = get_state(conn, f"gmail_last_ok:{role}")
            days = FIRST_RUN_DAYS
            if last:
                days = max(1, (now - dt.datetime.fromisoformat(last)).days + 1)
            ids = _list_ids(svc, f"newer_than:{days}d")
    else:
        mode = "first"
        ids = _list_ids(svc, f"newer_than:{FIRST_RUN_DAYS}d")
    if latest is None:
        latest = svc.users().getProfile(userId="me").execute()["historyId"]
    counts = {"new": 0, "dup": 0, "sent": 0, "skip": 0, "gone": 0}
    msgs = []
    for i in ids:
        try:
            msgs.append(svc.users().messages().get(userId="me", id=i, format="full").execute())
        except Exception as e:  # noqa: BLE001 - HttpError 404 판별
            # 목록에 잡힌 뒤 지워진 메일(404)은 건너뛴다. 막히면 지점이 안 옮겨져 매일 같은 곳에서 실패한다(2026-12-12)
            if not _is_not_found(e):
                raise
            counts["gone"] += 1
    # 오래된 것부터 저장해야 SENT가 앞서 받은 메일을 replied로 표시할 수 있다
    for m in sorted(msgs, key=lambda m: int(m.get("internalDate") or 0)):
        counts[store_message(conn, role, m)] += 1
    # 모두 저장한 뒤에만 지점을 옮긴다 (중간에 실패하면 다음 실행에 다시 가져옴 → 누락 없음)
    set_state(conn, _key(role), str(latest))
    set_state(conn, f"gmail_last_ok:{role}", now.isoformat(timespec="seconds"))
    return {**counts, "mode": mode}


def build_service(role: str):
    from googleapiclient.discovery import build

    from ..google_auth import get_credentials

    return build("gmail", "v1", credentials=get_credentials(role), cache_discovery=False)


def collect_all(conn: sqlite3.Connection, cfg, service_factory=build_service) -> dict:
    """모든 계정 수집. 반환: {role: 결과 dict 또는 {'error': 메시지, 'needs_login': bool}}."""
    from ..google_auth import NeedsLogin

    out = {}
    for acc in cfg.accounts:
        if not getattr(acc, "is_gmail", True):  # imap 계정(네이버 등)은 collect/imap.py가 맡는다
            continue
        try:
            out[acc.role] = collect(conn, acc.role, acc.email or "", service_factory(acc.role))
        except NeedsLogin as e:
            out[acc.role] = {"error": str(e), "needs_login": True}
        except Exception as e:  # noqa: BLE001 - 한 계정 실패가 전체를 멈추지 않게
            out[acc.role] = {"error": f"{type(e).__name__}: {e}", "needs_login": False}
    return out
