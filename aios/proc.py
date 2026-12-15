"""밖 프로그램(git, claude, nvidia-smi) 실행 공통 옵션.

웹('ai-os web')과 브리핑('ai-os daily brief')은 작업 스케줄러가 pythonw(콘솔 없음)로 켠다.
콘솔이 없는 프로세스가 콘솔 프로그램을 띄우면 Windows가 그 프로그램에 새 콘솔 창을 만들어
화면에 검은 창이 잠깐 뜬다(0.9.1에서 확인). 그래서 모든 subprocess 호출에 CREATE_NO_WINDOW를 준다.
이 플래그로 띄운 프로그램이 다시 띄우는 하위 프로그램(git → ssh 등)도 창 없는 콘솔을 물려받는다.
"""
from __future__ import annotations

import subprocess

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Windows 밖에서는 0 (아무 효과 없음)
