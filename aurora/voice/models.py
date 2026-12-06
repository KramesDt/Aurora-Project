"""Downloading and locating the local voice models."""

from __future__ import annotations

import os
import shutil
import urllib.request
from pathlib import Path
from typing import Callable

MODELS_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "aurora" / "models"

PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"

Progress = Callable[[str], None]


def _download(url: str, dest: Path, progress: Progress) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    progress(f"Downloading {url.rsplit('/', 1)[-1]}…")
    req = urllib.request.Request(url, headers={"User-Agent": "aurora-assistant"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, length=1 << 20)
    tmp.rename(dest)


def piper_voice_path(voice: str, progress: Progress = print) -> Path:
    """voice like 'en_US-amy-medium' → downloads .onnx and .onnx.json from rhasspy/piper-voices."""
    onnx = MODELS_DIR / "piper" / f"{voice}.onnx"
    config = onnx.with_suffix(".onnx.json")
    if onnx.exists() and config.exists():
        return onnx
    lang_region, name, quality = voice.split("-", 2)
    lang = lang_region.split("_")[0]
    base = f"{PIPER_BASE}/{lang}/{lang_region}/{name}/{quality}/{voice}"
    if not config.exists():
        _download(f"{base}.onnx.json", config, progress)
    if not onnx.exists():
        _download(f"{base}.onnx", onnx, progress)
    return onnx
