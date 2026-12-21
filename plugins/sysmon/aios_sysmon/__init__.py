"""시스템 모니터 플러그인: CPU·메모리·디스크·네트워크·GPU 사용률(읽기 전용, F24). 폴더를 지우면 메뉴·화면이 사라진다."""
from . import web

MODULES = [web]
