"""프로젝트 현황 플러그인(F4·F33): projects_root 아래 STATE.md를 읽어 DB projects 표에 넣고 /projects 화면을 보여 준다.
폴더를 지우면 수집과 화면이 사라지고, 브리핑의 프로젝트 칸은 비어 있게 된다(표는 코어에 남는다)."""
from . import web

MODULES = [web]
