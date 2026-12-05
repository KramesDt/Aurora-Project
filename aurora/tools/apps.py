"""Launching desktop apps and opening things in VS Code / the default app."""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from aurora.tools.registry import ToolError, tool
from aurora.tools.files import find_paths


@dataclass
class DesktopApp:
    id: str
    name: str
    generic_name: str
    keywords: str
    path: Path


def _application_dirs() -> list[Path]:
    data_home = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))
    data_dirs = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
    dirs = [data_home, *data_dirs.split(":"),
            "/var/lib/snapd/desktop", "/var/lib/flatpak/exports/share",
            str(Path.home() / ".local/share/flatpak/exports/share")]
    seen, out = set(), []
    for d in dirs:
        p = Path(d) / "applications"
        if p.is_dir() and p not in seen:
            seen.add(p)
            out.append(p)
    return out


@lru_cache(maxsize=1)
def installed_apps() -> tuple[DesktopApp, ...]:
    apps: dict[str, DesktopApp] = {}
    for directory in _application_dirs():
        for path in directory.rglob("*.desktop"):
            app_id = path.name
            if app_id in apps:  # earlier dirs (user's) take precedence
                continue
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(path, encoding="utf-8")
            except (configparser.Error, UnicodeDecodeError):
                continue
            if "Desktop Entry" not in parser:
                continue
            entry = parser["Desktop Entry"]
            if entry.get("Type", "Application") != "Application":
                continue
            if entry.get("NoDisplay", "false").lower() == "true" or entry.get("Hidden", "false").lower() == "true":
                continue
            apps[app_id] = DesktopApp(
                id=app_id,
                name=entry.get("Name", app_id),
                generic_name=entry.get("GenericName", ""),
                keywords=entry.get("Keywords", ""),
                path=path,
            )
    return tuple(sorted(apps.values(), key=lambda a: a.name.lower()))


# Common spoken names that don't appear in the .desktop Name.
ALIASES = {
    "vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
    "browser": "web browser", "file manager": "files", "nautilus": "files",
    "chrome": "google chrome", "explorer": "files", "notepad": "text editor",
}


def _score(app: DesktopApp, query: str) -> int:
    q = query.lower().strip()
    q = ALIASES.get(q, q)
    name = app.name.lower()
    stem = app.id.lower().removesuffix(".desktop")
    if q == name or q == stem or stem.endswith("_" + q):
        return 100
    if name.startswith(q):
        return 80
    if q in name.split():
        return 70
    if q in name or q in stem:
        return 60
    if q in app.generic_name.lower():
        return 40
    if q in app.keywords.lower():
        return 30
    # Every word of the query appears somewhere in the app's names.
    haystack = f"{name} {stem} {app.generic_name.lower()} {app.keywords.lower()}"
    if all(word in haystack for word in q.split()):
        return 20
    return 0


def match_apps(query: str) -> list[DesktopApp]:
    scored = [(s, a) for a in installed_apps() if (s := _score(a, query)) > 0]
    scored.sort(key=lambda x: (-x[0], x[1].name))
    return [a for _, a in scored]


def _spawn(cmd: list[str]) -> None:
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


@tool(
    "open_app",
    "Launch an installed desktop application by name, e.g. 'firefox', 'brave', 'terminal', "
    "'files', 'settings', 'calculator'. Matches app names, generic names and keywords.",
    {"name": {"type": "string", "description": "App name or what it is (e.g. 'web browser')."}},
    ["name"],
)
def open_app(name: str) -> str:
    matches = match_apps(name)
    if not matches:
        raise ToolError(f"No installed app matches '{name}'. Try list_apps to see what's installed.")
    best = matches[0]
    _spawn(["gio", "launch", str(best.path)])
    others = ", ".join(a.name for a in matches[1:4])
    return f"Launched {best.name}." + (f" (Other matches: {others})" if others else "")


@tool(
    "list_apps",
    "List installed desktop apps, optionally filtered by a search term.",
    {"query": {"type": "string", "description": "Optional filter."}},
)
def list_apps(query: str = "") -> str:
    apps = match_apps(query) if query else list(installed_apps())
    if not apps:
        return f"No apps match '{query}'."
    names = [a.name for a in apps[:60]]
    more = f" …and {len(apps) - 60} more" if len(apps) > 60 else ""
    return ", ".join(names) + more


def _resolve_path(path_or_name: str, kind: str = "any") -> Path:
    """Turn '~/Documents/x', an absolute path, or just a name into a path."""
    p = Path(os.path.expanduser(path_or_name))
    if p.exists():
        return p.resolve()
    if "/" in path_or_name:
        raise ToolError(f"'{path_or_name}' doesn't exist.")
    hits = find_paths(path_or_name, kind=kind, limit=5)
    if not hits:
        raise ToolError(f"Couldn't find anything called '{path_or_name}'.")
    if len(hits) > 1:
        exact = [h for h in hits if h.name.lower() == path_or_name.lower()]
        if len(exact) == 1:
            return exact[0]
        raise ToolError("Several matches: " + "; ".join(str(h) for h in hits)
                        + ". Ask the user which one, or pass the full path.")
    return hits[0]


@tool(
    "open_in_vscode",
    "Open a folder or file in Visual Studio Code. Accepts a full path, a ~ path, or just a "
    "folder name (it searches the home folder for it).",
    {"path": {"type": "string", "description": "Path or folder name, e.g. 'Aurora-Project'."}},
    ["path"],
)
def open_in_vscode(path: str) -> str:
    code = shutil.which("code")
    if not code:
        raise ToolError("VS Code ('code' command) isn't installed or isn't on PATH.")
    target = _resolve_path(path)
    _spawn([code, str(target)])
    return f"Opened {target} in VS Code."


@tool(
    "open_path",
    "Open a file or folder with its default app (folders open in the file manager). "
    "Also opens URLs in the default browser.",
    {"path": {"type": "string", "description": "File path, folder path/name, or URL."}},
    ["path"],
)
def open_path(path: str) -> str:
    if "://" in path:
        _spawn(["gio", "open", path])
        return f"Opened {path}."
    target = _resolve_path(path)
    _spawn(["gio", "open", str(target)])
    return f"Opened {target}."
