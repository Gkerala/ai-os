"""계정 하나를 Google에 로그인(읽기 전용)하고 토큰을 저장한다. 계정마다 한 번씩, 직접 실행:

    .venv\\Scripts\\python scripts/login.py --role personal
    .venv\\Scripts\\python scripts/login.py --role work
    .venv\\Scripts\\python scripts/login.py --check      # 저장된 토큰 상태만 확인 (창 안 열림)

imap 계정(네이버 등, accounts.json의 "type": "imap")은 로그인 창이 없다. secrets/imap_password_<role>.txt 에
앱 비밀번호를 넣고 --check 로 접속을 확인한다(메일함은 읽기 전용으로만 열어 봄).

로그인 화면에서 "확인되지 않은 앱" 경고가 나오면 [고급] → [이동]으로 진행한다(본인 앱).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aios.google_auth import (  # noqa: E402
    ACCOUNTS_FILE, AuthError, gmail_address, get_credentials, load_accounts, login,
)


def remember_email(role: str, email: str) -> None:
    """accounts.json에 email이 비어 있던 계정이면, 이번에 고른 계정을 적어 다음부터 고정한다."""
    data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
    for a in data["accounts"]:
        if a["role"] == role and not a.get("email"):
            a["email"] = email
            ACCOUNTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_imap(a) -> int:
    from aios.collect.imap import INBOX, ImapSetupNeeded, open_mailbox

    box = None
    try:
        box = open_mailbox(a)
        box.examine(INBOX)
        print(f"[{a.role}] 정상 (IMAP, 읽기 전용)")
        return 0
    except ImapSetupNeeded as e:
        print(e)
    except Exception as e:  # noqa: BLE001
        print(f"[{a.role}] IMAP 접속 실패: {type(e).__name__}: {e}")
    finally:
        if box is not None:
            box.logout()
    return 1


def check() -> int:
    cfg = load_accounts()
    bad = 0
    for a in cfg.accounts:
        if not a.is_gmail:
            bad += check_imap(a)
            continue
        try:
            creds = get_credentials(a.role)
            addr = gmail_address(creds)
            ok = a.email is None or addr.lower() == a.email
            print(f"[{a.role}] {'정상' if ok else '계정 불일치!'}")
            bad += not ok
        except AuthError as e:
            print(e)
            bad += 1
    return 1 if bad else 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--role")
    g.add_argument("--check", action="store_true")
    args = p.parse_args()
    try:
        if args.check:
            return check()
        email = login(args.role)
        remember_email(args.role, email)
        print(f"[{args.role}] 로그인 완료, 토큰 저장")
        return 0
    except AuthError as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
