"""ai-os 예제 플러그인: 메모 한 줄을 개요 카드·메뉴·화면으로 보여 준다.

쓰는 법 (config/settings.json):
    {"plugins": ["hello_aios"], "plugin_paths": ["examples/hello_plugin"]}

훅 목록은 aios/plugins.py 맨 위 설명을 본다.
"""
from . import hello

MODULES = [hello]
