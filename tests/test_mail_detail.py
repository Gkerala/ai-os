"""F39 메일 상세 + 번역 — 합성 데이터만."""
import base64
import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from aios import claude, db
from aios.brief import classify, mailtext, mailview
from aios.collect import gmail
from aios.web.app import create_app
from aios.web.common import linkify
from tests.fakes import FakeGmail, msg

NOW = dt.datetime.now().astimezone()
EN_BODY = "Hello,\n\nYour invoice for December is ready. Please review it before the due date.\n\nThanks, Billing team"


@pytest.fixture(autouse=True)
def clear_cache():
    mailview._CACHE.clear()
    yield
    mailview._CACHE.clear()


# ---- 글자로 바꾸기·언어 판단 ----

def test_html_to_text_drops_scripts_images_keeps_links_and_breaks():
    html = ('<html><head><style>p{}</style><title>x</title></head><body><p>첫 줄</p><img src="https://t.example/pixel.gif">'
            '<script>alert(1)</script><p>둘째 <a href="https://example.com/a">여기</a></p><ul><li>하나</li><li>둘</li></ul>'
            '<a href="mailto:x@example.com">메일</a>&nbsp;&amp;</body></html>')
    t = mailtext.html_to_text(html)
    assert "alert" not in t and "pixel" not in t and "p{}" not in t
    assert "첫 줄\n둘째 여기 (https://example.com/a)" in t
    assert "• 하나" in t and "• 둘" in t and t.endswith("메일 &")


def test_gmail_payload_prefers_plain_and_skips_attachments():
    enc = lambda s, cs="utf-8": base64.urlsafe_b64encode(s.encode(cs)).decode().rstrip("=")  # noqa: E731
    payload = {"mimeType": "multipart/mixed", "parts": [
        {"mimeType": "multipart/alternative", "parts": [
            {"mimeType": "text/plain", "headers": [{"name": "Content-Type", "value": 'text/plain; charset="euc-kr"'}],
             "body": {"data": enc("안녕하세요\r\n본문", "euc-kr")}},
            {"mimeType": "text/html", "body": {"data": enc("<p>무시</p>")}}]},
        {"mimeType": "text/plain", "filename": "a.txt", "body": {"attachmentId": "x"}}]}
    assert mailtext.from_gmail_payload(payload) == "안녕하세요\n본문"
    html_only = {"mimeType": "text/html", "body": {"data": enc("<div>위</div><div>아래</div>")}}
    assert mailtext.from_gmail_payload(html_only) == "위\n아래"


@pytest.mark.parametrize("texts, foreign", [
    (("Your invoice is ready", EN_BODY), True),
    (("회의 일정 안내", "내일 오후 3시에 뵙겠습니다. https://example.com"), False),
    (("[공지] Security update", "계정 보안을 위해 비밀번호를 변경해 주세요. Thank you"), False),
    (("OK", "감사"), False),  # 글자가 너무 적으면 한국어로
    (("Ihre Rechnung", "Vielen Dank für Ihre Bestellung bei uns heute"), True),
])
def test_is_foreign(texts, foreign):
    assert mailtext.is_foreign(*texts) is foreign


def test_save_body_keeps_first_and_truncates(tmp_path, monkeypatch):
    c = db.connect(tmp_path / "t.db")
    monkeypatch.setattr(mailtext, "BODY_MAX", 5)
    mailtext.save_body(c, "personal", "m1", "123456789")
    mailtext.save_body(c, "personal", "m1", "다른 본문")
    assert tuple(c.execute("SELECT body, truncated FROM email_bodies").fetchone()) == ("12345", 1)


# ---- 수집이 본문을 저장 ----

def test_gmail_collect_saves_body_and_backfills_old_rows(tmp_path):
    c = db.connect(tmp_path / "t.db")
    m = msg("a")
    m["payload"]["mimeType"] = "text/plain"
    m["payload"]["body"] = {"data": base64.urlsafe_b64encode("전체 본문 내용".encode()).decode()}
    _acc(c, "personal")
    c.execute("INSERT INTO emails(account, id, thread_id, subject, received_at) VALUES ('personal', 'a', 't', '예전', '2026-12-01')")
    c.commit()
    g = FakeGmail([m], profile_history="5")
    r = gmail.collect(c, "personal", "me@example.com", g)
    assert r["dup"] == 1  # 예전 메일 — 본문만 채움
    assert c.execute("SELECT body FROM email_bodies WHERE id = 'a'").fetchone()[0] == "전체 본문 내용"


# ---- 분류에서 한국어 제목 ----

def _acc(c, *roles):
    for r in roles:
        c.execute("INSERT OR IGNORE INTO accounts(role, email) VALUES (?, ?)", (r, f"{r}@example.com"))


def _seed(c, mid="e1", subject="Your invoice is ready", body=EN_BODY, label="action_needed", account="naver"):
    _acc(c, account)
    c.execute("INSERT INTO emails(account, id, thread_id, sender, subject, snippet, received_at, label, reason) "
              "VALUES (?, ?, 't', 'Billing <bill@example.com>', ?, ?, ?, ?, '청구서 확인')",
              (account, mid, subject, (body or "")[:300], NOW.isoformat(timespec="seconds"), label))
    if body is not None:
        mailtext.save_body(c, account, mid, body)
    c.commit()


def test_classify_stores_subject_ko_only_for_foreign(tmp_path):
    c = db.connect(tmp_path / "t.db")
    _acc(c, "p")
    for mid, subj, snip in (("en", "Your invoice is ready", EN_BODY), ("ko", "회의 일정 안내", "내일 오후 세 시에 회의가 있습니다 참석 부탁드립니다")):
        c.execute("INSERT INTO emails(account, id, thread_id, subject, snippet, received_at) VALUES ('p', ?, 't', ?, ?, '2026-12-13')",
                  (mid, subj, snip))
    c.commit()

    def runner(prompt, instr, purpose):
        assert purpose == "classify"
        return json.dumps({"emails": [
            {"id": "p:en", "label": "action_needed", "reason": "청구서", "due": None, "subject_ko": "청구서가 준비됐어요"},
            {"id": "p:ko", "label": "read_only", "reason": "공지", "due": None, "subject_ko": "회의 일정"}]}, ensure_ascii=False)
    classify.classify_pending(c, runner)
    got = dict(c.execute("SELECT id, subject_ko FROM emails").fetchall())
    assert got == {"en": "청구서가 준비됐어요", "ko": None}


def test_translate_subjects_backfills_and_renames_mail_task(tmp_path):
    c = db.connect(tmp_path / "t.db")
    _seed(c)
    from aios import tasks
    tasks.sync_from_mail(c, NOW)
    assert c.execute("SELECT title FROM tasks").fetchone()[0] == "Your invoice is ready"
    sent = []

    def runner(prompt, instr, purpose):
        sent.append(prompt)
        assert purpose == "subject_ko" and EN_BODY[30:60] not in prompt  # 제목만 보냄
        return '{"subjects": [{"id": "naver:e1", "ko": "청구서가 준비됐어요"}]}'
    assert classify.translate_subjects(c, runner) == {"translated": 1}
    assert c.execute("SELECT subject_ko FROM emails").fetchone()[0] == "청구서가 준비됐어요"
    assert c.execute("SELECT title FROM tasks").fetchone()[0] == "청구서가 준비됐어요"
    assert classify.translate_subjects(c, runner) == {"translated": 0} and len(sent) == 1  # 다시 묻지 않음


def test_mail_list_shows_korean_subject_with_original_in_title(tmp_path):
    c = db.connect(tmp_path / "t.db")
    _seed(c)
    c.execute("UPDATE emails SET subject_ko = '청구서가 준비됐어요'")
    c.commit()
    r = mailview.page(c, "action_needed", "7d")["rows"][0]
    assert r["subject"] == "청구서가 준비됐어요" and r["subject_orig"] == "Your invoice is ready"


# ---- 상세 화면·번역 ----

def client(path, runner):
    return TestClient(create_app(path, runner, guard=False, projects_root=path.parent / "no-root", env="prod"))


def no_call(*a, **k):
    raise AssertionError("claude 호출하면 안 됨")


def test_korean_mail_shows_body_without_translation(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect(path)
    _seed(c, subject="회의 일정 안내", body="안녕하세요.\n내일 오후 세 시 회의 자료를 보내 드립니다.\n자료: https://example.com/doc?a=1&b=2")
    t = client(path, no_call).get("/mail/naver/e1").text
    assert "회의 자료를 보내 드립니다" in t and 'id="md-toggle"' not in t and "/translate" not in t
    assert '<a href="https://example.com/doc?a=1&amp;b=2" target="_blank" rel="noopener noreferrer nofollow">' in t


def test_foreign_mail_page_translates_first_and_caches_in_memory_only(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect(path)
    _seed(c)
    calls = []

    def runner(prompt, instr, purpose):
        calls.append(purpose)
        assert "Your invoice for December" in prompt
        return "[제목]\n청구서가 준비됐어요\n[본문]\n안녕하세요,\n\n12월 청구서가 준비됐어요."
    cl = client(path, runner)
    page = cl.get("/mail/naver/e1").text
    assert 'id="md-toggle"' in page and "원본 보기" in page and 'data-url="/mail/naver/e1/translate"' in page
    assert 'id="md-src" class="md-body" hidden' in page  # 원문은 처음엔 숨김, 번역이 먼저
    r = cl.post("/mail/naver/e1/translate").json()
    assert r["subject"] == "청구서가 준비됐어요" and "12월 청구서" in r["body"] and r["cached"] is False
    assert cl.post("/mail/naver/e1/translate").json()["cached"] is True
    assert calls == ["translate"]
    # 번역본은 DB 어디에도 없다
    dump = "\n".join(c.iterdump())
    assert "12월 청구서" not in dump


def test_translate_unavailable_and_bad_output(tmp_path):
    path = tmp_path / "t.db"
    _seed(db.connect(path))

    def limited(*a):
        raise claude.ClaudeUnavailable("usage limit", limit=True)
    r = client(path, limited).post("/mail/naver/e1/translate")
    assert r.status_code == 503 and "원문" in r.json()["error"]
    r = client(path, lambda *a: "형식 없음").post("/mail/naver/e1/translate")
    assert r.status_code == 502


def test_spam_detail_defangs_body_and_translation(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect(path)
    _seed(c, subject="Urgent: verify your account", label="spam_suspect",
          body="Click https://evil.example/login now or email help@evil.example to keep your account active today")
    t = client(path, no_call).get("/mail/naver/e1").text
    assert "evil.example" not in t and "[링크 가림]" in t and "스팸·피싱 의심" in t
    r = client(path, lambda *a: "[제목]\n확인\n[본문]\nhttps://evil.example/login 을 누르세요").post("/mail/naver/e1/translate").json()
    assert "evil.example" not in r["body"]


def test_old_mail_without_body_and_404(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect(path)
    _seed(c, subject="예전 메일", body=None)
    cl = client(path, no_call)
    t = cl.get("/mail/naver/e1").text
    assert "앞부분만 있어요" in t
    assert cl.get("/mail/naver/없음").status_code == 404
    assert cl.post("/mail/naver/없음/translate").status_code == 404


def test_lists_link_to_detail(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect(path)
    _seed(c, mid="m:ab12", label="reply_needed")
    t = client(path, no_call).get("/mail?label=reply_needed").text
    assert 'href="/mail/naver/m%3Aab12"' in t
    assert client(path, no_call).get("/mail/naver/m:ab12").status_code == 200


def test_linkify_escapes_html():
    out = str(linkify('<b>x</b> https://example.com/a"><script> 끝.'))
    assert "<b>" not in out and "<script>" not in out
    assert out.count("<a ") == 1


# ---- 예전 메일 본문 채우기 (scripts/backfill_bodies.py) ----

def test_backfill_gmail_and_imap(tmp_path):
    import importlib.util
    from pathlib import Path

    from aios.collect import imap
    from aios.google_auth import Account
    from tests.test_imap import raw, server

    spec = importlib.util.spec_from_file_location("bf", Path(__file__).parent.parent / "scripts" / "backfill_bodies.py")
    bf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf)
    c = db.connect(tmp_path / "t.db")
    _acc(c, "personal", "naver")
    since = (NOW - dt.timedelta(days=30)).isoformat()
    for mid in ("g1", "gone"):
        c.execute("INSERT INTO emails(account, id, thread_id, subject, received_at) VALUES ('personal', ?, 't', 's', ?)",
                  (mid, NOW.isoformat()))
    c.commit()
    m = msg("g1")
    m["payload"]["mimeType"] = "text/plain"
    m["payload"]["body"] = {"data": base64.urlsafe_b64encode("지메일 본문".encode()).decode()}
    assert bf.fill_gmail(c, "personal", since, FakeGmail([m])) == {"filled": 1, "gone": 1}
    # IMAP: 먼저 수집(본문 저장)한 뒤 본문을 지워 '예전 메일'처럼 만들고 다시 채운다
    fake = server({1: (raw("<a@x>", body="네이버 본문입니다"), "", 5)})
    mail_now = dt.datetime(2026, 12, 11, 9, 0).astimezone()  # raw() 메일 날짜 기준 — 날짜가 지나도 같게
    imap.collect(c, "naver", "n@example.com", imap.ReadOnlyMailbox(fake), now=mail_now)
    c.execute("DELETE FROM email_bodies WHERE account = 'naver'")
    c.commit()
    acc = Account("naver", "n@example.com", "imap", "imap.example.com")
    assert bf.fill_imap(c, acc, mail_now - dt.timedelta(days=30), imap.ReadOnlyMailbox(fake)) == {"filled": 1}
    assert c.execute("SELECT body FROM email_bodies WHERE account = 'naver'").fetchone()[0] == "네이버 본문입니다"
    assert not [x for x in fake.calls if isinstance(x, tuple) and x[0] == "WRITE"]
    assert bf.fill_imap(c, acc, mail_now - dt.timedelta(days=30), imap.ReadOnlyMailbox(fake)) == {"filled": 0}


# ---- 검증 지적 반영 ----

def test_hostile_html_is_linear_time():
    import time
    t = time.time()
    for s in ('<a href="http://x">' * 40000, "<script " * 200000, "<!--" * 300000, "<style>" + "x" * 1_000_000):
        mailtext.html_to_text(s)
    assert time.time() - t < 5


def test_cached_translation_defanged_after_relabel_to_spam(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect(path)
    _seed(c, label="read_only", body="Please visit https://shop.example/deal for the holiday sale and contact sales@shop.example today")
    cl = client(path, lambda *a: "[제목]\n세일\n[본문]\nhttps://shop.example/deal 에서 세일, sales@shop.example 로 문의")
    assert "shop.example" in cl.post("/mail/naver/e1/translate").json()["body"]
    mailview.relabel(c, "naver", "e1", "spam_suspect")
    r = cl.post("/mail/naver/e1/translate").json()
    assert r["cached"] and "shop.example" not in r["body"]


def test_translate_refuses_korean_mail(tmp_path):
    path = tmp_path / "t.db"
    _seed(db.connect(path), subject="회의 일정 안내", body="안녕하세요 내일 오후 세 시 회의 자료를 보내 드립니다 확인 부탁드립니다")
    assert client(path, no_call).post("/mail/naver/e1/translate").status_code == 400


def test_translate_subjects_marks_korean_and_pipeline_keeps_classify_on_failure(tmp_path):
    c = db.connect(tmp_path / "t.db")
    _seed(c, mid="ko", subject="회의 일정 안내", body="안녕하세요 내일 오후 세 시 회의 자료를 보내 드립니다")
    assert classify.translate_subjects(c, no_call) == {"translated": 0}  # 외국어 없음 → 호출 없음
    assert c.execute("SELECT subject_ko FROM emails WHERE id = 'ko'").fetchone()[0] == ""
    assert mailview.page(c, "action_needed", "7d")["rows"][0]["subject"] == "회의 일정 안내"
    # 파이프라인: 제목 번역이 한도로 실패해도 분류 상태는 ok
    from aios import pipeline
    _seed(c, mid="en")
    c.execute("UPDATE emails SET subject_ko = NULL, label = NULL WHERE id = 'en'")
    c.commit()

    def runner(prompt, instr, purpose):
        if purpose == "subject_ko":
            raise claude.ClaudeUnavailable("usage limit", limit=True)
        return json.dumps({"emails": [{"id": "naver:en", "label": "read_only", "reason": "청구", "due": None}]})
    cfg = type("C", (), {"accounts": ()})()
    b = pipeline.run(c, cfg, {"projects_root": str(tmp_path)}, runner=runner, log_path=tmp_path / "r.jsonl",
                     gmail_factory=no_call, calendar_factory=no_call, imap_opener=no_call)
    assert b["status"]["classify"] == "ok"
    rec = json.loads((tmp_path / "r.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert rec["classify"]["classified"] == 1 and rec["classify"]["subject_ko_error"] == "ClaudeUnavailable"
