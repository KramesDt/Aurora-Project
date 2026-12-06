"""Command-line interface.

    aurora                      interactive chat
    aurora "open firefox"       one request, then exit
    aurora --model claude ...   force a model for this session
    aurora --tools              list tools
    aurora --popup              show/hide the GNOME popup (what the hotkey runs)
    aurora --install-desktop    add the hotkey, launcher entry and autostart
    aurora --setup-voice        download the voice models
    aurora --listen             voice mode in the terminal (no popup)
    aurora --install-extension  install the GNOME extension (windows, screen, keys)
    aurora --setup-spotify      connect Spotify (Premium) for real playback
    aurora --setup-browser      download Aurora's browser
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from aurora.envfix import clean_snap_environment

# Must run before anything imports gi or launches apps.
clean_snap_environment()

from aurora.config import CONFIG_DIR, load_config  # noqa: E402
from aurora.core.agent import Agent  # noqa: E402
from aurora.core.llm.base import LLMError  # noqa: E402
from aurora.tools.registry import Risk, Tool, all_tools  # noqa: E402

DIM, BOLD, YELLOW, RED, CYAN, RESET = "\033[2m", "\033[1m", "\033[33m", "\033[31m", "\033[36m", "\033[0m"
if not sys.stdout.isatty():
    DIM = BOLD = YELLOW = RED = CYAN = RESET = ""


def confirm_in_terminal(tool: Tool, args: dict[str, Any]) -> bool:
    if tool.name == "run_command":
        print(f"{YELLOW}Aurora wants to run:{RESET} {BOLD}{args.get('command')}{RESET}")
        if args.get("reason"):
            print(f"{DIM}  why: {args['reason']}{RESET}")
    else:
        print(f"{YELLOW}Aurora wants to: {tool.describe(args)}{RESET} {DIM}{json.dumps(args, ensure_ascii=False)}{RESET}")
    try:
        answer = input("Allow? [y/N] ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")


def print_event(event: str, data: dict[str, Any]) -> None:
    if event == "tool_start":
        args = ", ".join(f"{k}={v!r}" for k, v in data["args"].items())
        print(f"{DIM}  → {data['name']}({args}){RESET}")
    elif event == "tool_end" and data["error"]:
        print(f"{DIM}{RED}  ✗ {data['output'][:200]}{RESET}")
    elif event == "escalate":
        print(f"{DIM}  ↑ switching {data['from']} → {data['to']} ({data['why'][:120]}){RESET}")


def run_once(agent: Agent, text: str) -> int:
    try:
        reply = agent.ask(text)
    except LLMError as e:
        print(f"{RED}{e}{RESET}", file=sys.stderr)
        return 1
    print(f"{CYAN}{reply}{RESET}")
    return 0


def repl(agent: Agent) -> int:
    print(f"{BOLD}Aurora{RESET} {DIM}(model: {agent.default}; available: {', '.join(agent.providers)}). "
          f"Commands: /reset, /model <name>, /quit{RESET}")
    while True:
        try:
            text = input(f"{BOLD}> {RESET}").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text in ("/quit", "/exit", "/q"):
            return 0
        if text == "/reset":
            agent.reset()
            print(f"{DIM}Conversation cleared.{RESET}")
            continue
        if text.startswith("/model"):
            name = text.removeprefix("/model").strip()
            if name in agent.providers:
                agent.default = name
                print(f"{DIM}Now using {name}.{RESET}")
            else:
                print(f"{DIM}Available models: {', '.join(agent.providers)}{RESET}")
            continue
        try:
            run_once(agent, text)
        except KeyboardInterrupt:
            print(f"\n{DIM}Interrupted.{RESET}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aurora", description="Aurora desktop assistant")
    parser.add_argument("request", nargs="*", help="What to do. Omit for interactive chat.")
    parser.add_argument("--model", choices=["deepseek", "claude"], help="Model to use first.")
    parser.add_argument("--tools", action="store_true", help="List available tools and exit.")
    parser.add_argument("--popup", action="store_true", help="Show/hide the GNOME popup.")
    parser.add_argument("--talk", action="store_true",
                        help="Push-to-talk: open the popup and listen without the wake word.")
    parser.add_argument("--background", action="store_true",
                        help="With --popup: start without showing the window (for autostart).")
    parser.add_argument("--install-desktop", nargs="?", const="<Primary><Alt>space", metavar="SHORTCUT",
                        help="Install the hotkey (default Ctrl+Alt+Space), launcher entry and autostart.")
    parser.add_argument("--uninstall-desktop", action="store_true", help="Remove the desktop integration.")
    parser.add_argument("--setup-voice", action="store_true", help="Download the voice models.")
    parser.add_argument("--listen", action="store_true", help="Voice mode in the terminal.")
    parser.add_argument("--mic-test", action="store_true", help="Record 6 s and show what each recognizer hears.")
    parser.add_argument("--record-samples", action="store_true",
                        help="Record a few known phrases (to compare speech models on your voice).")
    parser.add_argument("--install-extension", action="store_true",
                        help="Install Aurora's GNOME Shell extension (window control, screenshots, keys).")
    parser.add_argument("--uninstall-extension", action="store_true", help="Remove the GNOME extension.")
    parser.add_argument("--setup-spotify", action="store_true", help="Connect Spotify (Premium) for playback.")
    parser.add_argument("--setup-browser", action="store_true", help="Download Aurora's browser (Chromium).")
    args = parser.parse_args(argv)

    if args.install_extension or args.uninstall_extension:
        from aurora.gnome import shell
        print(shell.uninstall_extension() if args.uninstall_extension else shell.install_extension())
        return 0
    if args.setup_spotify:
        return setup_spotify()
    if args.setup_browser:
        import subprocess
        return subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"])

    if args.record_samples:
        return record_samples()

    if args.mic_test:
        return mic_test()

    if args.setup_voice:
        return setup_voice()

    from aurora.logsetup import setup_logging
    setup_logging()

    if args.popup or args.talk:
        from aurora.ui.popup import run_popup
        return run_popup(start_hidden=args.background, talk=args.talk)
    if args.install_desktop or args.uninstall_desktop:
        from aurora.ui import desktop
        print(desktop.uninstall() if args.uninstall_desktop else desktop.install(args.install_desktop))
        return 0

    if args.tools:
        for t in all_tools().values():
            flag = " [asks first]" if t.risk is Risk.CONFIRM else (" [may ask]" if t.confirm_if else "")
            print(f"{BOLD}{t.name}{RESET}{flag}: {t.description}")
        return 0

    config = load_config()
    try:
        agent = Agent(config, confirm_in_terminal, print_event, provider_override=args.model)
    except LLMError as e:
        print(f"{RED}{e}{RESET}\nConfig folder: {CONFIG_DIR}", file=sys.stderr)
        return 1

    if args.listen:
        return listen(agent, config)
    if args.request:
        return run_once(agent, " ".join(args.request))
    return repl(agent)


def setup_spotify() -> int:
    from aurora.config import set_config_value
    from aurora.integrations import spotify
    config = load_config()
    client_id = config.spotify_client_id
    if not client_id:
        print(f"""{BOLD}Connect Aurora to Spotify{RESET} (needs Spotify Premium)

1. Open {CYAN}https://developer.spotify.com/dashboard{RESET} and log in with your Spotify account.
2. Click {BOLD}Create app{RESET}. Any name and description (e.g. "Aurora").
   Redirect URI: {BOLD}{spotify.REDIRECT_URI}{RESET}   (click Add)
   Which API: tick {BOLD}Web API{RESET}. Accept the terms and Save.
3. Open the app's {BOLD}Settings{RESET} and copy the {BOLD}Client ID{RESET} (not the secret).
""")
        try:
            client_id = input("Client ID: ").strip()
        except EOFError:
            return 1
        if not (len(client_id) == 32 and client_id.isalnum()):
            print(f"{RED}That doesn't look like a Client ID (32 letters and digits).{RESET}")
            return 1
        set_config_value("spotify", "client_id", client_id)
    print("Opening the Spotify login in your browser… (approve access, then come back here)")
    try:
        print(spotify.login(client_id))
        devices = spotify.devices()
        names = ", ".join(d["name"] for d in devices) or "none right now (open open.spotify.com in Firefox)"
        print(f"Spotify players: {names}")
    except spotify.SpotifyError as e:
        print(f"{RED}{e}{RESET}")
        return 1
    print(f"{BOLD}Done.{RESET} Try: \"Hey Aurora, play Burna Boy\" (no restart needed).")
    return 0


def setup_voice() -> int:
    from aurora.voice import models
    from aurora.voice.listen import SpeechDetector, Transcriber
    config = load_config()
    print(models.piper_voice_path(config.piper_voice))
    SpeechDetector()
    for name in dict.fromkeys([config.wake_model, config.command_model]):
        print(f"Loading Whisper {name} (downloads on first use)…")
        Transcriber(name)
    print("Voice models ready.")
    return 0


def mic_test(seconds: float = 6.0) -> int:
    """Record from the mic and show what the voice pipeline makes of it."""
    import subprocess
    import time

    import numpy as np

    from aurora.voice.audio import FRAME_BYTES, rms
    from aurora.voice.listen import Segmenter, SpeechDetector, Transcriber, strip_wake_word, wake_word_position

    config = load_config()
    print("Loading models…")
    vad = SpeechDetector()
    wake = Transcriber(config.wake_model, beam_size=1)
    command = wake if config.command_model == config.wake_model else Transcriber(config.command_model)
    input(f"Press Enter, then say \"Hey Aurora, what's the time?\" ({seconds:.0f} s recording)…")
    proc = subprocess.Popen(["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", "-"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    data, end = b"", time.monotonic() + seconds
    while time.monotonic() < end:
        data += proc.stdout.read(FRAME_BYTES)
    proc.terminate()
    frames = [data[i:i + FRAME_BYTES] for i in range(0, len(data) - FRAME_BYTES + 1, FRAME_BYTES)]
    levels = np.array([rms(f) for f in frames])
    print(f"\nLevels: background {np.percentile(levels, 20):.0f}, loudest {levels.max():.0f} (clipping at 32767)")

    segmenter = Segmenter(vad)
    segments = [s for f in frames + [b"\x00" * FRAME_BYTES] * 12 if (s := segmenter.feed(f))]
    print(f"Speech segments found: {len(segments)}")
    for i, seg in enumerate(segments, 1):
        heard = wake.text(seg, prompt="Hey Aurora.", beam_size=1)
        woke = wake_word_position(heard) is not None
        print(f"  [{i}] wake check ({config.wake_model}, {wake.last_seconds:.1f}s): {heard!r} -> "
              f"{'WAKE' if woke else 'ignored'}")
        if woke:
            request = command.command(seg)
            print(f"      request ({config.command_model}, {command.last_seconds:.1f}s): {request!r}")
    path = _save_wav(data, f"mic-test-{time.strftime('%H%M%S')}.wav")
    print(f"Saved recording: {path}")
    return 0


SAMPLE_PHRASES = [
    "Hey Aurora, what's the time?",
    "Hey Aurora, open Firefox.",
    "Aurora, play some music by Burna Boy.",
    "Hey Aurora, open my Aurora project folder in VS Code.",
    "Hey Aurora, how much memory am I using right now?",
    "Aurora, find the PDF I downloaded yesterday.",
]


def _save_wav(pcm: bytes, name: str):
    import wave
    from aurora.config import STATE_DIR
    folder = STATE_DIR / "voice-samples"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm)
    return path


def record_samples(seconds: float = 5.0) -> int:
    """Record the user saying known phrases, to compare speech models on their voice."""
    import json
    import subprocess
    import time
    from aurora.voice.audio import FRAME_BYTES

    print("Say each phrase in your normal voice, at your normal speed. Don't adjust your accent.\n")
    refs = {}
    for i, phrase in enumerate(SAMPLE_PHRASES, 1):
        input(f"[{i}/{len(SAMPLE_PHRASES)}] Press Enter, then say:  {phrase}")
        proc = subprocess.Popen(["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", "-"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        data, end = b"", time.monotonic() + seconds
        while time.monotonic() < end:
            data += proc.stdout.read(FRAME_BYTES)
        proc.terminate()
        path = _save_wav(data, f"sample-{i}.wav")
        refs[path.name] = phrase
        print("   recorded.\n")
    (path.parent / "samples.json").write_text(json.dumps(refs, indent=2))
    print(f"Saved {len(refs)} samples in {path.parent}")
    return 0


class TerminalVoiceUI:
    def on_state(self, state: str, detail: str = "") -> None:
        labels = {"idle": "say \"Hey Aurora\"", "listening": "listening…", "transcribing": "transcribing…",
                  "confirm": "say yes or no"}
        if state in labels or detail:
            print(f"{DIM}  [{detail or labels[state]}]{RESET}", flush=True)

    def on_heard(self, text: str) -> None:
        print(f"{BOLD}> {text}{RESET}", flush=True)


def listen(agent: Agent, config) -> int:
    from aurora.voice.assistant import VoiceAssistant

    def handle(text: str) -> str | None:
        try:
            reply = agent.ask(text)
        except LLMError as e:
            print(f"{RED}{e}{RESET}")
            return "Sorry, I couldn't reach the model."
        print(f"{CYAN}{reply}{RESET}", flush=True)
        return reply

    voice = VoiceAssistant(TerminalVoiceUI(), handle, wake_model=config.wake_model,
                           command_model=config.command_model, piper_voice=config.piper_voice,
                           vocabulary=config.vocabulary,
                           speak_replies=config.speak_replies)
    # Confirmations: terminal prompt (voice yes/no works in the popup).
    voice.start()
    try:
        voice._thread.join()
    except KeyboardInterrupt:
        voice.stop()
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
