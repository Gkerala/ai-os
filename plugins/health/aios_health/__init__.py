"""ai-os 건강 플러그인: 습관·식단(체중·프로필)·영양제. 저장소에 같이 들어 있어 기본으로 켜진다(aios/plugins.py BUNDLED).
이 폴더(plugins/health)를 지우면 메뉴·화면·카드가 빠지고 나머지는 그대로 돈다. DB 표는 코어(aios/db.py)가 만든다."""
from . import diet_web, habits_web, supplements_web

MODULES = [habits_web, diet_web, supplements_web]
