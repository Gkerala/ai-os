"""프로젝트 복원 플러그인: 설정 projects_root 아래 restore/<폴더>/docs/restore/의 STATE·improvements·CHANGELOG를 읽어
/restore/<폴더> 화면, 개요 진행도, [복원·개선] 할 일의 세부 항목으로 보여 준다. projects_root를 비워 두면 아무것도 읽지 않는다.
aios_projects(프로젝트 현황 플러그인)의 STATE.md 읽기를 같이 쓴다."""
from . import restore

MODULES = [restore]
