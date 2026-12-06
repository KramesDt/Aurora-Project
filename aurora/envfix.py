"""Undo environment changes made by snap-packaged parents (e.g. VS Code's terminal).

The VS Code snap points GTK/GIO at its own bundled schemas and modules. Anything
started from its terminal inherits that, which crashes GTK4 and can break apps we
launch. Run this before importing gi.
"""

from __future__ import annotations

import os

_SNAP_POLLUTION = (
    "GSETTINGS_SCHEMA_DIR", "GTK_PATH", "GTK_EXE_PREFIX", "GIO_MODULE_DIR",
    "GTK_IM_MODULE_FILE", "GDK_PIXBUF_MODULE_FILE", "LOCPATH", "GDK_BACKEND",
)


def clean_snap_environment() -> None:
    if not os.environ.get("SNAP"):
        return  # not launched from inside a snap
    # Snaps save the original values with a suffix like XDG_DATA_DIRS_VSCODE_SNAP_ORIG.
    for key in list(os.environ):
        for suffix in ("_VSCODE_SNAP_ORIG", "_SNAP_ORIG"):
            if key.endswith(suffix):
                original_key = key.removesuffix(suffix)
                value = os.environ.pop(key)
                if value:
                    os.environ[original_key] = value
                else:
                    os.environ.pop(original_key, None)
                break
    for key in _SNAP_POLLUTION:
        os.environ.pop(key, None)
    for key in list(os.environ):
        if key == "SNAP" or key.startswith("SNAP_"):
            os.environ.pop(key, None)
