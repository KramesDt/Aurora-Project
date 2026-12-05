"""Running shell commands. Always needs the user's approval."""

from __future__ import annotations

import os
import re
import subprocess

from aurora.tools.registry import Risk, ToolError, tool

MAX_OUTPUT = 4000


@tool(
    "run_command",
    "Run a bash command and return its output. Use only when no other tool fits. The user is "
    "asked to approve every command. Never use sudo. Commands time out after 30 seconds by "
    "default; don't start long-running or interactive programs.",
    {
        "command": {"type": "string", "description": "The bash command."},
        "reason": {"type": "string", "description": "One short sentence on why, shown to the user."},
        "timeout": {"type": "integer", "description": "Seconds, default 30, max 120."},
    },
    ["command", "reason"],
    risk=Risk.CONFIRM,
)
def run_command(command: str, reason: str = "", timeout: int = 30) -> str:
    if re.search(r"(^|[;&|(\s])sudo\b", command):
        raise ToolError("sudo isn't allowed. Tell the user the command to run themselves.")
    try:
        r = subprocess.run(["bash", "-c", command], capture_output=True, text=True,
                           timeout=max(1, min(timeout, 120)), cwd=os.path.expanduser("~"),
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ToolError(f"The command timed out after {timeout}s.")
    out = (r.stdout + (("\n[stderr]\n" + r.stderr) if r.stderr.strip() else "")).strip()
    if len(out) > MAX_OUTPUT:
        out = out[:MAX_OUTPUT] + f"\n…(truncated, {len(out) - MAX_OUTPUT} more characters)"
    return f"exit code {r.returncode}\n{out or '(no output)'}"
