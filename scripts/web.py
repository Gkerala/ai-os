"""로컬 웹 화면 켜기 — http://127.0.0.1:<web_port> (운영 8765, 개발 폴더 8766)

    .venv\Scripts\python scripts/web.py

config/settings.json 의 web_remote 가 true면 Tailscale로 연결한 내 기기에서도
http://<PC의 Tailscale 이름 또는 100.x 주소>:8765 로 열린다.
그 밖(같은 공유기의 다른 기기, 인터넷)에서 온 요청은 앱이 403으로 막는다.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn  # noqa: E402

from aios.config import load_settings  # noqa: E402

if __name__ == "__main__":
    if sys.stdout is None:  # pythonw(창 없이 자동 실행)에는 콘솔이 없어서 로그를 파일로 보낸다
        log = open(Path(__file__).resolve().parent.parent / "logs" / "web.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    s = load_settings()
    host = "0.0.0.0" if s["web_remote"] else "127.0.0.1"
    uvicorn.run("aios.web.app:app", host=host, port=s["web_port"])
