"""The agent loop: send the conversation, run requested tools, repeat until done."""

from __future__ import annotations

import getpass
import platform
import time
from pathlib import Path
from typing import Any, Callable

from aurora import safety
from aurora.config import Config
from aurora.core.llm.base import (
    AssistantTurn,
    LLMError,
    Provider,
    ToolResult,
    ToolResultsTurn,
    Turn,
    UserTurn,
)
from aurora.tools import browser as browser_tool
from aurora.tools import files as files_tool
from aurora.tools import media as media_tool
from aurora.tools import screen as screen_tool
from aurora.tools.registry import ToolError, all_tools, validate_args

MAX_STEPS = 15         # tool rounds per request before giving up
MAX_HISTORY_TURNS = 60  # older turns are dropped, starting from a user turn

# UI callback: (event, data). Events: tool_start, tool_end, escalate, thinking.
EventHandler = Callable[[str, dict[str, Any]], None]

SYSTEM_PROMPT = """\
You are Aurora, an assistant that controls the user's Linux computer for them.

Machine: {os}, GNOME desktop on Wayland. User: {user}. Home folder: {home}.
Today is {date}.

How to work:
- Act, don't explain. When the user asks for something a tool can do, call the tool.
- Prefer the specific tools (open_app, play_music, search_files, open_in_vscode, \
system_stats, set_volume, media_control, window tools) over run_command.
- Windows: list_windows / focus_window / arrange_window / close_window. To act inside an \
app, focus its window first, then press_keys / type_text. Keyboard shortcuts beat clicking.
- Seeing the screen: look_at_screen and click_on_screen send a screenshot to a vision model \
(off this computer) and clicks can miss, so use them only when the request needs the screen \
and no other tool can do it; after a click, check the result if it matters.
- The web: web_search and read_webpage for facts; browser_open / browser_click / \
browser_type to do things on a website in Aurora's own browser (its logins are separate from \
the user's Firefox); open_url to show the user a page in their Firefox. Never buy, pay, \
send, post or delete anything online unless the user clearly asked for exactly that.
- Music: play_music plays on Spotify (the user's browser web player) — pass kind='artist' \
for an artist, 'playlist' for their playlists, 'liked' for Liked Songs.
- Don't guess paths. If you aren't sure where something is, use search_files first.
- If several things match and it matters which one, ask the user briefly.
- If a tool fails, read the error and try a sensible alternative once; otherwise tell the user.
- Replies may be spoken aloud: keep them short and plain (one or two sentences, no \
markdown, no lists unless the user asks for detail).
"""


def _os_name() -> str:
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip('"')
    except OSError:
        pass
    return platform.platform()


class Agent:
    def __init__(self, config: Config, confirm: safety.Confirmer,
                 on_event: EventHandler | None = None, provider_override: str | None = None):
        self.config = config
        self.confirm = confirm
        self.on_event = on_event or (lambda e, d: None)
        self.tools = all_tools()
        self.providers = self._build_providers()
        if not self.providers:
            raise LLMError("No API keys found. Add ANTHROPIC_API_KEY and/or DEEPSEEK_API_KEY "
                           "to ~/.config/aurora/.env")
        preferred = provider_override or config.default_provider
        self.default = preferred if preferred in self.providers else next(iter(self.providers))
        self.history: list[Turn] = []
        if config.skip_dirs:
            files_tool.SKIP_DIRS = set(config.skip_dirs)
        media_tool.MUSIC_SERVICE = config.music_service
        screen_tool.CONFIG = config
        browser_tool.HEADLESS = config.browser_headless

    def _build_providers(self) -> dict[str, Provider]:
        providers: dict[str, Provider] = {}
        if self.config.deepseek_key:
            from aurora.core.llm.deepseek import DeepSeekProvider
            providers["deepseek"] = DeepSeekProvider(
                self.config.deepseek_key, self.config.deepseek_model, self.config.deepseek_base_url)
        if self.config.anthropic_key:
            from aurora.core.llm.claude import ClaudeProvider
            providers["claude"] = ClaudeProvider(
                self.config.anthropic_key, self.config.claude_model, self.config.claude_effort)
        return providers

    def system_prompt(self) -> str:
        return SYSTEM_PROMPT.format(os=_os_name(), user=getpass.getuser(),
                                    home=str(Path.home()), date=time.strftime("%A %d %B %Y"))

    def reset(self) -> None:
        self.history.clear()

    def _trim_history(self) -> None:
        if len(self.history) <= MAX_HISTORY_TURNS:
            return
        cut = len(self.history) - MAX_HISTORY_TURNS
        # Advance to the next user turn so no tool call loses its result.
        while cut < len(self.history) and not isinstance(self.history[cut], UserTurn):
            cut += 1
        self.history = self.history[cut:]

    def _escalation_target(self, current: str) -> str | None:
        if current != "claude" and "claude" in self.providers:
            return "claude"
        return None

    def ask(self, text: str) -> str:
        """Handle one user request and return Aurora's reply."""
        self._trim_history()
        self.history.append(UserTurn(text))
        provider_name = self.default
        escalated = False
        specs = [t.spec for t in self.tools.values()]
        system = self.system_prompt()

        for step in range(MAX_STEPS):
            provider = self.providers[provider_name]
            self.on_event("thinking", {"provider": provider_name})
            try:
                turn = provider.complete(system, self.history, specs)
            except LLMError as e:
                safety.audit("llm_error", provider=provider_name, error=str(e))
                target = None if escalated else self._escalation_target(provider_name)
                if target:
                    self.on_event("escalate", {"from": provider_name, "to": target, "why": str(e)})
                    provider_name, escalated = target, True
                    continue
                self._rollback_to_last_user_turn()
                raise

            self.history.append(turn)
            if not turn.tool_calls:
                return turn.text or "Done."

            self.history.append(ToolResultsTurn([self._run_tool(c.id, c.name, c.arguments)
                                                 for c in turn.tool_calls]))

            if (not escalated and step + 1 >= self.config.escalate_after_steps
                    and (target := self._escalation_target(provider_name))):
                self.on_event("escalate", {"from": provider_name, "to": target,
                                           "why": f"still working after {step + 1} steps"})
                provider_name, escalated = target, True

        return f"I stopped after {MAX_STEPS} steps without finishing. Tell me how you'd like to continue."

    def _rollback_to_last_user_turn(self) -> None:
        """After a hard failure, drop the unfinished request so history stays valid."""
        while self.history and not isinstance(self.history[-1], UserTurn):
            self.history.pop()
        if self.history:
            self.history.pop()

    def _run_tool(self, call_id: str, name: str, args: dict[str, Any]) -> ToolResult:
        tool = self.tools.get(name)
        if tool is None:
            return ToolResult(call_id, f"Unknown tool '{name}'.", is_error=True)
        error = validate_args(tool, args)
        if error:
            return ToolResult(call_id, error, is_error=True)

        shown = safety.public_args(tool, args)
        refusal = safety.check(tool, args, self.confirm)
        if refusal:
            safety.audit("tool_refused", tool=name, args=shown, reason=refusal)
            return ToolResult(call_id, refusal, is_error=True)

        self.on_event("tool_start", {"name": name, "args": shown})
        try:
            output, is_error = tool.func(**args), False
        except ToolError as e:
            output, is_error = str(e), True
        except Exception as e:  # a tool bug shouldn't kill the session
            output, is_error = f"Tool crashed: {type(e).__name__}: {e}", True
        safety.audit("tool_call", tool=name, args=shown, ok=not is_error, output=output[:500])
        self.on_event("tool_end", {"name": name, "output": output, "error": is_error})
        return ToolResult(call_id, output, is_error)
