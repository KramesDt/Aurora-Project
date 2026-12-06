"""Log to ~/.local/state/aurora/aurora.log (rotated)."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from aurora.config import STATE_DIR


def setup_logging(level: int = logging.INFO) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(STATE_DIR / "aurora.log", maxBytes=2_000_000, backupCount=2)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))
    root = logging.getLogger("aurora")
    root.setLevel(level)
    root.addHandler(handler)
