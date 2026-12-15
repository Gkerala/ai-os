"""주기 작업과 밖 데이터 캐시(DB `ext_cache`).

원칙: 화면 요청(GET) 중에는 밖 폴더를 읽거나 git·네트워크를 쓰지 않는다. 화면은 캐시만 본다.
- 코어: 프로젝트 현황(projects_root 아래 STATE.md) — 웹을 켤 때 + 30분마다
- 메일 받기 + 분류: 메일 화면 버튼
- 플러그인: on_start / periodic / refresh 훅 (aios/plugins.py)
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
import threading
from pathlib import Path

from . import db

log = logging.getLogger("aios.jobs")
EVERY = 30 * 60  # 초. 주기 작업 간격
_lock = threading.Lock()  # 코어 주기 작업


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def put(c: sqlite3.Connection, key: str, data, error: str | None = None) -> None:
    with c:
        c.execute("INSERT INTO ext_cache(key, json, fetched_at, error) VALUES (?, ?, ?, ?) "
                  "ON CONFLICT(key) DO UPDATE SET json = excluded.json, fetched_at = excluded.fetched_at, error = excluded.error",
                  (key, json.dumps(data, ensure_ascii=False), _now(), error))


def get(c: sqlite3.Connection, key: str) -> dict:
    """반환 {'data': ..., 'fetched_at': str|None, 'error': str|None}. 캐시가 없으면 data None."""
    try:
        r = c.execute("SELECT json, fetched_at, error FROM ext_cache WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:
        r = None
    if not r:
        return {"data": None, "fetched_at": None, "error": None}
    return {"data": json.loads(r["json"]), "fetched_at": r["fetched_at"], "error": r["error"]}


def run_projects(c: sqlite3.Connection, root: Path | str) -> None:
    """프로젝트 현황(F4): STATE.md 읽기만(git 없음). 설계 v2 표대로 웹 시작 때 + 30분마다도 — 브리핑을 기다리지 않게 (0.11.3)."""
    from .collect import projects as proj
    proj.collect(c, Path(root))


def refresh_core(db_path, root: Path | str) -> None:
    """코어 주기 작업 한 번(웹 시작 때·30분마다): 프로젝트 현황. 동시에 두 번 돌지 않는다."""
    if not _lock.acquire(blocking=False):
        return
    try:
        c = db.connect(db_path)
        try:
            run_projects(c, root)
        except Exception:  # noqa: BLE001
            log.exception("주기 작업 실패: projects")
        finally:
            c.close()
    finally:
        _lock.release()


# ---------- 메일 받기 + 분류 (메일 화면 버튼, 0.33.0 받기 / 0.34.0 분류도 — 사용자 결정 2026-12-14) ----------
_mail_lock = threading.Lock()  # 버튼을 두 번 눌러도 받기·분류는 한 번만
_mail_thread: threading.Thread | None = None  # 테스트가 끝나기를 기다릴 때 쓴다
_mail_phase: str | None = None  # 'fetch' | 'classify' — 화면의 '받는 중…'·'분류 중…'
MAIL_KEY = "mail_fetch"


def summarize_mail(result: dict) -> dict:
    """collect_mail 결과 → 화면용 요약. 계정 오류 글은 200자까지(메일 내용은 들어가지 않는다)."""
    new = sum(int(r.get("new", 0)) for r in result.values() if "error" not in r)
    errors = {role: {"error": str(r["error"])[:200], "needs_login": bool(r.get("needs_login"))}
              for role, r in result.items() if "error" in r}
    return {"new": new, "accounts": len(result), "errors": errors}


def _classify(c: sqlite3.Connection, classifier) -> dict:
    """분류는 아직 칸이 없는 메일만(classify_pending). 실패해도 받은 메일은 그대로 두고 한 줄 오류만.
    Claude 출력이 섞일 수 있어 원래 오류 글은 화면·캐시에 남기지 않는다."""
    from . import claude
    try:
        r = classifier(c)
    except claude.ClaudeUnavailable as e:
        why = "Claude 사용 한도" if e.limit else "Claude 실행 문제"
        return {"classified": 0, "classify_error": f"분류하지 못했어요({why}). 받은 메일은 미분류 칸에 있고, 다음 브리핑 때 다시 분류해요."}
    except Exception as e:  # noqa: BLE001
        log.warning("메일 분류 실패: %s", type(e).__name__)
        return {"classified": 0, "classify_error": f"분류하지 못했어요({type(e).__name__}). 받은 메일은 미분류 칸에 있고, 다음 브리핑 때 다시 분류해요."}
    out = {"classified": int(r.get("classified", 0)), "classify_error": None}
    if r.get("failed"):
        out["classify_error"] = f"{r['failed']}통은 분류하지 못했어요. 미분류 칸에 있고, 다음 브리핑 때 다시 분류해요."
    return out


def fetch_mail(db_path, collector, classifier=None) -> dict:
    """메일을 지금 받고(collector(conn) → collect_mail 결과), classifier가 있으면 이어서 미분류 메일만 분류.
    끝나면 캐시 'mail_fetch'에 요약. _mail_lock은 부른 쪽이 잡고 들어온다(start_mail_fetch). 반환은 요약."""
    global _mail_phase
    c = db.connect(db_path)
    try:
        _mail_phase = "fetch"
        try:
            summary = summarize_mail(collector(c))
            err = None
            if summary["errors"] and len(summary["errors"]) == summary["accounts"]:
                err = "모든 계정에서 받지 못했어요"
        except Exception as e:  # noqa: BLE001 - 화면에 오류로 보인다
            log.exception("메일 받기 실패")
            summary, err = {"new": 0, "accounts": 0, "errors": {}}, f"{type(e).__name__}: {e}"[:200]
        else:
            if classifier is not None:
                _mail_phase = "classify"
                put(c, MAIL_KEY + ":partial", summary)  # 분류 중에도 받은 수는 보이게
                summary.update(_classify(c, classifier))
        put(c, MAIL_KEY, summary, err)
        return summary
    finally:
        _mail_phase = None
        c.close()


def start_mail_fetch(db_path, collector, classifier=None) -> bool:
    """뒤에서 메일 받기(+분류)를 시작. 이미 하는 중이면 아무것도 안 하고 False."""
    global _mail_thread
    if not _mail_lock.acquire(blocking=False):
        return False

    def work():
        try:
            fetch_mail(db_path, collector, classifier)
        finally:
            _mail_lock.release()

    try:
        _mail_thread = threading.Thread(target=work, name="aios-mail-fetch", daemon=True)
        _mail_thread.start()
    except Exception:
        _mail_lock.release()
        raise
    return True


def mail_fetch_status(c: sqlite3.Connection) -> dict:
    """{'running', 'phase', 'fetched_at', 'error', 'new', 'errors', 'classified', 'classify_error'}
    — 화면과 /mail/fetch/status가 쓴다. 분류 중이면 new는 방금 받은 수."""
    running = _mail_lock.locked()
    last = get(c, MAIL_KEY)
    data = last["data"] or {}
    phase = _mail_phase if running else None
    if phase == "classify":
        data = get(c, MAIL_KEY + ":partial")["data"] or {}
    return {"running": running, "phase": phase or ("fetch" if running else None),
            "fetched_at": last["fetched_at"], "error": last["error"],
            "new": data.get("new"), "errors": data.get("errors") or {},
            "classified": data.get("classified"), "classify_error": data.get("classify_error")}


def _modules():
    """플러그인 모듈만 (코어 모듈 함수 이름이 훅과 겹쳐도 부르지 않게)."""
    from .modules import CORE, MODULES
    return [m for m in MODULES if m not in CORE]


def run_all(db_path, root: Path | str) -> None:
    """한 번 전부('지금 새로 고침' /jobs/refresh): 코어 + 플러그인 refresh."""
    from .plugins import call_all
    refresh_core(db_path, root)
    call_all(_modules(), "refresh", db_path, root)


def start(db_path, root: Path | str, every: int = EVERY) -> threading.Thread:
    """웹 시작 때 코어 작업과 플러그인 on_start를 한 번, 그 뒤로는 every초마다 코어 작업과 플러그인 periodic."""
    from .plugins import call_all
    stop = threading.Event()

    def loop():
        refresh_core(db_path, root)
        call_all(_modules(), "on_start", db_path, root)
        while not stop.wait(every):
            refresh_core(db_path, root)
            call_all(_modules(), "periodic", db_path, root)

    t = threading.Thread(target=loop, name="aios-jobs", daemon=True)
    t.stop = stop  # type: ignore[attr-defined]
    t.start()
    return t
