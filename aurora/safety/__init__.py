"""Safety gate: decides whether a tool call runs, and logs every call."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from aurora.config import STATE_DIR
from aurora.tools.registry import Risk, Tool

# Asked before a CONFIRM-level tool runs: (tool, args) -> approved?
Confirmer = Callable[[Tool, dict[str, Any]], bool]

# Commands refused outright, even if the user approves.
_BLOCKED = [
    (re.compile(r"\brm\s+(-\w*\s+)*-\w*[rR]\w*\s+(-\w+\s+)*(/|~|\$HOME)/?(\s|$)"), "recursive delete of / or home"),
    (re.compile(r"\bmkfs(\.\w+)?\b"), "formatting a filesystem"),
    (re.compile(r"\bdd\b.*\bof=/dev/"), "writing raw to a device"),
    (re.compile(r":\(\)\s*\{\s*:\|:&\s*\};:"), "fork bomb"),
    (re.compile(r">\s*/dev/sd[a-z]"), "overwriting a disk"),
    (re.compile(r"\bchmod\s+(-\w+\s+)*-?R?\s*777\s+/(\s|$)"), "chmod 777 on /"),
]


def blocked_reason(command: str) -> str | None:
    for pattern, reason in _BLOCKED:
        if pattern.search(command):
            return reason
    return None


def audit(event: str, **fields: Any) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **fields}
    with open(STATE_DIR / "audit.jsonl", "a") as f:
        f.write(json.dumps(entry, default=str) + "\n")


def check(tool: Tool, args: dict[str, Any], confirm: Confirmer) -> str | None:
    """Return None if the call may run, or a reason string if it was refused."""
    if tool.name == "run_command":
        reason = blocked_reason(str(args.get("command", "")))
        if reason:
            return f"Blocked by safety rules ({reason})."
    needs_ok = tool.risk is Risk.CONFIRM
    if not needs_ok and tool.confirm_if is not None:
        needs_ok = tool.confirm_if(args) is not None
    if needs_ok and not confirm(tool, public_args(tool, args)):
        return "The user declined this action."
    return None


def public_args(tool: Tool, args: dict[str, Any]) -> dict[str, Any]:
    """Arguments safe to show and log (secrets hidden)."""
    return tool.redact(args) if tool.redact else args
