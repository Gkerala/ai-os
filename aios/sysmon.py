"""옛 경로 호환: 시스템 모니터는 plugins/sysmon(aios_sysmon.sysmon)으로 옮겼다. `from aios import sysmon`을 쓰는 곳을 위해 남긴다."""
import importlib
import sys

from . import plugins

plugins.bundled()
sys.modules[__name__] = importlib.import_module("aios_sysmon.sysmon")
