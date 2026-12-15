import importlib.util
import json
import subprocess
import sys

import pytest

from aios import ROOT

HOOK = ROOT / ".claude" / "hooks" / "block_writes.py"
_spec = importlib.util.spec_from_file_location("block_writes", HOOK)
hook = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hook)

GMAIL = "mcp__00000000-0000-0000-0000-000000000000__"
OTHER = "mcp__claude_ai_Gmail__"


@pytest.mark.parametrize("action", [
    "send_message", "reply", "forward", "create_draft", "update_draft", "delete_draft",
    "trash_message", "trash_thread", "untrash_message", "label_message", "unlabel_thread",
    "create_label", "delete_label", "update_message_labels", "mark_thread_spam",
    "unmark_message_spam", "apply_sensitive_message_label", "archive_thread", "delete_email",
])
@pytest.mark.parametrize("server", [GMAIL, OTHER])
def test_mail_writes_blocked(server, action):
    assert hook.is_blocked(server + action)


@pytest.mark.parametrize("name", [
    "mcp__509bf6ce__notion-calendar-create-events",
    "mcp__509bf6ce__notion-calendar-update-events",
    "mcp__509bf6ce__notion-calendar-cancel-events",
    "mcp__claude_ai_Google_Calendar__create_event",
    "mcp__claude_ai_Google_Calendar__delete_event",
])
def test_calendar_writes_blocked(name):
    assert hook.is_blocked(name)


@pytest.mark.parametrize("name", [
    GMAIL + "search_threads", GMAIL + "get_message", GMAIL + "get_thread",
    GMAIL + "list_labels", GMAIL + "list_drafts", GMAIL + "get_draft",
    "mcp__509bf6ce__notion-calendar-list-events",
    "mcp__claude_ai_Google_Calendar__list_events",
    "Read", "Bash", "Edit",
])
def test_reads_and_non_mcp_allowed(name):
    assert not hook.is_blocked(name)


def _run(payload: str):
    return subprocess.run(
        [sys.executable, str(HOOK)], input=payload.encode("utf-8"), capture_output=True
    )


def test_script_blocks_with_exit_2():
    r = _run(json.dumps({"tool_name": GMAIL + "send_message", "tool_input": {}}))
    assert r.returncode == 2
    assert "읽기 전용" in r.stderr.decode("utf-8")  # 한글이 UTF-8로 나와야 함


def test_script_allows_reads():
    r = _run(json.dumps({"tool_name": GMAIL + "search_threads", "tool_input": {}}))
    assert r.returncode == 0


def test_script_ignores_bad_input():
    assert _run("not json").returncode == 0


def test_settings_wire_the_hook():
    s = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    entries = s["hooks"]["PreToolUse"]
    assert any("block_writes.py" in h["command"] for e in entries for h in e["hooks"])
    for name in s.get("permissions", {}).get("deny", []):
        assert hook.is_blocked(name), f"deny 목록과 훅 규칙이 어긋남: {name}"
