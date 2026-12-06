"""The voice loop: speech segment → wake check → transcribe request → handle → speak.

UI-agnostic: the popup (or the terminal) passes callbacks. Everything here runs on
one background thread, including the handler, so a confirmation asked during a
voice request can listen for "yes" / "no" on the same microphone.

Two ways in:
  - wake word: "Hey Aurora, open Firefox" in one go, or "Hey Aurora" … (chime) … request
  - push-to-talk: listen_now() (bound to a shortcut) skips the wake word entirely
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Callable, Protocol

from aurora.voice import models
from aurora.voice.audio import FrameSource, Microphone, Speaker, chime
from aurora.voice.listen import (Segmenter, SpeechDetector, Transcriber, might_be_wake, parse_yes_no,
                                 record_utterance, strip_wake_word, wake_word_position)

log = logging.getLogger("aurora.voice")

CHIME_RATE = 22050


class VoiceUI(Protocol):
    def on_state(self, state: str, detail: str = "") -> None: ...
    def on_heard(self, text: str) -> None: ...


class Answer(Protocol):
    """A pending yes/no that the UI may answer first (e.g. a button)."""
    def is_set(self) -> bool: ...


class VoiceAssistant:
    def __init__(self, ui: VoiceUI, handler: Callable[[str], str | None], *,
                 wake_model: str = "base.en", command_model: str = "small.en",
                 piper_voice: str = "en_US-amy-medium", speak_replies: bool = True,
                 vocabulary: list[str] | None = None, source: FrameSource | None = None):
        self.ui = ui
        self.handler = handler
        self.wake_model_name = wake_model
        self.command_model_name = command_model
        self.piper_voice = piper_voice
        self.vocabulary = vocabulary or []
        self.speak_replies = speak_replies
        self.source = source
        self.speaker = Speaker()
        self.enabled = True
        self.in_request = False
        self.ready = threading.Event()
        self._stop = threading.Event()
        self._talk_now = threading.Event()
        self._thread: threading.Thread | None = None

    # ----- lifecycle -----

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="voice")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.speaker.stop()
        if self.source:
            self.source.close()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            self.speaker.stop()
        self.ui.on_state("idle" if enabled else "off")

    def listen_now(self) -> None:
        """Push-to-talk: skip the wake word and listen for a request right away."""
        self._talk_now.set()

    def _load(self) -> None:
        progress = lambda msg: self.ui.on_state("loading", msg)  # noqa: E731
        progress("Loading speech detection…")
        self.vad = SpeechDetector()
        progress(f"Loading speech recognition ({self.command_model_name})…")
        self.command_stt = Transcriber(self.command_model_name, beam_size=5)
        self.command_stt.vocabulary = self.vocabulary
        self.wake_stt = (self.command_stt if self.wake_model_name == self.command_model_name
                         else Transcriber(self.wake_model_name, beam_size=1))
        progress("Loading voice…")
        from aurora.voice.tts import Voice
        self.tts = Voice(models.piper_voice_path(self.piper_voice, progress))
        if self.source is None:
            self.source = Microphone()
        self.segmenter = Segmenter(self.vad)

    def _run(self) -> None:
        try:
            self._load()
        except Exception as e:
            log.exception("voice failed to start")
            self.ui.on_state("error", f"Voice failed to start: {type(e).__name__}: {e}")
            return
        self.ready.set()
        log.info("voice ready (wake model %s, command model %s)", self.wake_model_name, self.command_model_name)
        self.ui.on_state("idle" if self.enabled else "off")
        for frame in self.source.frames():
            if self._stop.is_set():
                break
            if self._talk_now.is_set():
                self._talk_now.clear()
                self._interaction(self._listen_after_chime)
                continue
            if not self.enabled:
                continue
            segment = self.segmenter.feed(frame)
            if segment:
                self._interaction(lambda: self._check_segment(segment))
        self.ui.on_state("off")

    def _interaction(self, get_request: Callable[[], str | None]) -> None:
        """Run one exchange; always return to a clean listening state afterwards."""
        try:
            request = get_request()
            if request:
                self._handle(request)
        except Exception as e:
            log.exception("voice interaction failed")
            self.ui.on_state("error", f"{type(e).__name__}: {e}")
        self.source.clear()
        self.segmenter.reset()
        self.vad.reset()
        if not self.speaker.playing:
            self.ui.on_state("idle")

    # ----- getting the request -----

    def _check_segment(self, segment: bytes) -> str | None:
        """Does this speech start with the wake word? If so, return the request in it
        (or listen for one if it was just "Hey Aurora")."""
        heard = self.wake_stt.text(segment, prompt="Hey Aurora.", beam_size=1)
        if (wake_word_position(heard) is None and might_be_wake(heard)
                and self.wake_stt is not self.command_stt):
            # The fast model often mangles the name; let the accurate one take a look.
            first = heard
            heard = self.command_stt.text(segment, prompt="Hey Aurora.", beam_size=1)
            log.debug("second look: %r -> %r", first, heard)
        if wake_word_position(heard) is None:
            log.debug("ignored speech: %r", heard)
            return None
        self.speaker.stop()  # barge-in: talking over Aurora interrupts it
        log.info("wake word in %r (%.2fs)", heard, self.wake_stt.last_seconds)
        rest = strip_wake_word(heard)
        if len(rest.split()) < 2:  # just "Hey Aurora" (maybe a stray word): ask for the request
            return self._listen_after_chime()
        self.ui.on_state("transcribing")
        request = self.command_stt.command(segment)
        log.info("request %r (%.2fs)", request, self.command_stt.last_seconds)
        return request or None

    def _listen_after_chime(self) -> str | None:
        self.speaker.stop()
        self.ui.on_state("listening")
        self.speaker.play(chime("start"), CHIME_RATE)
        self.source.clear()  # don't record the chime or stale audio
        self.vad.reset()
        pcm = record_utterance(self.source.frames(), self.vad, should_stop=self._stop.is_set)
        if not pcm:
            log.info("no speech after the chime")
            self.speaker.play(chime("error"), CHIME_RATE, wait=False)
            self.ui.on_state("idle", "Didn't hear anything.")
            return None
        self.ui.on_state("transcribing")
        request = self.command_stt.command(pcm)
        log.info("request %r (%.1fs audio, %.2fs)", request, len(pcm) / 32000, self.command_stt.last_seconds)
        if not request:
            self.speaker.play(chime("error"), CHIME_RATE, wait=False)
            self.ui.on_state("idle", "Couldn't make that out.")
        return request or None

    def _handle(self, request: str) -> None:
        self.ui.on_heard(request)
        self.ui.on_state("working")
        self.in_request = True
        try:
            reply = self.handler(request)
        finally:
            self.in_request = False
        if reply and self.speak_replies:
            self.say(reply, wait=False)

    # ----- speaking -----

    def say(self, text: str, wait: bool = True) -> None:
        spoken = speakable(text)
        if not spoken:
            return

        def run():
            self.ui.on_state("speaking")
            pcm, rate = self.tts.synthesize(spoken)
            self.speaker.play(pcm, rate)
            if not self.in_request:
                self.ui.on_state("idle")

        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True, name="tts").start()

    # ----- confirmation by voice (called on the voice thread, inside handler) -----

    def ask_yes_no(self, question: str, answered: Answer, timeout: float = 10.0) -> bool | None:
        """Speak the question, then listen for yes/no. None if no clear answer (or a
        button answered first)."""
        self.say(question, wait=True)
        if answered.is_set():
            return None
        self.source.clear()
        self.vad.reset()
        self.ui.on_state("confirm", "Say yes or no")
        pcm = record_utterance(self.source.frames(), self.vad, start_timeout=timeout,
                               should_stop=lambda: answered.is_set() or self._stop.is_set())
        if not pcm:
            return None
        heard = self.wake_stt.text(pcm, prompt="Yes. No.", beam_size=1)
        answer = parse_yes_no(heard)
        log.info("confirmation heard %r -> %s", heard, answer)
        return answer


_URL = re.compile(r"https?://\S+")
_MARKDOWN = re.compile(r"[*_`#>|]+")


def speakable(text: str, limit: int = 450) -> str:
    """Make a reply pleasant to hear: no markdown or URLs, paths shortened, length capped."""
    text = _URL.sub("a link", text)
    text = _MARKDOWN.sub("", text)
    text = re.sub(r"(/home/\w+|~)(/[\w.\- ]+)*/([\w.\- ]+)", r"\3", text)  # /home/x/a/b → b
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        cut = text[:limit]
        text = cut[: cut.rfind(". ") + 1] if ". " in cut else cut + "…"
    return text
