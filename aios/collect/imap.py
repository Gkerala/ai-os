"""F38 메일 수집 — IMAP(네이버 등), 읽기 전용.

- 메일함은 EXAMINE(읽기 전용 선택)으로만 연다. 본문·헤더는 BODY.PEEK로 읽어 '읽음' 표시도 바뀌지 않는다.
  `ReadOnlyMailbox`가 허용한 명령(LOGIN·LIST·EXAMINE·UID SEARCH·UID FETCH·LOGOUT)만 서버로 나가고,
  그 밖(STORE·COPY·MOVE·EXPUNGE·APPEND·DELETE·CREATE·RENAME·SELECT 쓰기 모드…)은 예외로 막는다.
- 처음: 최근 FIRST_RUN_DAYS일. 다음부터: 폴더별 마지막 UID 이후만. UIDVALIDITY가 바뀌면 마지막 성공 이후 날짜로 다시 찾는다.
- 같은 메일은 Message-ID(해시)를 id로 써서 (account, id) 기본키 + INSERT OR IGNORE로 한 번만 저장.
- 받은편지함만 저장한다(스팸·임시·휴지통은 열지 않음). 보낸메일함은 저장하지 않고,
  같은 대화(References·In-Reply-To)에서 먼저 받은 메일을 replied=1로 표시한다(Gmail 수집과 같은 규칙).
- 목록용 앞부분(SNIPPET_MAX자)과 상세 화면용 본문 전체(글자만, email_bodies — F39). 큰 메일(SIZE_MAX 넘음)은 헤더만 읽고 본문은 비운다.
- 비밀번호(네이버 앱 비밀번호)는 secrets/imap_password_<role>.txt (git 제외)에만.
"""
from __future__ import annotations

import base64
import datetime as dt
import email
import hashlib
import imaplib
import re
import sqlite3
from email import policy
from email.utils import parsedate_to_datetime

from ..brief.mailtext import from_email_message, save_body
from ..db import get_state, set_state
from .gmail import FIRST_RUN_DAYS, SNIPPET_MAX

SIZE_MAX = 1_500_000  # 이보다 큰 메일은 본문을 내려받지 않는다
CHUNK = 100
INBOX = "INBOX"
SENT_NAMES = {"sent messages", "sent", "sent items", "보낸메일함", "보낸편지함"}


class ReadOnlyViolation(RuntimeError):
    """읽기 전용 래퍼가 허용하지 않은 IMAP 명령."""


class ImapSetupNeeded(RuntimeError):
    def __init__(self, role: str, why: str):
        super().__init__(f"[{role}] IMAP 설정이 필요해요 ({why})")
        self.role = role


# FETCH 항목에서 '읽음'을 바꾸는 것: PEEK 없는 BODY[...]·BINARY[...], RFC822, RFC822.TEXT
_SETS_SEEN = re.compile(r"(?<!\.PEEK)(?:BODY|BINARY)\[|RFC822(?!\.SIZE|\.HEADER)", re.I)


class ReadOnlyMailbox:
    """imaplib 연결을 감싸 읽기 명령만 내보낸다. 정의되지 않은 메서드는 모두 거부."""

    def __init__(self, conn):
        object.__setattr__(self, "_c", conn)

    def __getattr__(self, name):
        raise ReadOnlyViolation(f"IMAP '{name}' 은(는) 읽기 전용 수집에서 쓰지 않아요")

    def __setattr__(self, name, value):
        raise ReadOnlyViolation("읽기 전용 래퍼는 바꿀 수 없어요")

    def login(self, user: str, password: str):
        typ, _ = self._c.login(user, password)
        if typ != "OK":
            raise imaplib.IMAP4.error("로그인 거부")

    def folders(self) -> list[tuple[set[str], str]]:
        """[(플래그, 서버 이름)]"""
        typ, data = self._c.list()
        if typ != "OK":
            return []
        out = []
        for line in data or []:
            if isinstance(line, tuple):  # 이름이 literal로 온 경우
                head = re.sub(rb"\{\d+\}\s*$", b"", line[0]).rstrip()
                line = head + b' "' + line[1].replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
            parsed = parse_list_line(line)
            if parsed:
                out.append(parsed)
        return out

    def examine(self, folder: str) -> tuple[str, int]:
        """읽기 전용으로 연다(EXAMINE). 반환: (UIDVALIDITY, UIDNEXT 또는 0)."""
        typ, data = self._c.select(_quote(folder), readonly=True)
        if typ != "OK":
            raise RuntimeError(f"메일함을 열 수 없어요: {data}")
        validity = _first(self._c.response("UIDVALIDITY"))
        uidnext = _first(self._c.response("UIDNEXT"))
        return (validity or "0"), int(uidnext or 0)

    def search(self, criteria: str) -> list[int]:
        typ, data = self._c.uid("SEARCH", None, criteria)
        if typ != "OK":
            raise RuntimeError(f"검색 실패: {data}")
        return sorted({int(x) for x in b" ".join(d for d in data if d).split()})

    def fetch(self, uids: list[int], items: str):
        if _SETS_SEEN.search(items):
            raise ReadOnlyViolation(f"읽음 표시를 바꾸는 FETCH 항목이에요: {items}")
        if not uids:
            return []
        typ, data = self._c.uid("FETCH", ",".join(map(str, uids)), items)
        if typ != "OK":
            raise RuntimeError(f"가져오기 실패: {data}")
        return data

    def logout(self):
        try:
            self._c.logout()
        except Exception:  # noqa: BLE001 - 끝내기 실패는 무시
            pass


def _first(resp) -> str | None:
    _, vals = resp
    for v in vals or []:
        if v:
            return (v.decode() if isinstance(v, bytes) else str(v)).strip()
    return None


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


_LIST = re.compile(rb'^\((?P<flags>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>"(?:[^"\\]|\\.)*"|\S+)\s*$')


def parse_list_line(line: bytes) -> tuple[set[str], str] | None:
    m = _LIST.match(line.strip())
    if not m:
        return None
    flags = {f.lower() for f in m.group("flags").decode("ascii", "replace").split()}
    name = m.group("name").decode("ascii", "replace")
    if name.startswith('"'):
        name = re.sub(r"\\(.)", r"\1", name[1:-1])
    return flags, name


def decode_folder(name: str) -> str:
    """IMAP 수정 UTF-7 폴더 이름 → 사람이 읽는 이름 (예: '&vPSwuA-' 꼴의 한글)."""
    def dec(m):
        s = m.group(1)
        if not s:
            return "&"
        b = s.replace(",", "/")
        b += "=" * (-len(b) % 4)
        return base64.b64decode(b).decode("utf-16-be")
    try:
        return re.sub(r"&([^-]*)-", dec, name)
    except (ValueError, UnicodeDecodeError):
        return name


def sent_folder(folders: list[tuple[set[str], str]]) -> str | None:
    for flags, name in folders:
        if "\\sent" in flags:
            return name
    for flags, name in folders:
        if decode_folder(name).strip().lower() in SENT_NAMES:
            return name
    return None


# ---- 메시지 해석 ----

_MSGID = re.compile(r"<[^<>\s]+>")


def _hid(message_id: str) -> str:
    """Message-ID를 그대로 저장하지 않고 해시로 (주소가 들어 있을 수 있어서)."""
    return "m:" + hashlib.sha256(message_id.strip().lower().encode("utf-8", "replace")).hexdigest()[:24]


def _ids(value) -> list[str]:
    return _MSGID.findall(str(value or ""))


def _snippet(body: str) -> str:
    return re.sub(r"\s+", " ", body).strip()[:SNIPPET_MAX]


def parse_fetch(data) -> list[dict]:
    """UID FETCH 응답 → [{'uid', 'size', 'flags', 'internal', 'raw'}]."""
    out, cur = [], None
    for part in data or []:
        if isinstance(part, tuple):
            cur = {"meta": part[0], "raw": part[1]}
            out.append(cur)
        elif isinstance(part, bytes) and part.strip() not in (b"", b")"):
            if cur is not None and not part.lstrip().startswith(b"*") and not re.match(rb"^\d+ \(", part):
                cur["meta"] += part
            else:
                cur = {"meta": part, "raw": b""}
                out.append(cur)
    recs = []
    for c in out:
        meta = c["meta"]
        uid = re.search(rb"UID (\d+)", meta)
        if not uid:
            continue
        size = re.search(rb"RFC822\.SIZE (\d+)", meta)
        flags = re.search(rb"FLAGS \(([^)]*)\)", meta)
        internal = imaplib.Internaldate2tuple(meta) if b"INTERNALDATE" in meta else None
        recs.append({"uid": int(uid.group(1)), "meta": meta, "size": int(size.group(1)) if size else 0,
                     "flags": {f.lower() for f in flags.group(1).decode().split()} if flags else set(),
                     "internal": internal, "raw": c["raw"] or b""})
    return recs


def to_record(folder: str, validity: str, rec: dict) -> dict:
    msg = email.message_from_bytes(rec["raw"], policy=policy.default)
    body = from_email_message(msg) if rec["size"] <= SIZE_MAX else ""
    mid = (_ids(msg.get("Message-ID")) or [None])[0]
    if mid:
        key = _hid(mid)
    else:  # Message-ID 없음: 날짜·보낸이·제목·크기로 — UIDVALIDITY가 바뀌어도 같은 값
        basis = "\n".join(str(msg.get(h) or "") for h in ("Date", "From", "Subject")) + f"\n{rec['size']}"
        key = "h:" + hashlib.sha256(basis.encode("utf-8", "replace")).hexdigest()[:24]
    refs = _ids(msg.get("References"))
    reply_to = (_ids(msg.get("In-Reply-To")) or [None])[0]
    root = refs[0] if refs else reply_to
    when = None
    if rec.get("internal"):
        import time
        when = dt.datetime.fromtimestamp(time.mktime(rec["internal"])).astimezone()
    if when is None:
        try:
            when = parsedate_to_datetime(str(msg.get("Date"))).astimezone()
        except (TypeError, ValueError):
            when = dt.datetime.now().astimezone()

    def text(h):
        try:
            return str(msg.get(h) or "")
        except Exception:  # noqa: BLE001 - 깨진 헤더
            return ""

    return {
        "id": key,
        "thread_id": _hid(root) if root else key,
        "reply_to": _hid(reply_to) if reply_to else None,
        "sender": text("From"),
        "subject": text("Subject"),
        "body": body,
        "snippet": _snippet(body),
        "received_at": when.isoformat(timespec="seconds"),
        "skip": bool(rec["flags"] & {"\\deleted", "\\draft"}),
    }


# ---- 수집 ----

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def imap_date(d: dt.date) -> str:
    """IMAP SEARCH 날짜(예: 04-Dec-2026). strftime %b는 로캘을 타서 직접 만든다."""
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


def _state(role: str, what: str, folder: str = "") -> str:
    return f"imap_{what}:{role}" + (f":{folder}" if folder else "")


def _new_uids(box: ReadOnlyMailbox, conn, role: str, folder: str, now: dt.datetime) -> tuple[list[int], str, int, str]:
    validity, uidnext = box.examine(folder)
    last_validity = get_state(conn, _state(role, "uidvalidity", folder))
    last_uid = int(get_state(conn, _state(role, "last_uid", folder)) or 0)
    if last_validity == validity and last_uid:
        mode = "incremental"
        uids = [u for u in box.search(f"UID {last_uid + 1}:*") if u > last_uid]
    else:
        mode = "first" if last_validity is None else "revalidate"
        days = FIRST_RUN_DAYS
        last_ok = get_state(conn, _state(role, "last_ok"))
        if last_validity is not None and last_ok:
            days = max(1, (now - dt.datetime.fromisoformat(last_ok)).days + 1)
        since = imap_date(now - dt.timedelta(days=days))
        uids = box.search(f"SINCE {since}")
        last_uid = 0
    top = max(uids + [last_uid, uidnext - 1 if uidnext else 0])
    return uids, validity, top, mode


def _fetch_records(box: ReadOnlyMailbox, folder: str, validity: str, uids: list[int]) -> list[dict]:
    recs = []
    for i in range(0, len(uids), CHUNK):
        chunk = uids[i:i + CHUNK]
        sizes = {r["uid"]: r for r in parse_fetch(box.fetch(chunk, "(UID RFC822.SIZE FLAGS INTERNALDATE)"))
                 if r["uid"] in chunk and b"RFC822.SIZE" in r["meta"]}
        small = [u for u in chunk if sizes.get(u, {}).get("size", 0) <= SIZE_MAX]
        big = [u for u in chunk if u not in small]
        got = parse_fetch(box.fetch(small, "(UID BODY.PEEK[])")) + parse_fetch(box.fetch(big, "(UID BODY.PEEK[HEADER])"))
        seen = set()
        for r in got:
            # 다른 기기가 표시를 바꾸면 서버가 끼워 보내는 FETCH(FLAGS만)는 버린다
            if r["uid"] not in chunk or not r["raw"] or r["uid"] in seen:
                continue
            seen.add(r["uid"])
            meta = sizes.get(r["uid"], {})
            r.update(size=meta.get("size", 0), flags=meta.get("flags", set()), internal=meta.get("internal"))
            recs.append(to_record(folder, validity, r))
    return recs


def collect(conn: sqlite3.Connection, role: str, email_addr: str, box: ReadOnlyMailbox,
            now: dt.datetime | None = None) -> dict:
    """로그인된 box로 계정 하나 수집. 반환: {'new','dup','sent','skip','mode'}."""
    now = now or dt.datetime.now().astimezone()
    with conn:
        conn.execute("INSERT INTO accounts(role, email) VALUES (?, ?) ON CONFLICT(role) DO UPDATE SET email = excluded.email",
                     (role, email_addr))
    counts = {"new": 0, "dup": 0, "sent": 0, "skip": 0}
    folders = box.folders()
    sent = sent_folder(folders)
    moves = []  # 모두 저장한 뒤에만 지점을 옮긴다 (중간 실패 → 다음에 다시 가져옴)
    # 받은편지함 먼저: 보낸 답장이 앞서 받은 메일을 표시할 수 있게
    uids, validity, top, mode = _new_uids(box, conn, role, INBOX, now)
    for r in sorted(_fetch_records(box, INBOX, validity, uids), key=lambda r: r["received_at"]):
        if r["skip"]:
            counts["skip"] += 1
            continue
        with conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO emails(account, id, thread_id, sender, subject, snippet, received_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (role, r["id"], r["thread_id"], r["sender"], r["subject"], r["snippet"], r["received_at"]))
        save_body(conn, role, r["id"], r["body"])
        counts["new" if cur.rowcount else "dup"] += 1
    moves.append((INBOX, validity, top))
    sent_error = None
    if sent:
        try:
            s_uids, s_validity, s_top, _ = _new_uids(box, conn, role, sent, now)
            for r in _fetch_records(box, sent, s_validity, s_uids):
                if r["skip"]:
                    continue
                with conn:
                    conn.execute(
                        "UPDATE emails SET replied = 1 WHERE account = ? AND received_at <= ? AND (thread_id = ? OR id = ?)",
                        (role, r["received_at"], r["thread_id"], r["reply_to"] or ""))
                counts["sent"] += 1
            moves.append((sent, s_validity, s_top))
        except Exception as e:  # noqa: BLE001 - 보낸메일함 실패는 답장 표시만 늦춘다(받은 메일 지점은 옮김)
            sent_error = f"보낸메일함: {type(e).__name__}: {e}"[:200]
    for folder, v, top_uid in moves:
        set_state(conn, _state(role, "uidvalidity", folder), v)
        set_state(conn, _state(role, "last_uid", folder), str(top_uid))
    set_state(conn, _state(role, "last_ok"), now.isoformat(timespec="seconds"))
    out = {**counts, "mode": mode}
    if sent_error:
        out["sent_error"] = sent_error
    return out


def password_path(role: str):
    from ..google_auth import SECRETS_DIR
    return SECRETS_DIR / f"imap_password_{role}.txt"


def open_mailbox(acc) -> ReadOnlyMailbox:
    """IMAP over SSL로 접속·로그인한 읽기 전용 메일함."""
    pw_file = password_path(acc.role)
    if not pw_file.exists() or not pw_file.read_text(encoding="utf-8").strip():
        raise ImapSetupNeeded(acc.role, f"앱 비밀번호 파일이 없어요: secrets/{pw_file.name}")
    box = ReadOnlyMailbox(imaplib.IMAP4_SSL(acc.host, acc.port, timeout=30))
    try:
        box.login(acc.email, pw_file.read_text(encoding="utf-8").strip())
    except imaplib.IMAP4.error as e:
        box.logout()
        raise ImapSetupNeeded(acc.role, "로그인 실패 — 메일 환경설정에서 IMAP 사용을 켰는지, "
                                        f"2단계 인증이면 앱 비밀번호인지 확인: {e}") from e
    return box


def collect_all(conn: sqlite3.Connection, cfg, opener=open_mailbox) -> dict:
    """imap 계정 전부. 반환: {role: 결과 또는 {'error', 'needs_login'}} — 한 계정 실패가 나머지를 멈추지 않는다."""
    out = {}
    for acc in cfg.accounts:
        if getattr(acc, "kind", "gmail") != "imap":
            continue
        box = None
        try:
            box = opener(acc)
            out[acc.role] = collect(conn, acc.role, acc.email or "", box)
        except ImapSetupNeeded as e:
            out[acc.role] = {"error": str(e), "needs_login": True}
        except Exception as e:  # noqa: BLE001
            out[acc.role] = {"error": f"{type(e).__name__}: {e}", "needs_login": False}
        finally:
            if box is not None:
                box.logout()
    return out
