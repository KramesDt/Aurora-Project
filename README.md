# Aurora

A voice- and text-controlled assistant that runs your Linux desktop (Ubuntu, GNOME on Wayland).

**Status:** all 4 steps built — CLI, model routing, safety, core tools, GNOME popup, voice,
window/screen control, Aurora's browser, Spotify playback.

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

## Popup

```bash
.venv/bin/aurora --install-desktop          # Ctrl+Alt+Space hotkey, app-grid entry, autostart at login
.venv/bin/aurora --install-desktop "<Super>j"   # pick another shortcut
.venv/bin/aurora --uninstall-desktop
```

Press the shortcut to show or hide the popup. Enter sends, Esc hides, Ctrl+L starts a new chat,
`/model claude` switches model. Commands that need approval show Allow / Deny buttons (Deny is
focused, so a stray Enter never approves anything).

The popup is a single GTK4/libadwaita instance (`dev.aurora.Assistant` on D-Bus); the hotkey
just tells the running instance to toggle, so it responds in about 0.1 s.

## Voice

Two ways to talk:
- **Wake word:** "Hey Aurora, open Firefox" in one go, or "Hey Aurora", wait for the chime, then speak.
- **Push-to-talk:** press **Ctrl+Alt+V**, wait for the chime, speak. No wake word needed.

The popup shows what it heard and the reply is spoken. When an action needs approval, say
"yes" or "no" (or click). `/voice off` / `/voice on` in the popup mutes and unmutes the mic.

```bash
.venv/bin/aurora --mic-test         # record 6 s and see what the pipeline hears
.venv/bin/aurora --record-samples   # record known phrases, for comparing speech models
.venv/bin/aurora --setup-voice      # download models (also happens on first start)
.venv/bin/aurora --listen           # voice in the terminal, without the popup
```

Everything runs locally; only the transcribed text goes to the model.

| Stage | How |
|---|---|
| Mic / speaker | `pw-record` / `pw-play` (PipeWire) |
| Speech detection | Silero VAD (bundled with faster-whisper), ~1 ms per 80 ms frame; copes with fan noise |
| Wake word | Each speech segment gets a quick Whisper `base.en` pass; it wakes only if the segment *starts* with something that sounds like "Aurora" (fuzzy, with known mishearings). Segments that start like a greeting get a second look from `small.en`. |
| Request | Whisper `small.en`, beam 5, prompted with your `vocabulary` (~2 s on a 4-core i5) |
| Yes / no | Whisper on the short answer |
| Text-to-speech | Piper `en_US-amy-medium` |

Why this design: measured on the owner's voice, Vosk recognised "Aurora" in 0 of 6 samples and
`base.en` transcribed requests with 65% word error rate; `small.en` (beam 5) got 16%, and with the
vocabulary prompt all 6 test requests came out right, with no false wakes on decoy sentences.

Settings: `[voice]` in `config.toml` (models, `vocabulary`, voice, speaking).
Cost: ~1.4% of one CPU core idle, ~940 MB RAM (two Whisper models loaded). Logs: `~/.local/state/aurora/aurora.log`.

## Windows, screen, web and Spotify

One-time setup:

```bash
.venv/bin/aurora --install-extension   # then log out and back in once
.venv/bin/aurora --setup-browser       # downloads Aurora's Chromium (~170 MB, once)
.venv/bin/aurora --setup-spotify       # Spotify Premium: create a dev app, paste its Client ID, log in
```

| Say / type | What happens |
|---|---|
| "switch to Firefox", "maximize VS Code", "put this on the left half" | window tools via the extension |
| "move Spotify to workspace 2", "close the calculator" | closing asks first |
| "what's on my screen?", "read that error" | screenshot → vision model (DeepSeek `deepseek-flash`) |
| "click the Save button" | finds it with vision, **always asks first**, can miss |
| "press ctrl+t", "type hello" | keys/typing into the focused window; asks first for Enter, Delete, Ctrl+W… or when a terminal/editor has focus |
| "search the web for…", "what does this page say…" | `web_search` (in Aurora's browser) / `read_webpage` (no browser) |
| "log into X and …", "fill in this form" | Aurora's own browser (separate profile, its own logins); clicks on Buy/Send/Delete/Confirm… and typing into password or card fields ask first |
| "play Burna Boy", "play my Gym playlist", "play my liked songs", "queue Last Last" | Spotify Web API → your Firefox web player |

Notes:

- **The extension** (`aurora/gnome/extension/`) is what makes this possible on Wayland: it runs
  inside GNOME Shell and offers a D-Bus service (`dev.aurora.Shell`). Calls need a token that it
  regenerates at each login in `~/.local/state/aurora/shell-token` (0600), so sandboxed apps can't
  use it. Remove it with `aurora --uninstall-extension`.
- **Screenshots leave your computer** (they go to the vision model) — only when a request needs to
  see the screen. Settings: `[vision]` in `config.toml`.
- **Search engines may show a robot check** to Aurora's browser; solve it in that window once.
- **Spotify**: a Development Mode app needs the owner to have Premium (Spotify's 2026 rules).
  If the web player tab was just opened, Firefox may block sound until you click in that tab once.
  The refresh token lives in `~/.config/aurora/spotify-token.json` (0600).

## How it works

- **Models.** DeepSeek Flash (`deepseek-flash`) handles requests first (cheap, fast). Aurora switches to Claude
  if DeepSeek errors or a request runs past `escalate_after_steps` tool steps. Both share one
  provider-neutral history (`aurora/core/llm/base.py`), so a switch mid-conversation keeps context.
- **Tools** (`aurora/tools/`, `aurora --tools` lists them): apps, files, media/Spotify, volume,
  system stats, windows, screen (vision, click, keys, typing), web and browser, `run_command`.
- **Safety** (`aurora/safety/`): tools are `safe` (run freely), `confirm` (you approve each
  call), or ask depending on the call (e.g. a browser click on "Place order"). `run_command` always asks, refuses `sudo`, and a denylist blocks things like `rm -rf ~`
  even if approved. Every call is logged to `~/.local/state/aurora/audit.jsonl`.

## Layout

```
aurora/
  cli.py          terminal interface
  envfix.py       undoes snap env pollution (VS Code's terminal breaks GTK otherwise)
  ui/popup.py     GTK4 popup
  ui/desktop.py   hotkey, launcher entry and autostart installer
  voice/          mic/speaker, VAD, wake word, Whisper, Piper, voice loop
  logsetup.py     log file
  config.py       keys and settings
  core/agent.py   agent loop, routing, escalation
  core/llm/       claude.py (Anthropic SDK), deepseek.py (OpenAI-format API)
  tools/          registry + tool modules
  gnome/          GNOME Shell extension + its D-Bus client (windows, screenshots, input)
  browser/        Aurora's Playwright browser (runs on its own thread)
  integrations/   spotify.py (Web API, PKCE login)
  core/vision.py  questions about screenshots (DeepSeek or Claude)
  safety/         confirmation gate, denylist, audit log
```
