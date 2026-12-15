"""PreToolUse 훅: 메일·일정을 바꾸는 MCP 도구 호출을 막는다.

ai-os는 메일·일정을 읽기만 한다. Gmail·캘린더 커넥터의 서버 이름은 계정마다 달라서
(예: mcp__<서버 id>__send_message, mcp__claude_ai_Gmail__send_message) 서버 이름이 아니라
도구 이름의 끝부분(동작)으로 판단한다.

Claude Code가 stdin으로 {"tool_name": ...} JSON을 넘기고, 종료 코드 2를 받으면 호출을 막고
stderr 내용을 Claude에게 보여 준다.
"""
from __future__ import annotations

import json
import re
import sys

# 도구 이름의 마지막 부분(서버 이름 뒤)에 걸리는 쓰기 동작
_WRITE_ACTION = re.compile(
    r"""^(
        send(_message|_email|_mail)? | reply(_all)? | forward
      | (create|update|delete|send)_draft
      | (un)?trash(_message|_thread)? | delete(_message|_thread|_email)?
      | (un)?label(_message|_thread)? | (create|update|delete)_label | update_message_labels
      | apply_sensitive_(message|thread)_label
      | (un)?mark_(message|thread)_spam | (un)?archive(_message|_thread)? | modify(_message|_thread)?
      | ([\w-]*calendar[\w-]*-)?(create|update|delete|cancel|move)[-_]events?
      | (create|update|delete|cancel|move|respond_to)_event
    )$""",
    re.VERBOSE,
)


def action_of(tool_name: str) -> str:
    """mcp__<server>__<action> 에서 <action>만 꺼낸다. MCP 도구가 아니면 빈 문자열."""
    if not tool_name.startswith("mcp__"):
        return ""
    parts = tool_name.split("__", 2)
    return parts[2] if len(parts) == 3 else ""


def is_blocked(tool_name: str) -> bool:
    action = action_of(tool_name)
    return bool(action) and bool(_WRITE_ACTION.match(action))


def main() -> int:
    # Windows 기본 인코딩(cp949) 대신 UTF-8로 내보내 한글 안내문이 깨지지 않게 한다
    for stream in (sys.stdin, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0  # 형식을 모르면 막지 않는다 (다른 도구까지 멈추지 않게)
    name = str(payload.get("tool_name", ""))
    if is_blocked(name):
        print(
            f"ai-os 규칙: 메일·일정은 읽기 전용이라 '{name}' 호출을 막았어요. "
            "보내기·답장·삭제·라벨·일정 변경은 사용자가 직접 해야 해요.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
