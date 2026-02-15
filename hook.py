#!/usr/bin/env python3
"""
Claude Code PreToolUse hook — forwards permission requests to the Discord bot.

Reads tool call JSON from stdin, POSTs to the local bot, and outputs
a JSON permission decision based on the Discord response.

If the bot isn't running, falls through to normal CLI approval.
"""

import json
import sys
import os
import urllib.request
import urllib.error

PORT = int(os.environ.get("APPROVAL_BOT_PORT", "9271"))
BOT_URL = f"http://127.0.0.1:{PORT}/approve"


def format_details(tool_name, tool_input):
    """Format tool input into a readable string for the Discord embed."""
    if tool_name == "Bash":
        cmd = tool_input.get("command", "")
        desc = tool_input.get("description", "")
        return f"{desc}\n$ {cmd}" if desc else f"$ {cmd}"

    if tool_name == "Edit":
        path = tool_input.get("file_path", "?")
        old = tool_input.get("old_string", "")[:200]
        new = tool_input.get("new_string", "")[:200]
        return f"{path}\n- {old}\n+ {new}"

    if tool_name == "Write":
        path = tool_input.get("file_path", "?")
        content = tool_input.get("content", "")[:300]
        return f"{path}\n{content}"

    if tool_name == "NotebookEdit":
        path = tool_input.get("notebook_path", "?")
        return f"{path}\n{tool_input.get('new_source', '')[:300]}"

    if tool_name == "Task":
        desc = tool_input.get("description", "")
        prompt = tool_input.get("prompt", "")[:300]
        return f"{desc}\n{prompt}"

    return json.dumps(tool_input, indent=2)[:500]


FLAG_FILE = os.path.expanduser("~/.claude/hooks/discord_approval/discord_approve.flag")


def main():
    # Only send to Discord if the flag is enabled
    if not os.path.exists(FLAG_FILE):
        sys.exit(0)

    # Skip for Discord-spawned sessions (they already auto-approve)
    if os.environ.get("CLAUDE_FROM_DISCORD"):
        sys.exit(0)

    # Parse stdin
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, EOFError):
        sys.exit(0)

    tool_name = input_data.get("tool_name", "")
    tool_input = input_data.get("tool_input", {})

    details = format_details(tool_name, tool_input)
    payload = json.dumps({"tool": tool_name, "details": details}).encode()

    req = urllib.request.Request(
        BOT_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
    )

    try:
        resp = urllib.request.urlopen(req, timeout=310)
        result = json.loads(resp.read())

        if result.get("approved"):
            # Tell Claude Code to auto-approve this tool call
            output = {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": "Approved via Discord",
                }
            }
            print(json.dumps(output))
            sys.exit(0)
        else:
            # Block the tool call
            output = {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "Denied via Discord",
                }
            }
            print(json.dumps(output))
            sys.exit(0)

    except urllib.error.URLError:
        # Bot not running — fall through to normal CLI prompt
        sys.exit(0)
    except Exception:
        # Any other error — fall through to normal CLI prompt
        sys.exit(0)


if __name__ == "__main__":
    main()
