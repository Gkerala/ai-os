"""F38 IMAP 수집(네이버 등) — 가짜 IMAP 서버로. 메일 주소·내용은 합성."""
import datetime as dt
import email.message
import imaplib
import json
import re

import pytest

from aios.collect import imap
from aios.db import connect, get_state
from aios.google_auth import Account, AccountsConfig, AuthError, load_accounts, login

NOW = dt.datetime(2026, 12, 11, 9, 0).astimezone()
SENT_UTF7 = "&vPSwuLpUx3zVaA-"  # '보낸메일함'의 IMAP 수정 UTF-7


def raw(mid, subject="제목", frm="보낸이 <a@example.com>", body="본문 내용", refs=None, reply_to=None, html=False):
    m = email.message.EmailMessage()
    m["From"] = frm
    m["To"] = "me@example.com"
    m["Subject"] = subject
    m["Date"] = "Fri, 11 Dec 2026 08:00:00 +0900"
    if mid:
        m["Message-ID"] = mid
    if refs:
        m["References"] = " ".join(refs)
    if reply_to:
        m["In-Reply-To"] = reply_to
    if html:
        m.set_content(f"<html><style>x{{}}</style><body><p>{body}</p></body></html>", subtype="html")
    else:
        m.set_content(body)
    return m.as_bytes()


class FakeImap:
    """imaplib.IMAP4_SSL 흉내. 쓰기 명령이 불리면 기록해서 테스트가 잡는다."""

    def __init__(self, folders):
        # folders: {이름: {'validity': str, 'msgs': {uid: (bytes, flags, minutes_ago)}}}
        self.folders = folders
        self.cur = None
        self.calls = []
        self.untagged = {}

    def login(self, u, p):
        self.calls.append("LOGIN")
        return "OK", [b"ok"]

    def list(self):
        out = []
        for name in self.folders:
            flags = r"\HasNoChildren \Sent" if name == "Sent Messages" else r"\HasNoChildren"
            out.append(f'({flags}) "/" "{name}"'.encode())
        out.append(rb'(\HasNoChildren \Junk) "/" "Junk"')
        return "OK", out

    def select(self, mailbox, readonly=False):
        self.calls.append(("SELECT", mailbox, readonly))
        assert readonly, "쓰기 모드 SELECT"
        name = mailbox.strip('"')
        f = self.folders[name]
        self.cur = name
        self.untagged = {"UIDVALIDITY": [f["validity"].encode()],
                         "UIDNEXT": [str(max(f["msgs"], default=0) + 1).encode()]}
        return "OK", [str(len(f["msgs"])).encode()]

    def response(self, code):
        return code, self.untagged.pop(code, [None])

    def uid(self, cmd, *args):
        self.calls.append(("UID", cmd, args))
        msgs = self.folders[self.cur]["msgs"]
        if cmd == "SEARCH":
            crit = args[1]
            m = re.match(r"UID (\d+):\*", crit)
            if m:
                lo = int(m.group(1))
                hits = [u for u in msgs if u >= lo] or [max(msgs)] if msgs else []  # '*'는 마지막을 늘 포함
                return "OK", [" ".join(map(str, hits)).encode()]
            since = dt.datetime.strptime(crit.split()[1], "%d-%b-%Y")
            hits = [u for u, (_, _, ago) in msgs.items()
                    if (NOW - dt.timedelta(minutes=ago)).replace(tzinfo=None) >= since]
            return "OK", [" ".join(map(str, sorted(hits))).encode()]
        if cmd == "FETCH":
            uids, items = [int(x) for x in args[0].split(",")], args[1]
            data = []
            for n, u in enumerate(uids, 1):
                body, flags, ago = msgs[u]
                if "RFC822.SIZE" in items:
                    when = imaplib.Time2Internaldate(NOW - dt.timedelta(minutes=ago))
                    data.append(f'{n} (UID {u} RFC822.SIZE {len(body)} FLAGS ({flags}) INTERNALDATE {when})'.encode())
                else:
                    part = body.split(b"\n\n")[0] if "HEADER" in items else body
                    data.append((f"{n} (UID {u} BODY[] {{{len(part)}}}".encode(), part))
                    data.append(b")")
            return "OK", data
        raise AssertionError(f"허용 안 된 UID 명령 {cmd}")

    def logout(self):
        self.calls.append("LOGOUT")

    def __getattr__(self, name):  # store, copy, expunge, append …
        def bad(*a, **k):
            self.calls.append(("WRITE", name))
            raise AssertionError(f"쓰기 명령 {name}")
        return bad


def server(inbox=None, sent=None, validity="7"):
    return FakeImap({
        "INBOX": {"validity": validity, "msgs": dict(inbox or {})},
        "Sent Messages": {"validity": "9", "msgs": dict(sent or {})},
    })


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def run(conn, fake):
    return imap.collect(conn, "naver", "me@example.com", imap.ReadOnlyMailbox(fake), NOW)


def rows(conn):
    return conn.execute("SELECT id, thread_id, sender, subject, snippet, replied FROM emails ORDER BY received_at").fetchall()


def test_first_run_stores_recent_inbox_only(conn):
    fake = server({1: (raw("<old@x>"), "", 60 * 24 * 10), 2: (raw("<a1@x>", "회의 일정"), r"\Seen", 30),
                   3: (raw("<a2@x>", body="<b>굵게</b>", html=True), "", 20)})
    r = run(conn, fake)
    assert r == {"new": 2, "dup": 0, "sent": 0, "skip": 0, "mode": "first"}
    got = rows(conn)
    assert [g["subject"] for g in got] == ["회의 일정", "제목"]
    assert got[0]["snippet"] == "본문 내용"
    assert got[1]["snippet"] == "굵게" and "<" not in got[1]["snippet"]
    assert all(g["id"].startswith("m:") and "@" not in g["id"] for g in got)  # Message-ID는 해시로만
    assert get_state(conn, "imap_last_uid:naver:INBOX") == "3"


def test_only_readonly_commands_reach_server(conn):
    fake = server({1: (raw("<a@x>"), "", 5)}, {1: (raw("<s@x>", refs=["<a@x>"]), r"\Seen", 1)})
    run(conn, fake)
    assert not [c for c in fake.calls if isinstance(c, tuple) and c[0] == "WRITE"]
    selects = [c for c in fake.calls if isinstance(c, tuple) and c[0] == "SELECT"]
    assert selects and all(c[2] is True for c in selects)
    assert not any(c[1] == "Junk" for c in selects)  # 스팸함은 열지 않음
    fetches = [c[2][1] for c in fake.calls if isinstance(c, tuple) and c[:2] == ("UID", "FETCH")]
    assert fetches and all("PEEK" in f or "BODY" not in f for f in fetches)


@pytest.mark.parametrize("name", ["store", "copy", "move", "expunge", "append", "delete", "create", "rename",
                                  "select", "uid", "noop"])
def test_wrapper_blocks_write_commands(name):
    box = imap.ReadOnlyMailbox(server())
    with pytest.raises(imap.ReadOnlyViolation):
        getattr(box, name)


@pytest.mark.parametrize("items", ["(BODY[])", "(UID RFC822)", "(RFC822.TEXT)", "(BODY[TEXT])"])
def test_fetch_items_that_mark_seen_are_refused(items):
    with pytest.raises(imap.ReadOnlyViolation):
        imap.ReadOnlyMailbox(server({1: (raw("<a@x>"), "", 1)})).fetch([1], items)


def test_incremental_and_no_duplicates(conn):
    fake = server({1: (raw("<a@x>"), "", 30)})
    run(conn, fake)
    r = run(conn, fake)  # 새 메일 없음 — '*' 때문에 돌아온 마지막 UID도 다시 저장하지 않는다
    assert r["mode"] == "incremental" and r["new"] == 0
    fake.folders["INBOX"]["msgs"][2] = (raw("<b@x>", "새 메일"), "", 1)
    r = run(conn, fake)
    assert r["new"] == 1 and len(rows(conn)) == 2


def test_uidvalidity_change_rescans_without_duplicates(conn):
    fake = server({1: (raw("<a@x>"), "", 30)})
    run(conn, fake)
    fake = server({50: (raw("<a@x>"), "", 30), 51: (raw("<b@x>"), "", 10)}, validity="8")
    r = run(conn, fake)
    assert r["mode"] == "revalidate" and r["new"] == 1 and r["dup"] == 1
    assert len(rows(conn)) == 2


def test_sent_reply_marks_received_mail(conn):
    inbox = {1: (raw("<q@x>", "질문"), "", 60), 2: (raw("<other@x>", "다른 메일"), "", 50)}
    sent = {1: (raw("<r@x>", "Re: 질문", refs=["<q@x>"], reply_to="<q@x>"), r"\Seen", 10)}
    r = run(conn, server(inbox, sent))
    assert r["sent"] == 1
    replied = {g["subject"]: g["replied"] for g in rows(conn)}
    assert replied == {"질문": 1, "다른 메일": 0}


def test_reply_in_existing_thread_found_by_in_reply_to(conn):
    # 받은 메일 자체가 다른 대화의 답장(References 첫 값이 내 메일이 아님)이어도 In-Reply-To로 잡는다
    inbox = {1: (raw("<b@x>", "Re: 견적", refs=["<root@x>"]), "", 60)}
    sent = {1: (raw("<r@x>", "Re: 견적", refs=["<zzz@x>", "<b@x>"], reply_to="<b@x>"), "", 10)}
    run(conn, server(inbox, sent))
    assert rows(conn)[0]["replied"] == 1


def test_deleted_and_draft_flags_skipped(conn):
    r = run(conn, server({1: (raw("<a@x>"), r"\Deleted", 5), 2: (raw("<b@x>"), r"\Draft", 4),
                          3: (raw("<c@x>"), "", 3)}))
    assert r["skip"] == 2 and r["new"] == 1


def test_big_message_headers_only(conn, monkeypatch):
    monkeypatch.setattr(imap, "SIZE_MAX", 10)
    run(conn, server({1: (raw("<a@x>", "큰 메일"), "", 5)}))
    g = rows(conn)[0]
    assert g["subject"] == "큰 메일" and g["snippet"] == ""


def test_missing_message_id_still_unique(conn):
    run(conn, server({1: (raw(None, "아이디 없음"), "", 5), 2: (raw(None, "또 없음"), "", 4)}))
    assert len(rows(conn)) == 2


def test_folder_names():
    assert imap.decode_folder(SENT_UTF7) == "보낸메일함"
    assert imap.decode_folder("A&-B") == "A&B"
    flags, name = imap.parse_list_line(b'(\\HasNoChildren) "/" "' + SENT_UTF7.encode() + b'"')
    assert imap.sent_folder([(flags, name)]) == SENT_UTF7
    assert imap.sent_folder([({"\\hasnochildren"}, "INBOX")]) is None
    assert imap.parse_list_line(b'(\\Noselect) "/" Archive') == ({"\\noselect"}, "Archive")


def _cfg(*accs):
    return AccountsConfig(client_secret=None, accounts=tuple(accs))


def test_collect_all_only_imap_and_errors_isolated(conn, monkeypatch):
    good = Account("naver", "me@example.com", "imap", "imap.example.com")
    bad = Account("naver2", "you@example.com", "imap", "imap.example.com")
    gm = Account("personal", "p@example.com")

    def opener(acc):
        if acc.role == "naver2":
            raise imap.ImapSetupNeeded(acc.role, "앱 비밀번호 파일이 없어요")
        assert acc.kind == "imap"
        return imap.ReadOnlyMailbox(server({1: (raw("<a@x>"), "", 5)}))

    real_collect = imap.collect  # 첫 수집 7일 창을 NOW 기준으로 — 날짜가 지나도 같게
    monkeypatch.setattr(imap, "collect", lambda *a, now=None: real_collect(*a, now=now or NOW))
    out = imap.collect_all(conn, _cfg(gm, good, bad), opener)
    assert set(out) == {"naver", "naver2"}
    assert out["naver"]["new"] == 1
    assert out["naver2"]["needs_login"] is True


def test_open_mailbox_without_password(tmp_path, monkeypatch):
    monkeypatch.setattr(imap, "password_path", lambda role: tmp_path / f"imap_password_{role}.txt")
    with pytest.raises(imap.ImapSetupNeeded, match="앱 비밀번호"):
        imap.open_mailbox(Account("naver", "me@example.com", "imap", "imap.example.com"))


def test_gmail_and_calendar_skip_imap_accounts(conn):
    from aios.collect import calendar, gmail

    acc = Account("naver", "me@example.com", "imap", "imap.example.com")

    def boom(role):
        raise AssertionError("imap 계정에 Google API를 부름")

    assert gmail.collect_all(conn, _cfg(acc), boom) == {}
    assert calendar.collect_all(conn, _cfg(acc), boom) == {}


def test_load_accounts_imap(tmp_path):
    p = tmp_path / "a.json"
    p.write_text(json.dumps({"accounts": [
        {"role": "personal", "email": "p@example.com"},
        {"role": "naver", "type": "imap", "email": "Me@Naver.com"},
        {"role": "other", "type": "imap", "email": "x@example.com", "host": "imap.example.com", "port": 1993},
    ]}), encoding="utf-8")
    cfg = load_accounts(p)
    assert cfg.get("personal").is_gmail
    n = cfg.get("naver")
    assert (n.kind, n.email, n.host, n.port) == ("imap", "me@naver.com", "imap.naver.com", 993)
    assert cfg.get("other").port == 1993


@pytest.mark.parametrize("acc, msg", [
    ({"role": "n", "type": "pop3", "email": "a@naver.com"}, "type"),
    ({"role": "n", "type": "imap", "email": ""}, "email"),
    ({"role": "n", "type": "imap", "email": "a@unknown.example"}, "host"),
])
def test_load_accounts_imap_errors(tmp_path, acc, msg):
    p = tmp_path / "a.json"
    p.write_text(json.dumps({"accounts": [acc]}), encoding="utf-8")
    with pytest.raises(AuthError, match=msg):
        load_accounts(p)


def test_google_login_refuses_imap_account():
    cfg = _cfg(Account("naver", "me@naver.com", "imap", "imap.naver.com"))
    with pytest.raises(AuthError, match="imap_password_naver"):
        login("naver", cfg)


def test_imap_date_is_english_regardless_of_locale():
    assert imap.imap_date(dt.date(2026, 12, 4)) == "04-Dec-2026"
    assert imap.imap_date(dt.date(2027, 1, 15)) == "15-Jan-2027"


# ---- 검증 지적 반영 (실제 imaplib 응답 모양) ----

def test_folder_name_sent_as_literal():
    class Lit(FakeImap):
        def list(self):
            return "OK", [b'(\\HasNoChildren) "/" "INBOX"',
                          (b'(\\HasNoChildren \\Sent) "/" {13}', b"Sent Messages"), b""]
    got = imap.ReadOnlyMailbox(Lit({})).folders()
    assert ({"\\hasnochildren", "\\sent"}, "Sent Messages") in got
    assert imap.sent_folder(got) == "Sent Messages"


def test_unsolicited_fetch_is_not_stored(conn):
    class Noisy(FakeImap):
        def uid(self, cmd, *args):
            typ, data = super().uid(cmd, *args)
            if cmd == "FETCH":  # 다른 기기가 읽음 표시를 바꿔서 끼어든 응답
                data = [b"3 (FLAGS (\\Seen) UID 1)", b"9 (FLAGS (\\Seen) UID 77)"] + data
            return typ, data
    fake = Noisy({"INBOX": {"validity": "7", "msgs": {1: (raw("<a@x>", "진짜"), "", 5)}},
                  "Sent Messages": {"validity": "9", "msgs": {}}})
    r = run(conn, fake)
    assert r["new"] == 1
    assert [g["subject"] for g in rows(conn)] == ["진짜"]


def test_binary_fetch_refused():
    with pytest.raises(imap.ReadOnlyViolation):
        imap.ReadOnlyMailbox(server({1: (raw("<a@x>"), "", 1)})).fetch([1], "(BINARY[1])")


def test_sent_folder_failure_keeps_inbox_progress(conn):
    class BadSent(FakeImap):
        def select(self, mailbox, readonly=False):
            if "Sent" in mailbox:
                return "NO", [b"busy"]
            return super().select(mailbox, readonly)
    fake = BadSent({"INBOX": {"validity": "7", "msgs": {1: (raw("<a@x>"), "", 5)}},
                    "Sent Messages": {"validity": "9", "msgs": {}}})
    r = run(conn, fake)
    assert r["new"] == 1 and "sent_error" in r
    assert get_state(conn, "imap_last_uid:naver:INBOX") == "1"
    assert run(conn, fake)["mode"] == "incremental"


def test_no_message_id_stable_across_uidvalidity(conn):
    run(conn, server({1: (raw(None, "아이디 없음"), "", 30)}))
    r = run(conn, server({40: (raw(None, "아이디 없음"), "", 30)}, validity="8"))
    assert r["dup"] == 1 and len(rows(conn)) == 1
