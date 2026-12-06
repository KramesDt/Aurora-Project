"""Client for Aurora's GNOME Shell extension (windows, screenshots, keys, clicks).

The extension (aurora/gnome/extension/) runs inside GNOME Shell and serves
dev.aurora.Shell on the session bus. Each call carries the token the extension writes to
~/.local/state/aurora/shell-token when it starts.
"""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from aurora.config import STATE_DIR
from aurora.tools.registry import ToolError

UUID = "aurora@dev.aurora"
BUS_NAME = "dev.aurora.Shell"
OBJECT_PATH = "/dev/aurora/Shell"
IFACE = "dev.aurora.Shell"
EXTENSION_SRC = Path(__file__).with_name("extension")
EXTENSION_DIR = Path.home() / ".local/share/gnome-shell/extensions" / UUID
TOKEN_PATH = STATE_DIR / "shell-token"

NOT_RUNNING = ("Aurora's GNOME extension isn't running, so I can't see or control windows. "
               "Run `aurora --install-extension`, then log out and back in.")


class ShellUnavailable(ToolError):
    pass


def _bus():
    from gi.repository import Gio
    return Gio, Gio.bus_get_sync(Gio.BusType.SESSION, None)


def call(method: str, signature: str = "", *args: Any, timeout_ms: int = 10000) -> Any:
    """Call a token-protected method; returns the single unpacked result."""
    from gi.repository import GLib
    Gio, bus = _bus()
    try:
        token = TOKEN_PATH.read_text().strip()
    except OSError:
        raise ShellUnavailable(NOT_RUNNING) from None
    params = GLib.Variant(f"(s{signature})", (token, *args))
    try:
        result = bus.call_sync(BUS_NAME, OBJECT_PATH, IFACE, method, params, None,
                               Gio.DBusCallFlags.NONE, timeout_ms, None)
    except GLib.Error as e:
        message = Gio.DBusError.strip_remote_error(e) if Gio.DBusError.is_remote_error(e) else e.message
        if "ServiceUnknown" in str(e) or "was not provided" in message:
            raise ShellUnavailable(NOT_RUNNING) from None
        raise ToolError(f"GNOME Shell refused {method}: {message}") from None
    return result.unpack()[0]


def running() -> bool:
    try:
        Gio, bus = _bus()
        bus.call_sync(BUS_NAME, OBJECT_PATH, IFACE, "Version", None, None,
                      Gio.DBusCallFlags.NONE, 2000, None)
        return True
    except Exception:
        return False


# ----- typed helpers -----

def screen_info() -> dict:
    return json.loads(call("ScreenInfo"))


def list_windows() -> list[dict]:
    return json.loads(call("ListWindows"))


def window_action(window_id: int, action: str, arg: int = 0) -> None:
    call("WindowAction", "tsi", window_id, action, arg)


def screenshot(path: Path, what: str = "screen") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    call("Screenshot", "ss", what, str(path), timeout_ms=15000)
    return path


def press_keys(combo: str) -> None:
    call("PressKeys", "s", combo)


def type_text(text: str) -> None:
    call("TypeText", "s", text)


def click(x: float, y: float, button: int = 1, count: int = 1) -> None:
    call("Click", "dduu", float(x), float(y), button, count)


# ----- installation -----

def _enabled_extensions() -> list[str]:
    raw = subprocess.run(["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
                         capture_output=True, text=True, check=True).stdout.strip()
    raw = raw.removeprefix("@as ")
    return list(ast.literal_eval(raw)) if raw else []


def install_extension() -> str:
    """Copy the extension into GNOME's folder and mark it enabled. GNOME Shell on Wayland
    only discovers new extensions at login, so it starts working after a log-out/in."""
    EXTENSION_DIR.mkdir(parents=True, exist_ok=True)
    changed = False
    for src in EXTENSION_SRC.iterdir():
        dst = EXTENSION_DIR / src.name
        if not dst.exists() or dst.read_bytes() != src.read_bytes():
            shutil.copy2(src, dst)
            changed = True
    enabled = _enabled_extensions()
    if UUID not in enabled:
        subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions",
                        str(enabled + [UUID])], check=True)
    notes = []
    disabled_all = subprocess.run(["gsettings", "get", "org.gnome.shell", "disable-user-extensions"],
                                  capture_output=True, text=True).stdout.strip()
    if disabled_all == "true":
        notes.append("Note: user extensions are switched off globally (Extensions app → toggle at the top).")
    if running() and not changed:
        state = "The extension is installed and running."
    elif running():
        state = "Extension updated. Log out and back in to load the new version."
    else:
        state = "Extension installed. Log out and back in once to start it."
    return " ".join([state, *notes])


def uninstall_extension() -> str:
    enabled = [u for u in _enabled_extensions() if u != UUID]
    subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", str(enabled)], check=False)
    shutil.rmtree(EXTENSION_DIR, ignore_errors=True)
    return "Removed Aurora's GNOME extension (it stops at your next login)."
