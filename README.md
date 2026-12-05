# Aurora

A voice- and text-controlled assistant that runs your Linux desktop (Ubuntu, GNOME on Wayland).

**Status:** step 1 of 4 — text CLI, model routing, safety layer, core tools.
Next: GNOME popup → "Hey Aurora" voice → windows / browser / screen.

## Setup

```bash
sudo apt install python3.12-venv            # one-time, needed to create the venv
python3 -m venv --system-site-packages .venv # system packages give access to PyGObject (GTK, D-Bus)
.venv/bin/pip install -e .
```

Add your keys to `~/.config/aurora/.env` (created on first run, private to your user):

```
ANTHROPIC_API_KEY=...
DEEPSEEK_API_KEY=...
```

Settings live in `~/.config/aurora/config.toml` (default model, Claude effort, escalation, skipped folders).

## Use

```bash
.venv/bin/aurora                       # chat; /model claude, /reset, /quit
.venv/bin/aurora open firefox          # one request
.venv/bin/aurora --model claude "how much RAM is free?"
.venv/bin/aurora --tools               # list tools
```

## How it works

- **Models.** DeepSeek V4 Flash handles requests first (cheap, fast). Aurora switches to Claude
  if DeepSeek errors or a request runs past `escalate_after_steps` tool steps. Both share one
  provider-neutral history (`aurora/core/llm/base.py`), so a switch mid-conversation keeps context.
- **Tools** (`aurora/tools/`): `open_app`, `list_apps`, `open_in_vscode`, `open_path`,
  `play_music`, `media_control`, `set_volume`, `system_stats`, `search_files`, `run_command`.
- **Safety** (`aurora/safety/`): tools are `safe` (run freely) or `confirm` (you approve each
  call). `run_command` always asks, refuses `sudo`, and a denylist blocks things like `rm -rf ~`
  even if approved. Every call is logged to `~/.local/state/aurora/audit.jsonl`.

## Layout

```
aurora/
  cli.py          terminal interface
  config.py       keys and settings
  core/agent.py   agent loop, routing, escalation
  core/llm/       claude.py (Anthropic SDK), deepseek.py (OpenAI-format API)
  tools/          registry + tool modules
  safety/         confirmation gate, denylist, audit log
```
