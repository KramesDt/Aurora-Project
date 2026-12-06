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
model = "deepseek-flash"
base_url = "https://api.deepseek.com"

[voice]
enabled = true
# Whisper models (picked by measuring on the user's voice): a fast one checks each bit of
# speech for "Aurora", an accurate one transcribes the request.
wake_model = "base.en"         # tiny.en | base.en | small.en
command_model = "small.en"     # base.en (fast, weak with accents) | small.en | distil-medium.en (slow)
# Names speech recognition should get right: artists, apps, projects, people.
vocabulary = ["Burna Boy", "Aurora", "DeepSeek", "Ceetrine", "Dezenmart"]
piper_voice = "en_US-amy-medium"
speak_replies = true           # speak replies to voice requests
speak_typed_replies = false    # also speak replies to typed requests

[vision]
# Which model looks at screenshots ("what's on my screen?", "click the Save button").
# deepseek-flash accepts images; Claude is used if this provider has no key.
provider = "deepseek"          # deepseek | claude
deepseek_model = "deepseek-flash"

[browser]
# Aurora's own browser (Playwright Chromium, separate profile and logins).
headless = false               # true: work invisibly

[spotify]
# Fill in with `aurora --setup-spotify` (needs Spotify Premium).
client_id = ""

[music]
# Used when ~/Music has no match: "spotify" or "youtube_music" (opened in the browser).
service = "spotify"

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
    deepseek_model: str = "deepseek-flash"
    deepseek_base_url: str = "https://api.deepseek.com"
    skip_dirs: list[str] = field(default_factory=list)
    music_service: str = "spotify"
    voice_enabled: bool = True
    wake_model: str = "base.en"
    command_model: str = "small.en"
    vocabulary: list[str] = field(default_factory=list)
    piper_voice: str = "en_US-amy-medium"
    speak_replies: bool = True
    speak_typed_replies: bool = False
    vision_provider: str = "deepseek"
    vision_deepseek_model: str = "deepseek-flash"
    browser_headless: bool = False
    spotify_client_id: str = ""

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
    voice = data.get("voice", {})
    return Config(
        default_provider=data.get("default_provider", "deepseek"),
        escalate_after_steps=int(data.get("escalate_after_steps", 6)),
        claude_model=claude.get("model", "claude-opus-5-5"),
        claude_effort=claude.get("effort", "medium"),
        deepseek_model=deepseek.get("model", "deepseek-flash"),
        deepseek_base_url=deepseek.get("base_url", "https://api.deepseek.com"),
        skip_dirs=list(files.get("skip_dirs", [])),
        music_service=data.get("music", {}).get("service", "spotify"),
        voice_enabled=bool(voice.get("enabled", True)),
        wake_model=voice.get("wake_model", "base.en"),
        command_model=voice.get("command_model", "small.en"),
        vocabulary=list(voice.get("vocabulary", [])),
        piper_voice=voice.get("piper_voice", "en_US-amy-medium"),
        speak_replies=bool(voice.get("speak_replies", True)),
        speak_typed_replies=bool(voice.get("speak_typed_replies", False)),
        vision_provider=data.get("vision", {}).get("provider", "deepseek"),
        vision_deepseek_model=data.get("vision", {}).get("deepseek_model", "deepseek-flash"),
        browser_headless=bool(data.get("browser", {}).get("headless", False)),
        spotify_client_id=data.get("spotify", {}).get("client_id", "").strip(),
    )


def set_config_value(section: str, key: str, value: str) -> None:
    """Set `key = "value"` in a [section] of config.toml, keeping the rest (and comments)."""
    path = CONFIG_DIR / "config.toml"
    lines = path.read_text().splitlines()
    entry = f'{key} = "{value}"'
    start = next((i for i, l in enumerate(lines) if l.strip() == f"[{section}]"), None)
    if start is None:
        lines += ["", f"[{section}]", entry]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
        for i in range(start + 1, end):
            if lines[i].split("=", 1)[0].strip() == key:
                lines[i] = entry
                break
        else:
            lines.insert(start + 1, entry)
    path.write_text("\n".join(lines) + "\n")
