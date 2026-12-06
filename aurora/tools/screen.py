"""Seeing the screen and acting on it: screenshots to a vision model, clicks, keys, typing.

Screenshots go to the configured vision model (DeepSeek by default), i.e. off this
machine, so only take them when the user's request needs it.
"""

from __future__ import annotations

import re
import time

from aurora.config import STATE_DIR, Config
from aurora.core import vision
from aurora.gnome import shell
from aurora.tools.registry import Risk, ToolError, tool

CONFIG: Config | None = None  # set by the agent at startup
SHOT_PATH = STATE_DIR / "screens" / "latest.png"


def _config() -> Config:
    global CONFIG
    if CONFIG is None:
        from aurora.config import load_config
        CONFIG = load_config()
    return CONFIG


def _capture(target: str) -> vision.Image:
    shell.screenshot(SHOT_PATH, "window" if target == "window" else "screen")
    return vision.load_image(SHOT_PATH)


@tool("look_at_screen",
      "Take a screenshot and ask a vision model about it: what's on screen, read text or an error "
      "message, check whether something finished. The screenshot leaves this computer, so only use "
      "it when the request needs to see the screen.",
      {"question": {"type": "string", "description": "What to find out from the screenshot."},
       "target": {"type": "string", "enum": ["screen", "window"],
                  "description": "Whole screen (default) or only the focused window."}},
      ["question"])
def look_at_screen(question: str, target: str = "screen") -> str:
    image = _capture(target)
    return vision.ask_about_image(_config(), image, question)


def _click_prompt(args: dict) -> str:
    kind = "Double-click" if args.get("double") else ("Right-click" if args.get("button") == "right" else "Click")
    return f"{kind} “{args.get('target', '?')}” on the screen"


@tool("click_on_screen",
      "Click something visible on screen, described in words (e.g. 'the Save button', 'the Wi-Fi icon "
      "in the top bar'). Uses a screenshot and a vision model to find it, so it can miss: prefer the "
      "specific tools (browser_*, focus_window, media_control) when they can do the job.",
      {"target": {"type": "string", "description": "What to click, as it looks on screen."},
       "button": {"type": "string", "enum": ["left", "right", "middle"]},
       "double": {"type": "boolean", "description": "Double-click."}},
      ["target"], risk=Risk.CONFIRM, prompt=_click_prompt)
def click_on_screen(target: str, button: str = "left", double: bool = False) -> str:
    image = _capture("screen")
    found = vision.locate(_config(), image, target)
    if found is None:
        raise ToolError(f"Couldn't see '{target}' on the screen.")
    x, y, what = found
    # Screenshot pixels → screen (stage) coordinates; they differ with fractional scaling.
    info = shell.screen_info()
    from PIL import Image as PILImage
    with PILImage.open(SHOT_PATH) as im:
        sx, sy = info["width"] / im.width, info["height"] / im.height
    shell.click(x * sx, y * sy, {"left": 1, "middle": 2, "right": 3}[button], 2 if double else 1)
    return f"Clicked '{what}' at ({x * sx:.0f}, {y * sy:.0f}). Look at the screen again if you need to check the result."


_RISKY_KEYS = {"enter", "return", "kp_enter", "delete", "del"}
_RISKY_COMBOS = {"ctrl+w", "ctrl+q", "alt+f4", "ctrl+shift+w", "ctrl+shift+q", "ctrl+shift+delete",
                 "super+l", "ctrl+alt+delete", "ctrl+d", "ctrl+x"}
_TERMINALS = re.compile(r"terminal|console|kitty|alacritty|wezterm|konsole|tilix|ptyxis|foot|xterm|code",
                        re.I)


def _focused_is_terminal() -> bool:
    try:
        return any(w["focused"] and _TERMINALS.search(f"{w['app']} {w['wm_class']}")
                   for w in shell.list_windows())
    except Exception:
        return True  # can't tell: be careful


def _keys_risk(args: dict) -> str | None:
    combo = re.sub(r"\s+", "", str(args.get("keys", "")).lower())
    if combo in _RISKY_COMBOS or any(k in _RISKY_KEYS for k in combo.split("+")):
        return "keys that submit, close or delete"
    if _focused_is_terminal():
        return "a terminal or editor has focus"
    return None


@tool("press_keys",
      "Press a key or shortcut in the focused window, e.g. 'ctrl+t', 'space', 'ctrl+shift+n', 'F11', "
      "'super'. Combine keys with '+'. For several presses, call again.",
      {"keys": {"type": "string", "description": "Key or combination, e.g. 'ctrl+l', 'Escape', 'alt+Tab'."}},
      ["keys"], confirm_if=_keys_risk, prompt=lambda a: f"Press {a.get('keys')} in the focused window")
def press_keys(keys: str) -> str:
    shell.press_keys(keys)
    return f"Pressed {keys}."


def _type_risk(args: dict) -> str | None:
    if "\n" in str(args.get("text", "")):
        return "the text contains Enter"
    if _focused_is_terminal():
        return "a terminal or editor has focus"
    return None


def _type_prompt(args: dict) -> str:
    text = str(args.get("text", ""))
    return f"Type “{text[:80]}{'…' if len(text) > 80 else ''}” into the focused window"


@tool("type_text",
      "Type text into the focused window as if from the keyboard (focus the right window or field "
      "first). A newline presses Enter.",
      {"text": {"type": "string"}}, ["text"], confirm_if=_type_risk, prompt=_type_prompt)
def type_text(text: str) -> str:
    shell.type_text(text)
    time.sleep(0.05)
    return f"Typed {len(text)} characters."
