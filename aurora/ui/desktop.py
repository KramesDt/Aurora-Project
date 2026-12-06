"""Install / remove Aurora's GNOME integration:

- a custom keyboard shortcut that runs `aurora --popup`
- a .desktop entry (app name + icon in the dock/alt-tab, launchable from the app grid)
- an autostart entry that starts Aurora hidden at login, so the hotkey responds instantly
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

from aurora.ui.popup import APP_ID

MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
KEY_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/aurora/"
TALK_KEY_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/aurora-talk/"
DEFAULT_BINDING = "<Primary><Alt>space"
TALK_BINDING = "<Primary><Alt>v"

APPS_DIR = Path.home() / ".local/share/applications"
AUTOSTART_DIR = Path.home() / ".config/autostart"


def _aurora_command() -> str:
    # The console script installed next to the running interpreter (the venv's).
    return str(Path(sys.executable).with_name("aurora"))


def _gsettings(*args: str) -> str:
    r = subprocess.run(["gsettings", *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def _custom_bindings() -> list[str]:
    raw = _gsettings("get", MEDIA_KEYS, "custom-keybindings")
    raw = raw.removeprefix("@as ")
    return list(ast.literal_eval(raw)) if raw else []


def _desktop_entry(exec_args: str, extra: str = "") -> str:
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Aurora\n"
        "Comment=Voice and text assistant for your desktop\n"
        f"Exec={_aurora_command()} {exec_args}\n"
        "Icon=weather-clear-night\n"
        "Terminal=false\n"
        "Categories=Utility;\n"
        "StartupNotify=false\n"
        f"{extra}"
    )


def _set_shortcut(path: str, name: str, command: str, binding: str) -> None:
    bindings = _custom_bindings()
    if path not in bindings:
        bindings.append(path)
        _gsettings("set", MEDIA_KEYS, "custom-keybindings", str(bindings))
    schema = f"{MEDIA_KEYS}.custom-keybinding:{path}"
    _gsettings("set", schema, "name", name)
    _gsettings("set", schema, "command", command)
    _gsettings("set", schema, "binding", binding)


def install(binding: str = DEFAULT_BINDING, talk_binding: str = TALK_BINDING) -> str:
    _set_shortcut(KEY_PATH, "Aurora", f"{_aurora_command()} --popup", binding)
    _set_shortcut(TALK_KEY_PATH, "Aurora push-to-talk", f"{_aurora_command()} --talk", talk_binding)

    APPS_DIR.mkdir(parents=True, exist_ok=True)
    (APPS_DIR / f"{APP_ID}.desktop").write_text(_desktop_entry("--popup"))

    AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
    (AUTOSTART_DIR / f"{APP_ID}.desktop").write_text(
        _desktop_entry("--popup --background", "X-GNOME-Autostart-enabled=true\nNoDisplay=true\n"))

    from aurora.gnome import shell
    return (f"Installed: {binding} → popup, {talk_binding} → push-to-talk, app launcher entry, "
            f"and autostart at login. " + shell.install_extension())


def uninstall() -> str:
    bindings = [b for b in _custom_bindings() if b not in (KEY_PATH, TALK_KEY_PATH)]
    _gsettings("set", MEDIA_KEYS, "custom-keybindings", str(bindings))
    for path in (KEY_PATH, TALK_KEY_PATH):
        subprocess.run(["gsettings", "reset-recursively", f"{MEDIA_KEYS}.custom-keybinding:{path}"],
                       capture_output=True)
    for d in (APPS_DIR, AUTOSTART_DIR):
        (d / f"{APP_ID}.desktop").unlink(missing_ok=True)
    return "Removed Aurora's shortcut, launcher entry and autostart."
