"""Window and workspace control, through Aurora's GNOME Shell extension."""

from __future__ import annotations

from aurora.gnome import shell
from aurora.tools.registry import Risk, ToolError, tool

WINDOW_ARG = {"type": "string",
              "description": "Which window: an app name or words from its title (e.g. 'firefox', "
                             "'spotify', 'vs code aurora'), 'focused' for the current one, or a window id."}


def _label(w: dict) -> str:
    app = w["app"] or w["wm_class"] or "window"
    title = w["title"] if w["title"] and w["title"] != app else ""
    flags = [f for f, on in (("focused", w["focused"]), ("minimized", w["minimized"]),
                             ("maximized", w["maximized"])) if on]
    ws = "all workspaces" if w["workspace"] < 0 else f"workspace {w['workspace'] + 1}"
    return f"[{w['id']}] {app}" + (f" — {title}" if title else "") + f" ({ws}{', ' if flags else ''}{', '.join(flags)})"


def _score(w: dict, words: list[str]) -> int:
    app, title, cls = w["app"].lower(), w["title"].lower(), w["wm_class"].lower()
    query = " ".join(words)
    if query == app or query == cls:
        return 100
    hay = f"{app} {cls} {title}"
    if not all(word in hay for word in words):
        return 0
    return 50 + sum(10 for word in words if word in app or word in cls)


ALIASES = {"vs code": "code", "vscode": "code", "visual studio code": "code", "browser": "firefox",
           "terminal": "terminal", "files": "nautilus", "file manager": "nautilus"}


def find_window(query: str) -> tuple[dict, list[dict]]:
    """Best match for `query` (topmost wins ties) and the other matches."""
    windows = shell.list_windows()
    if not windows:
        raise ToolError("No windows are open.")
    q = query.strip().lower()
    if q.isdigit():
        for w in windows:
            if w["id"] == int(q):
                return w, []
        raise ToolError(f"No window with id {q}.")
    if q in ("focused", "current", "this", "active", "this window", "current window"):
        focused = [w for w in windows if w["focused"]]
        if not focused:
            raise ToolError("No window has focus.")
        return focused[0], []
    q = ALIASES.get(q, q)
    words = q.split()
    scored = [(s, i, w) for i, w in enumerate(windows) if (s := _score(w, words))]
    if not scored:
        raise ToolError(f"No window matches '{query}'. Open windows:\n" + "\n".join(map(_label, windows)))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)  # list is bottom→top stacking order
    best = scored[0][2]
    return best, [w for _, _, w in scored[1:]]


def _also(others: list[dict]) -> str:
    return f" ({len(others)} other matching window{'s' if len(others) > 1 else ''})" if others else ""


@tool("list_windows", "List open windows (app, title, workspace, which has focus).")
def list_windows() -> str:
    windows = shell.list_windows()
    if not windows:
        return "No windows are open."
    info = shell.screen_info()
    return (f"Workspace {info['active_workspace'] + 1} of {info['workspaces']} is active.\n"
            + "\n".join(_label(w) for w in reversed(windows)))


@tool("focus_window", "Switch to a window (brings it to the front, un-minimizes, changes workspace).",
      {"window": WINDOW_ARG}, ["window"])
def focus_window(window: str) -> str:
    w, others = find_window(window)
    shell.window_action(w["id"], "focus")
    return f"Switched to {_label(w)}{_also(others)}."


@tool("arrange_window",
      "Maximize, restore, minimize, toggle fullscreen, or snap a window to the left/right half.",
      {"window": WINDOW_ARG,
       "action": {"type": "string",
                  "enum": ["maximize", "unmaximize", "minimize", "fullscreen", "left_half", "right_half"]}},
      ["window", "action"])
def arrange_window(window: str, action: str) -> str:
    w, others = find_window(window)
    if action in ("maximize", "left_half", "right_half", "fullscreen") and w["minimized"]:
        shell.window_action(w["id"], "focus")
    shell.window_action(w["id"], action)
    return f"Done: {action.replace('_', ' ')} {_label(w)}{_also(others)}."


@tool("move_window_to_workspace", "Move a window to another workspace (numbered from 1).",
      {"window": WINDOW_ARG, "workspace": {"type": "integer", "description": "Workspace number, from 1."}},
      ["window", "workspace"])
def move_window_to_workspace(window: str, workspace: int) -> str:
    w, others = find_window(window)
    shell.window_action(w["id"], "move_to_workspace", max(0, workspace - 1))
    return f"Moved {w['app'] or w['title']} to workspace {workspace}{_also(others)}."


@tool("switch_workspace", "Switch to a workspace (numbered from 1).",
      {"workspace": {"type": "integer", "description": "Workspace number, from 1."}}, ["workspace"])
def switch_workspace(workspace: int) -> str:
    shell.window_action(0, "switch_workspace", max(0, workspace - 1))
    info = shell.screen_info()
    return f"Now on workspace {info['active_workspace'] + 1} of {info['workspaces']}."


def _close_prompt(args: dict) -> str:
    try:
        w, _ = find_window(args["window"])
        return f"Close {w['app'] or 'the window'}" + (f" “{w['title']}”" if w["title"] else "")
    except Exception:
        return f"Close the window matching “{args.get('window')}”"


@tool("close_window", "Close a window (the app may ask to save first).",
      {"window": WINDOW_ARG}, ["window"], risk=Risk.CONFIRM, prompt=_close_prompt)
def close_window(window: str) -> str:
    w, others = find_window(window)
    shell.window_action(w["id"], "close")
    return f"Asked {_label(w)} to close{_also(others)}."
