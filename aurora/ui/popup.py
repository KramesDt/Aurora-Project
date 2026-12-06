"""GNOME popup: a Spotlight-style window for talking to Aurora, by typing or by voice.

Single instance: Gtk.Application registers `dev.aurora.Assistant` on D-Bus. Running
`aurora --popup` again just tells the running instance to toggle its window, so the
hotkey is instant after the first launch.

Threads: typed requests run on a short-lived worker thread; voice requests run on
the voice thread. Only one request runs at a time (request_lock). All UI changes go
through GLib.idle_add.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

APP_ID = "dev.aurora.Assistant"

CSS = b"""
.aurora-entry { font-size: 1.35em; padding: 10px 6px; }
.aurora-entry, .aurora-entry:focus-within { background: none; box-shadow: none; outline: none; }
.aurora-msgs { padding: 4px 18px 10px 18px; }
.aurora-user { font-weight: bold; margin-top: 12px; }
.aurora-reply { margin-top: 4px; }
.aurora-tool { font-family: monospace; font-size: 0.85em; opacity: 0.6; margin-top: 2px; }
.aurora-error { color: @error_color; margin-top: 4px; }
.aurora-confirm { padding: 12px; margin: 10px 0 4px 0; border-radius: 12px;
                  background: alpha(@warning_color, 0.12); }
.aurora-command { font-family: monospace; }
.aurora-footer { font-size: 0.8em; opacity: 0.55; padding: 6px 18px 10px 18px; }
.aurora-mic-active { color: @accent_color; }
"""

VOICE_STATUS = {
    "loading": "voice loading…",
    "idle": "say “Hey Aurora” or press Ctrl+Alt+V",
    "listening": "listening…",
    "transcribing": "transcribing…",
    "working": "working…",
    "speaking": "speaking…",
    "confirm": "say yes or no",
    "off": "voice off",
    "error": "voice unavailable",
}


def ui(fn: Callable, *args) -> None:
    """Run fn(*args) on the GTK main thread."""
    GLib.idle_add(lambda: (fn(*args), False)[1])


class AuroraWindow(Adw.ApplicationWindow):
    def __init__(self, app: "AuroraApp"):
        super().__init__(application=app, title="Aurora")
        self.app = app
        self.set_default_size(680, -1)
        self.set_resizable(False)
        self.busy = False
        self.voice_state = "off"
        self.voice_detail = ""

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(root)

        top = Gtk.Box(spacing=8, margin_start=14, margin_end=14, margin_top=8)
        self.icon = Gtk.Image.new_from_icon_name("weather-clear-night-symbolic")
        self.icon.set_pixel_size(22)
        self.entry = Gtk.Entry(placeholder_text="Ask Aurora…", hexpand=True)
        self.entry.add_css_class("aurora-entry")
        self.entry.add_css_class("flat")
        self.entry.connect("activate", self.on_submit)
        self.spinner = Gtk.Spinner()
        top.append(self.icon)
        top.append(self.entry)
        top.append(self.spinner)
        root.append(top)

        self.msgs = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.msgs.add_css_class("aurora-msgs")
        self.scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                           propagate_natural_height=True, max_content_height=440)
        self.scroller.set_child(self.msgs)
        self.separator = Gtk.Separator()
        self.separator.set_visible(False)
        root.append(self.separator)
        root.append(self.scroller)

        self.footer = Gtk.Label(xalign=0)
        self.footer.add_css_class("aurora-footer")
        root.append(self.footer)
        self.update_footer()

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)

    # ----- display helpers (main thread only) -----

    def update_footer(self) -> None:
        model = self.app.agent.default if self.app.agent else "not connected"
        voice = VOICE_STATUS.get(self.voice_state, self.voice_state)
        if self.voice_detail and self.voice_state in ("loading", "error"):
            voice = self.voice_detail
        self.footer.set_text(f"Enter to send · Esc to hide · Ctrl+L new chat · {model} · 🎙 {voice}")

    def set_voice_state(self, state: str, detail: str = "") -> None:
        self.voice_state, self.voice_detail = state, detail
        active = state in ("listening", "confirm")
        if active:
            self.icon.set_from_icon_name("audio-input-microphone-symbolic")
            self.icon.add_css_class("aurora-mic-active")
        else:
            self.icon.set_from_icon_name("weather-clear-night-symbolic")
            self.icon.remove_css_class("aurora-mic-active")
        placeholder = {"listening": "Listening…", "transcribing": "Transcribing…",
                       "working": "Working…", "confirm": "Say yes or no…"}.get(state)
        if placeholder:
            self.entry.set_placeholder_text(placeholder)
        elif not self.busy:
            self.entry.set_placeholder_text("Ask Aurora…")
        if detail and state == "idle":  # e.g. "Didn't hear anything."
            self.add_label(detail, "aurora-tool")
        if state == "error" and detail:
            self.add_label(detail, "aurora-error")
        self.update_footer()

    def add_label(self, text: str, css: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0, wrap=True, selectable=True)
        label.set_wrap_mode(2)  # Pango.WrapMode.WORD_CHAR
        label.add_css_class(css)
        self.msgs.append(label)
        self.separator.set_visible(True)
        self.scroll_to_end()
        return label

    def scroll_to_end(self) -> None:
        def go():
            adj = self.scroller.get_vadjustment()
            adj.set_value(adj.get_upper())
            return False
        GLib.timeout_add(30, go)

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.spinner.set_spinning(busy)
        # Read-only rather than insensitive: disabling a focused entry upsets GTK's focus tracking.
        self.entry.set_editable(not busy)
        self.entry.set_placeholder_text("Working…" if busy else "Ask Aurora…")
        if not busy:
            self.entry.grab_focus()

    def show_up(self) -> None:
        self.present()
        self.entry.grab_focus()

    def clear(self) -> None:
        child = self.msgs.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.msgs.remove(child)
            child = nxt
        self.separator.set_visible(False)
        if self.app.agent:
            self.app.agent.reset()

    # ----- events -----

    def on_key(self, _ctrl, keyval, _code, state) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.app.voice:
                self.app.voice.speaker.stop()
            self.set_visible(False)
            return True
        if keyval in (Gdk.KEY_l, Gdk.KEY_L) and state & Gdk.ModifierType.CONTROL_MASK:
            if not self.busy:
                self.clear()
            return True
        return False

    def on_submit(self, _entry) -> None:
        text = self.entry.get_text().strip()
        if not text or self.busy:
            return
        self.entry.set_text("")
        if text.startswith("/"):
            self.run_command(text)
            return
        self.add_label(text, "aurora-user")
        if not self.app.agent:
            self.add_label(self.app.agent_error or "Aurora isn't connected.", "aurora-error")
            return
        threading.Thread(target=self.app.typed_request, args=(text,), daemon=True).start()

    def run_command(self, text: str) -> None:
        cmd, _, arg = text.partition(" ")
        arg = arg.strip()
        if cmd == "/model":
            if self.app.agent and arg in self.app.agent.providers:
                self.app.agent.default = arg
                self.update_footer()
            else:
                available = ", ".join(self.app.agent.providers) if self.app.agent else "none"
                self.add_label(f"Available models: {available}", "aurora-tool")
        elif cmd == "/voice":
            if not self.app.voice:
                self.add_label("Voice isn't running.", "aurora-tool")
            elif arg in ("on", "off"):
                self.app.voice.set_enabled(arg == "on")
            else:
                self.add_label("Use /voice on or /voice off.", "aurora-tool")
        else:
            self.add_label("Commands: /model <name>, /voice on|off", "aurora-tool")

    # ----- confirmation card -----

    def ask_confirmation(self, title: str, detail: str, reason: str, reply: "_Reply") -> None:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("aurora-confirm")
        head = Gtk.Label(label=title, xalign=0)
        head.add_css_class("heading")
        cmd = Gtk.Label(label=detail, xalign=0, wrap=True, selectable=True)
        cmd.add_css_class("aurora-command")
        card.append(head)
        card.append(cmd)
        if reason:
            why = Gtk.Label(label=reason, xalign=0, wrap=True)
            why.add_css_class("dim-label")
            card.append(why)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        deny = Gtk.Button(label="Deny")
        allow = Gtk.Button(label="Allow")
        allow.add_css_class("suggested-action")
        buttons.append(deny)
        buttons.append(allow)
        card.append(buttons)

        def settle(approved: bool, how: str = "") -> None:
            if reply.is_set():
                return
            card.remove(buttons)
            result = Gtk.Label(label=("Allowed" if approved else "Denied") + how, xalign=0)
            result.add_css_class("dim-label")
            card.append(result)
            reply.set(approved)

        deny.connect("clicked", lambda _b: settle(False))
        allow.connect("clicked", lambda _b: settle(True))
        reply.settle = settle  # lets a spoken yes/no update the card too
        self.msgs.append(card)
        self.separator.set_visible(True)
        self.present()
        deny.grab_focus()  # Enter on a stray keypress shouldn't approve anything
        self.scroll_to_end()


class _Reply:
    """A one-shot answer passed from the UI thread back to a worker thread."""

    def __init__(self):
        self._event = threading.Event()
        self.value = False
        self.settle: Callable[[bool, str], None] | None = None

    def set(self, value: bool) -> None:
        self.value = value
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self) -> bool:
        self._event.wait()
        return self.value


class AuroraApp(Adw.Application):
    def __init__(self, start_hidden: bool = False):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window: AuroraWindow | None = None
        self.agent = None
        self.agent_error: str | None = None
        self.config = None
        self.voice = None
        self.start_hidden = start_hidden
        self.request_lock = threading.Lock()

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self.hold()  # keep running while the window is hidden
        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.window = AuroraWindow(self)
        talk = Gio.SimpleAction.new("talk", None)
        talk.connect("activate", self.on_talk)
        self.add_action(talk)
        self.connect_agent()
        self.window.update_footer()
        if self.agent and self.config.voice_enabled:
            self.start_voice()

    def connect_agent(self) -> None:
        from aurora.config import load_config
        from aurora.core.agent import Agent
        from aurora.core.llm.base import LLMError
        self.config = load_config()
        try:
            self.agent = Agent(self.config, self.confirm_from_worker, self.event_from_worker)
        except LLMError as e:
            self.agent_error = str(e)

    def start_voice(self) -> None:
        try:
            from aurora.voice.assistant import VoiceAssistant
        except ImportError as e:
            self.window.set_voice_state("error", f"Voice packages missing ({e.name}). See README.")
            return
        self.voice = VoiceAssistant(
            self, self.voice_request,
            wake_model=self.config.wake_model, command_model=self.config.command_model,
            vocabulary=self.config.vocabulary,
            piper_voice=self.config.piper_voice, speak_replies=self.config.speak_replies)
        self.voice.start()

    def do_activate(self) -> None:
        if self.start_hidden:
            self.start_hidden = False
            return
        # Toggle: hide if it's showing and focused, otherwise bring it up.
        if self.window.get_visible() and self.window.is_active():
            self.window.set_visible(False)
        else:
            self.window.show_up()

    def on_talk(self, *_args) -> None:
        """Push-to-talk shortcut: listen for a request without the wake word."""
        if self.start_hidden:
            self.start_hidden = False
        if self.voice and self.voice.ready.is_set():
            self.window.present()
            self.voice.listen_now()
        else:
            self.window.show_up()
            self.window.add_label("Voice isn't ready yet.", "aurora-tool")

    # ----- VoiceUI callbacks (voice thread) -----

    def on_state(self, state: str, detail: str = "") -> None:
        if state == "listening":
            ui(self.window.present)
        ui(self.window.set_voice_state, state, detail)

    def on_heard(self, text: str) -> None:
        ui(self.window.add_label, text, "aurora-user")

    # ----- requests -----

    def _ask(self, text: str) -> tuple[str, str]:
        from aurora.core.llm.base import LLMError
        try:
            return self.agent.ask(text), "aurora-reply"
        except LLMError as e:
            return str(e), "aurora-error"
        except Exception as e:  # never leave the UI stuck in "busy"
            return f"Something went wrong: {type(e).__name__}: {e}", "aurora-error"

    def typed_request(self, text: str) -> None:
        if not self.request_lock.acquire(blocking=False):
            ui(self.window.add_label, "Still working on the last request.", "aurora-tool")
            return
        try:
            ui(self.window.set_busy, True)
            reply, css = self._ask(text)
            ui(self._finish, reply, css)
        finally:
            self.request_lock.release()
        if self.voice and self.config.speak_typed_replies and css == "aurora-reply":
            self.voice.say(reply, wait=False)

    def voice_request(self, text: str) -> str | None:
        """Called on the voice thread with the transcribed request; returns text to speak."""
        if not self.agent:
            ui(self.window.add_label, self.agent_error or "Aurora isn't connected.", "aurora-error")
            return "I'm not connected to a model yet."
        if not self.request_lock.acquire(blocking=False):
            return "I'm still working on your last request."
        try:
            ui(self.window.set_busy, True)
            reply, css = self._ask(text)
            ui(self._finish, reply, css)
        finally:
            self.request_lock.release()
        return reply if css == "aurora-reply" else "Sorry, something went wrong. The details are on screen."

    def _finish(self, reply: str, css: str) -> None:
        self.window.add_label(reply, css)
        self.window.set_busy(False)
        self.window.update_footer()

    # ----- agent callbacks (worker or voice thread) -----

    def event_from_worker(self, event: str, data: dict[str, Any]) -> None:
        if event == "tool_start":
            args = ", ".join(f"{k}={v!r}" for k, v in data["args"].items())
            text, css = f"→ {data['name']}({args})", "aurora-tool"
        elif event == "tool_end" and data["error"]:
            text, css = f"✗ {data['output'][:200]}", "aurora-tool"
        elif event == "escalate":
            text, css = f"↑ switching to {data['to']}", "aurora-tool"
        else:
            return
        ui(self.window.add_label, text, css)

    def confirm_from_worker(self, tool, args: dict[str, Any]) -> bool:
        reply = _Reply()
        if tool.name == "run_command":
            title, detail, reason = "Run this command?", args.get("command", ""), args.get("reason", "")
            question = "I need your OK to run a command. It's on screen. Should I go ahead?"
        else:
            what = tool.describe(args)
            title, detail, reason = f"{what}?", json.dumps(args, ensure_ascii=False), ""
            question = f"I need your OK: {what}. Should I go ahead?"
        ui(self.window.ask_confirmation, title, detail, reason, reply)

        voice = self.voice
        if voice and voice.in_request and threading.current_thread().name == "voice":
            heard = voice.ask_yes_no(question, reply)
            if heard is not None:
                ui(lambda: reply.settle and reply.settle(heard, " (by voice)"))
            ui(self.window.set_voice_state, "working")
        return reply.wait()


def run_popup(start_hidden: bool = False, talk: bool = False) -> int:
    app = AuroraApp(start_hidden=start_hidden)
    if talk:
        app.register(None)
        if app.get_is_remote():  # forward to the running instance and exit
            app.activate_action("talk", None)
            return 0
        GLib.timeout_add_seconds(1, lambda: (app.activate_action("talk", None), False)[1])
    # Don't let GApplication parse our argv (it would reject our flags).
    return app.run([os.environ.get("_", "aurora")])
