"""옛 경로 호환: 프로젝트 현황 수집은 plugins/projects(aios_projects.projects)로 옮겼다. `from aios.collect import projects`를 쓰는 곳을 위해 남긴다."""
import importlib
import sys

from .. import plugins

plugins.bundled()
sys.modules[__name__] = importlib.import_module("aios_projects.projects")
