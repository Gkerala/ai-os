"""오늘 브리핑 만들기 (작업 스케줄러가 매일 brief_time에 실행, 손으로 실행해도 됨).

    .venv\\Scripts\\python scripts/run_brief.py
    .venv\\Scripts\\python scripts/run_brief.py --if-missed   # 놓친 날만 (켜짐·로그온 보충 실행)

--if-missed: brief_time이 지났는데 오늘 브리핑이 없을 때만 만든다. 그 시각에 PC가 꺼져 있었거나
실패해서 놓쳤다면 켜고 로그온했을 때 보충한다(0.4.4, 사용자 요청으로 '보충 없음' 결정 변경).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aios import db  # noqa: E402
from aios.config import load_settings  # noqa: E402
from aios.google_auth import load_accounts  # noqa: E402
from aios.pipeline import run  # noqa: E402


def log_failure(e: Exception) -> None:
    """스케줄러는 콘솔이 없으니 실패도 logs/runs.jsonl 에 남긴다."""
    import datetime as dt
    import json
    import traceback

    from aios.pipeline import RUN_LOG

    RUN_LOG.parent.mkdir(exist_ok=True)
    rec = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "error": f"{type(e).__name__}: {e}",
           "trace": traceback.format_exc()[-1500:]}
    with RUN_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def missed_reason(conn, settings: dict, now=None) -> str | None:
    """보충 실행이 필요하면 None, 아니면 건너뛰는 이유."""
    import datetime as dt

    from aios.brief.build import latest

    now = now or dt.datetime.now().astimezone()
    hh, mm = map(int, str(settings["brief_time"]).split(":"))
    if (now.hour, now.minute) < (hh, mm):
        return f"아직 브리핑 시각({settings['brief_time']}) 전"
    b = latest(conn)
    if b and b.get("date") == now.date().isoformat():
        return f"오늘 브리핑이 이미 있음({b.get('generated_at')})"
    return None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    settings = load_settings()
    conn = db.connect()
    try:
        if "--if-missed" in argv:
            why = missed_reason(conn, settings)
            if why:
                print(f"보충 실행 안 함: {why}")  # pythonw(콘솔 없음)에서는 print가 아무것도 안 한다
                return 0
        b = run(conn, load_accounts(), settings)
    except Exception as e:
        log_failure(e)
        raise
    finally:
        conn.close()
    s = b["status"]
    print(f"브리핑 {b['date']} 생성 ({b['generated_at']}) — 할 일 {len(b['top3'])}, 답장 필요 {len(b['reply_needed'])}, "
          f"분류 {s.get('classify')}, 계정 {s.get('accounts')}")
    return 0


if __name__ == "__main__":
    if sys.stdout:  # 작업 스케줄러의 pythonw에는 콘솔이 없어 None
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
