"""Google 로그인(여러 계정). 메일은 읽기 전용, 일정은 읽기 + 추가(사용자 승인 2026-12-14).

- 계정 목록: config/accounts.json (git 제외)
- 토큰: secrets/google_token_<role>.json (git 제외), 계정마다 따로
- 요청 범위는 gmail.readonly + calendar.readonly + calendar.events(일정 추가용) 뿐. 다른 범위가 섞인 토큰은 쓰지 않는다.
  메일 쓰기 범위는 절대 넣지 않는다. calendar.events가 없는 예전 토큰도 그대로 쓰되, 일정 추가는 다시 로그인하라고 안내한다.
- 로그인한 계정이 accounts.json에 적힌 메일 주소와 다르면 토큰을 저장하지 않는다
  (다른 계정 토큰이 잘못 저장되는 일을 막기 위해).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import ROOT

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",  # 일정 추가 (ai-os 화면에서 사용자가 넣은 일정만)
]
CALENDAR_WRITE = "https://www.googleapis.com/auth/calendar.events"
ACCOUNTS_FILE = ROOT / "config" / "accounts.json"
SECRETS_DIR = ROOT / "secrets"
_ROLE = re.compile(r"^[a-z][a-z0-9_-]{0,30}$")


class AuthError(RuntimeError):
    pass


class NeedsLogin(AuthError):
    """토큰이 없거나 갱신이 안 됨 → scripts/login.py --role <role> 로 다시 로그인."""

    def __init__(self, role: str, why: str):
        super().__init__(f"[{role}] 다시 로그인이 필요해요 ({why}): python scripts/login.py --role {role}")
        self.role = role


IMAP_HOSTS = {"naver.com": "imap.naver.com"}  # 메일 주소 도메인 → 기본 IMAP 서버


@dataclass(frozen=True)
class Account:
    role: str
    email: str | None  # None이면 첫 로그인 때 고른 계정을 기록
    kind: str = "gmail"  # gmail: Google API(메일+일정) / imap: IMAP 메일만 (네이버 등, F38)
    host: str | None = None  # imap 계정의 서버 (기본: 메일 도메인으로 IMAP_HOSTS에서)
    port: int = 993  # IMAP over SSL

    @property
    def is_gmail(self) -> bool:
        return self.kind == "gmail"


@dataclass(frozen=True)
class AccountsConfig:
    client_secret: Path
    accounts: tuple[Account, ...]

    def get(self, role: str) -> Account:
        for a in self.accounts:
            if a.role == role:
                return a
        raise AuthError(f"accounts.json에 '{role}' 계정이 없어요")


def load_accounts(path: Path = ACCOUNTS_FILE) -> AccountsConfig:
    if not path.exists():
        raise AuthError(f"{path} 가 없어요. config/accounts.example.json 을 복사해 만드세요")
    data = json.loads(path.read_text(encoding="utf-8"))
    secret = Path(data.get("client_secret") or SECRETS_DIR / "google_client_secret.json")
    if not secret.is_absolute():
        secret = ROOT / secret
    accounts, seen = [], set()
    for raw in data.get("accounts", []):
        role = str(raw.get("role", ""))
        if not _ROLE.match(role):
            raise AuthError(f"role 이름이 잘못됐어요: {role!r} (영문 소문자·숫자·_·-)")
        if role in seen:
            raise AuthError(f"role 이 중복됐어요: {role}")
        seen.add(role)
        email = raw.get("email") or None
        email = email.strip().lower() if email else None
        kind = str(raw.get("type") or "gmail")
        if kind == "gmail":
            accounts.append(Account(role, email))
            continue
        if kind != "imap":
            raise AuthError(f"[{role}] type 은 \"gmail\" 또는 \"imap\" 이어야 해요: {kind!r}")
        if not email:
            raise AuthError(f"[{role}] imap 계정은 email(로그인 아이디)이 있어야 해요")
        host = raw.get("host") or IMAP_HOSTS.get(email.rsplit("@", 1)[-1])
        if not host:
            raise AuthError(f"[{role}] imap 서버를 몰라요 — accounts.json에 \"host\"를 적어 주세요")
        port = raw.get("port", 993)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise AuthError(f"[{role}] port 가 잘못됐어요: {port!r}")
        accounts.append(Account(role, email, "imap", str(host), port))
    if not accounts:
        raise AuthError("accounts.json에 계정이 하나도 없어요")
    return AccountsConfig(secret, tuple(accounts))


def token_path(role: str) -> Path:
    return SECRETS_DIR / f"google_token_{role}.json"


def scopes_allowed(granted) -> bool:
    """토큰 범위가 허용 목록(SCOPES) 안인지. 메일 쓰기 등 목록 밖 범위가 하나라도 있으면 False."""
    return bool(granted) and set(granted) <= set(SCOPES)


def can_add_events(creds) -> bool:
    return CALENDAR_WRITE in set(getattr(creds, "scopes", None) or [])


def email_matches(expected: str | None, actual: str) -> bool:
    return expected is None or expected.strip().lower() == actual.strip().lower()


def taken_by(cfg: AccountsConfig, role: str, actual: str) -> str | None:
    """이 메일 주소를 이미 쓰는 다른 role 이름. 같은 메일함을 두 번 읽지 않게 막는다."""
    for a in cfg.accounts:
        if a.role != role and a.email and a.email == actual.strip().lower():
            return a.role
    return None


def get_credentials(role: str, token_file: Path | None = None):
    """저장된 토큰을 읽고 필요하면 갱신한다. 로그인 창은 절대 열지 않는다(무인 실행용)."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_file = token_file or token_path(role)
    if not token_file.exists():
        raise NeedsLogin(role, "토큰 없음")
    creds = Credentials.from_authorized_user_file(str(token_file))
    if not scopes_allowed(creds.scopes):
        raise AuthError(f"[{role}] 토큰에 허용하지 않은 범위가 있어 쓰지 않아요: {creds.scopes}")
    if not creds.valid:
        if not creds.refresh_token:
            raise NeedsLogin(role, "갱신 토큰 없음")
        try:
            creds.refresh(Request())
        except RefreshError as e:
            raise NeedsLogin(role, f"갱신 실패: {e}") from e
        token_file.write_text(creds.to_json(), encoding="utf-8")
    return creds


def api_disabled_hint(error_text: str, api: str) -> str | None:
    """Google Cloud 프로젝트에서 API가 꺼져 있을 때 켜는 주소를 알려 준다."""
    if "accessNotConfigured" not in error_text and "SERVICE_DISABLED" not in error_text:
        return None
    m = re.search(r"project[= ](\d+)", error_text)
    project = f"?project={m.group(1)}" if m else ""
    return (f"Google Cloud에서 {api} API가 꺼져 있어요. 켜고 다시 실행하세요: "
            f"https://console.cloud.google.com/apis/library/{api}.googleapis.com{project}")


def gmail_address(creds) -> str:
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError

    svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
    try:
        return svc.users().getProfile(userId="me").execute()["emailAddress"]
    except HttpError as e:
        raise AuthError(api_disabled_hint(str(e), "gmail") or f"Gmail 확인 실패: {e}") from e


def login(role: str, cfg: AccountsConfig | None = None) -> str:
    """브라우저로 로그인하고, 계정이 맞을 때만 토큰을 저장한다. 저장한 메일 주소를 돌려준다."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    cfg = cfg or load_accounts()
    account = cfg.get(role)
    if not account.is_gmail:
        raise AuthError(f"[{role}] imap 계정은 Google 로그인이 아니라 secrets/imap_password_{role}.txt 에 "
                        "앱 비밀번호를 넣어요 (확인: python scripts/login.py --check)")
    if not cfg.client_secret.exists():
        raise AuthError(f"OAuth 클라이언트 파일이 없어요: {cfg.client_secret}")
    flow = InstalledAppFlow.from_client_secrets_file(str(cfg.client_secret), SCOPES)
    extra = {"prompt": "select_account consent"}
    if account.email:
        extra["login_hint"] = account.email
    creds = flow.run_local_server(port=0, open_browser=True, **extra)
    if not scopes_allowed(creds.scopes):
        raise AuthError(f"요청하지 않은 범위가 들어왔어요: {creds.scopes}")
    actual = gmail_address(creds)
    if not email_matches(account.email, actual):
        raise AuthError(
            f"[{role}] 다른 계정으로 로그인했어요. 토큰을 저장하지 않았어요. "
            "로그인 화면에서 accounts.json에 적힌 계정을 고르세요."
        )
    other = taken_by(cfg, role, actual)
    if other:
        raise AuthError(
            f"[{role}] 이 계정은 이미 '{other}' 역할로 연결돼 있어요. 토큰을 저장하지 않았어요. "
            "로그인 화면에서 다른 계정을 고르세요(목록에 없으면 '다른 계정 사용')."
        )
    SECRETS_DIR.mkdir(exist_ok=True)
    token_path(role).write_text(creds.to_json(), encoding="utf-8")
    return actual
