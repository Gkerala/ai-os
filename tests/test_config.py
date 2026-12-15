import json

import pytest

from aios import ROOT
from aios.config import DEFAULTS, ConfigError, load_settings


def test_root_points_at_project():
    assert (ROOT / "aios" / "__init__.py").exists()


def test_defaults_when_no_file(tmp_path):
    s = load_settings(tmp_path / "missing.json")
    assert s["brief_time"] == "08:00"
    assert s == DEFAULTS


def test_user_time_overrides_default(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"brief_time": "10:00"}), encoding="utf-8")
    s = load_settings(p)
    assert s["brief_time"] == "10:00"
    assert s["projects_root"] == DEFAULTS["projects_root"]


@pytest.mark.parametrize("bad", ["8:00", "24:00", "10:60", "ten", ""])
def test_bad_time_rejected(tmp_path, bad):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"brief_time": bad}), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(p)


def test_broken_json_rejected(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(p)


def test_example_file_is_valid():
    s = load_settings(ROOT / "config" / "settings.example.json")
    assert s["brief_time"] == "08:00"


def test_web_remote_default_off(tmp_path):
    assert load_settings(tmp_path / "none.json")["web_remote"] is False


def test_web_remote_must_be_bool(tmp_path):
    f = tmp_path / "s.json"
    f.write_text('{"web_remote": "yes"}', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(f)


def test_port_and_env_defaults(tmp_path):
    s = load_settings(tmp_path / "missing.json")
    assert s["web_port"] == 8765 and s["env"] == "prod"


@pytest.mark.parametrize("bad", [{"web_port": 80}, {"web_port": "8766"}, {"web_port": True}, {"env": "staging"}])
def test_bad_port_or_env_rejected(tmp_path, bad):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(p)


def test_version_is_0x():
    import aios
    assert aios.__version__.startswith("0.")


def test_plugin_and_area_settings_checked(tmp_path):
    p = tmp_path / "settings.json"
    for bad in ({"plugins": "x"}, {"plugin_paths": [1]}, {"task_areas": {"a": 1}}):
        p.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ConfigError):
            load_settings(p)
    p.write_text(json.dumps({"plugins": ["a"], "plugin_paths": ["b"], "task_areas": []}), encoding="utf-8")
    assert load_settings(p)["plugins"] == ["a"]
