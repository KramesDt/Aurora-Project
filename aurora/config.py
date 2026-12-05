"""Configuration: API keys from ~/.config/aurora/.env, settings from config.toml."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "aurora"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "aurora"

ENV_TEMPLATE = """\
# Aurora API keys. This file is private (chmod 600). Never commit it.
ANTHROPIC_API_KEY=
DEEPSEEK_API_KEY=
"""

CONFIG_TEMPLATE = """\
# Aurora settings

# Which model handles requests first: "deepseek" or "claude".
default_provider = "deepseek"

# Hand the request to Claude when the default model fails, or after this many
# tool steps without finishing.
escalate_after_steps = 6

[claude]
model = "claude-opus-5-5"
effort = "medium"          # low | medium | high | xhigh | max

[deepseek]
model = "deepseek-v4-flash"
base_url = "https://api.deepseek.com"

[files]
# Folders search_files skips.
skip_dirs = ["node_modules", ".git", ".venv", "venv", "__pycache__", ".cache", "snap", "go/pkg",
             "site-packages", ".next"]
"""


@dataclass
class Config:
    default_provider: str = "deepseek"
    escalate_after_steps: int = 6
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "medium"
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_base_url: str = "https://api.deepseek.com"
    skip_dirs: list[str] = field(default_factory=list)

    @property
    def anthropic_key(self) -> str | None:
        return os.environ.get("ANTHROPIC_API_KEY") or None

    @property
    def deepseek_key(self) -> str | None:
        return os.environ.get("DEEPSEEK_API_KEY") or None


def ensure_config_files() -> None:
    """Create config templates on first run."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    env_path = CONFIG_DIR / ".env"
    if not env_path.exists():
        env_path.write_text(ENV_TEMPLATE)
        env_path.chmod(0o600)
    cfg_path = CONFIG_DIR / "config.toml"
    if not cfg_path.exists():
        cfg_path.write_text(CONFIG_TEMPLATE)


def load_config() -> Config:
    ensure_config_files()
    # Existing environment variables win over the file.
    load_dotenv(CONFIG_DIR / ".env", override=False)
    data = tomllib.loads((CONFIG_DIR / "config.toml").read_text())
    claude = data.get("claude", {})
    deepseek = data.get("deepseek", {})
    files = data.get("files", {})
    return Config(
        default_provider=data.get("default_provider", "deepseek"),
        escalate_after_steps=int(data.get("escalate_after_steps", 6)),
        claude_model=claude.get("model", "claude-opus-5-5"),
        claude_effort=claude.get("effort", "medium"),
        deepseek_model=deepseek.get("model", "deepseek-v4-flash"),
        deepseek_base_url=deepseek.get("base_url", "https://api.deepseek.com"),
        skip_dirs=list(files.get("skip_dirs", [])),
    )
