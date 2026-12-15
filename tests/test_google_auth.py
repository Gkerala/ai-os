import json

import pytest

from aios import ROOT
from aios import google_auth as ga


def _write(tmp_path, data):
    p = tmp_path / "accounts.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def test_scopes_gmail_readonly_calendar_add_only():
    # 메일은 읽기만, 일정은 읽기 + 추가(calendar.events, 사용자 승인 2026-12-14). 그 밖의 범위는 없다
    assert set(ga.SCOPES) == {"https://www.googleapis.com/auth/gmail.readonly",
                              "https://www.googleapis.com/auth/calendar.readonly",
                              "https://www.googleapis.com/auth/calendar.events"}
    assert not any("gmail" in s and not s.endswith(".readonly") for s in ga.SCOPES)


def test_can_add_events():
    class C:
        def __init__(self, scopes):
            self.scopes = scopes
    assert ga.can_add_events(C(ga.SCOPES)) and not ga.can_add_events(C(ga.SCOPES[:2])) and not ga.can_add_events(C(None))


def test_load_accounts(tmp_path):
    cfg = ga.load_accounts(_write(tmp_path, {
        "client_secret": "secrets/x.json",
        "accounts": [{"role": "personal", "email": " Me@Example.com "}, {"role": "youtube", "email": ""}],
    }))
    assert cfg.client_secret == ROOT / "secrets" / "x.json"
    assert cfg.get("personal").email == "me@example.com"
    assert cfg.get("youtube").email is None


@pytest.mark.parametrize("data", [
    {"accounts": []},
    {"accounts": [{"role": "Personal"}]},
    {"accounts": [{"role": "a"}, {"role": "a"}]},
])
def test_bad_accounts_rejected(tmp_path, data):
    with pytest.raises(ga.AuthError):
        ga.load_accounts(_write(tmp_path, data))


def test_missing_accounts_file(tmp_path):
    with pytest.raises(ga.AuthError):
        ga.load_accounts(tmp_path / "nope.json")


def test_unknown_role(tmp_path):
    cfg = ga.load_accounts(_write(tmp_path, {"accounts": [{"role": "personal"}]}))
    with pytest.raises(ga.AuthError):
        cfg.get("youtube")


@pytest.mark.parametrize("granted,ok", [
    (ga.SCOPES, True),
    (ga.SCOPES[:1], True),
    (ga.SCOPES[:2], True),  # calendar.events 없는 예전 토큰도 계속 씀
    (["https://www.googleapis.com/auth/calendar"], False),  # 캘린더 전체 권한은 안 받음
    (ga.SCOPES + ["https://www.googleapis.com/auth/gmail.send"], False),
    (["https://mail.google.com/"], False),
    ([], False),
    (None, False),
])
def test_scope_guard(granted, ok):
    assert ga.scopes_allowed(granted) is ok


def test_email_match():
    assert ga.email_matches(None, "a@b.com")
    assert ga.email_matches("a@b.com", "A@B.com ")
    assert not ga.email_matches("a@b.com", "c@b.com")


def test_same_mailbox_cannot_take_two_roles(tmp_path):
    cfg = ga.load_accounts(_write(tmp_path, {"accounts": [
        {"role": "personal", "email": "me@example.com"}, {"role": "youtube", "email": ""},
    ]}))
    assert ga.taken_by(cfg, "youtube", "ME@example.com") == "personal"
    assert ga.taken_by(cfg, "youtube", "other@example.com") is None
    assert ga.taken_by(cfg, "personal", "me@example.com") is None


def test_tokens_live_in_ignored_secrets_dir():
    assert ga.token_path("youtube").parent == ROOT / "secrets"
    assert "secrets/" in (ROOT / ".gitignore").read_text(encoding="utf-8")


def test_no_token_needs_login(tmp_path):
    with pytest.raises(ga.NeedsLogin) as e:
        ga.get_credentials("personal", tmp_path / "none.json")
    assert "login.py --role personal" in str(e.value)


def test_token_with_write_scope_refused(tmp_path):
    t = tmp_path / "t.json"
    t.write_text(json.dumps({
        "token": "x", "refresh_token": "y", "client_id": "c", "client_secret": "s",
        "token_uri": "https://oauth2.googleapis.com/token",
        "scopes": ["https://www.googleapis.com/auth/gmail.modify"],
    }), encoding="utf-8")
    with pytest.raises(ga.AuthError) as e:
        ga.get_credentials("personal", t)
    assert not isinstance(e.value, ga.NeedsLogin)


def test_expired_token_refresh_failure_needs_login(tmp_path, monkeypatch):
    # 만료된 토큰 + 갱신 거부(비밀번호 변경·권한 취소 등) → 무인 실행이 멈추지 않고 재로그인 안내
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials

    t = tmp_path / "t.json"
    original = {
        "token": "x", "refresh_token": "y", "client_id": "c", "client_secret": "s",
        "token_uri": "https://oauth2.googleapis.com/token", "expiry": "2020-01-01T00:00:00Z",
        "scopes": list(ga.SCOPES),
    }
    t.write_text(json.dumps(original), encoding="utf-8")

    def boom(self, request):
        raise RefreshError("invalid_grant")

    monkeypatch.setattr(Credentials, "refresh", boom)
    with pytest.raises(ga.NeedsLogin) as e:
        ga.get_credentials("personal", t)
    assert "login.py --role personal" in str(e.value)
    assert json.loads(t.read_text(encoding="utf-8")) == original  # 실패 시 토큰 파일을 덮어쓰지 않음


def test_api_disabled_hint():
    msg = ("<HttpError 403 ... Gmail API has not been used in project 123456 before or it is disabled"
           " ... reason: accessNotConfigured>")
    hint = ga.api_disabled_hint(msg, "gmail")
    assert "gmail.googleapis.com?project=123456" in hint
    assert ga.api_disabled_hint("<HttpError 500 boom>", "gmail") is None


def test_example_accounts_file_is_valid():
    cfg = ga.load_accounts(ROOT / "config" / "accounts.example.json")
    assert [a.role for a in cfg.accounts] == ["personal", "work", "naver"]
    assert cfg.get("naver").kind == "imap" and cfg.get("naver").host == "imap.naver.com"
