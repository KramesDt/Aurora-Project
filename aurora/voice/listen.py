"""Hearing: speech detection (Silero VAD), utterance recording, wake word and yes/no
matching, and speech-to-text (faster-whisper).

Wake word design (chosen by measuring on the user's own voice):
  Vosk's small model couldn't recognise "Aurora" in the user's accent at all, so the
  wake word is found in text instead. Silero VAD cuts the audio into speech segments;
  each segment gets a quick Whisper pass ("wake model", with a "Hey Aurora." prompt),
  and only a segment that *starts* with something that sounds like "Aurora" wakes the
  assistant. The request is then transcribed again with the more accurate
  "command model".
"""

from __future__ import annotations

import difflib
import re
import time
from typing import Callable, Iterator

from aurora.voice.audio import FRAME_MS, to_float


# ---------- speech detection ----------

class SpeechDetector:
    """Silero VAD (bundled with faster-whisper): robust to fan noise, unlike plain energy.

    The bundled model call is stateless, so each frame we score a rolling ~0.5 s window
    and take the newest ~96 ms. About 1 ms per frame.
    """

    WINDOW = 8192  # 16 Silero windows of 512 samples

    def __init__(self, threshold: float = 0.5):
        import numpy as np
        from faster_whisper.vad import get_vad_model
        self._np = np
        self._model = get_vad_model()
        self.threshold = threshold
        self.reset()

    def reset(self) -> None:
        self._window = self._np.zeros(self.WINDOW, dtype=self._np.float32)

    def __call__(self, frame: bytes) -> bool:
        x = to_float(frame)
        self._window = self._np.concatenate([self._window[x.size:], x])
        prob = float(self._model(self._window).reshape(-1)[-3:].max())
        return prob >= self.threshold


class Segmenter:
    """Turns a stream of frames into speech segments (start of speech → pause).

    feed() returns a finished segment's PCM, or None. Keeps a little audio from before
    speech starts so the first syllable ("Hey") isn't clipped.
    """

    def __init__(self, is_speech: Callable[[bytes], bool], *, pre_roll: float = 0.4,
                 end_silence: float = 0.7, min_speech: float = 0.3, max_seconds: float = 12.0):
        self.is_speech = is_speech
        self.pre_roll = int(pre_roll * 1000 / FRAME_MS)
        self.end_silence = int(end_silence * 1000 / FRAME_MS)
        self.min_speech = int(min_speech * 1000 / FRAME_MS)
        self.max_frames = int(max_seconds * 1000 / FRAME_MS)
        self.reset()

    def reset(self) -> None:
        self._history: list[bytes] = []
        self._segment: list[bytes] = []
        self._speech_frames = 0
        self._quiet = 0

    def feed(self, frame: bytes) -> bytes | None:
        speech = self.is_speech(frame)
        if not self._segment:
            self._history = (self._history + [frame])[-self.pre_roll:]
            if speech:
                self._segment = list(self._history)
                self._speech_frames, self._quiet = 1, 0
            return None
        self._segment.append(frame)
        if speech:
            self._speech_frames += 1
            self._quiet = 0
        else:
            self._quiet += 1
        too_long = len(self._segment) >= self.max_frames
        if self._quiet >= self.end_silence or too_long:
            done = self._segment if self._speech_frames >= self.min_speech else None
            self._segment, self._history = [], []
            return b"".join(done) if done else None
        return None


def record_utterance(frames: Iterator[bytes], is_speech: Callable[[bytes], bool], *,
                     start_timeout: float = 5.0, end_silence: float = 0.9, max_seconds: float = 15.0,
                     grace: float = 0.3, min_speech: float = 0.16,
                     should_stop: Callable[[], bool] = lambda: False) -> bytes:
    """Record one utterance after a prompt (chime, question). Returns int16 PCM, or b''.

    The first `grace` seconds are skipped (the chime or the tail of "Aurora"); speech only
    counts after `min_speech` seconds of it; a burst shorter than 0.5 s followed by a
    pause is discarded as a fragment and recording keeps waiting.
    """
    audio: list[bytes] = []
    speaking = False
    loud_ms = quiet_ms = elapsed_ms = 0
    speech_start_ms = speech_ms = 0

    for frame in frames:
        if should_stop():
            return b""
        elapsed_ms += FRAME_MS
        if elapsed_ms <= grace * 1000:
            continue
        audio.append(frame)
        loud = is_speech(frame)
        if not speaking:
            loud_ms = loud_ms + FRAME_MS if loud else 0
            if loud_ms >= min_speech * 1000:
                speaking = True
                speech_start_ms, speech_ms = elapsed_ms - loud_ms, loud_ms
                audio = audio[-int((min_speech * 1000 + 240) / FRAME_MS):]
            elif elapsed_ms >= start_timeout * 1000:
                return b""
            continue
        if loud:
            quiet_ms = 0
            speech_ms = elapsed_ms - speech_start_ms
        else:
            quiet_ms += FRAME_MS
            if quiet_ms >= end_silence * 1000:
                if speech_ms >= 500:
                    break
                speaking, loud_ms, quiet_ms, audio = False, 0, 0, []
                continue
        if elapsed_ms >= max_seconds * 1000:
            break
    return b"".join(audio) if speaking else b""


# ---------- Whisper ----------

COMMAND_PROMPT = ("Hey Aurora, open Firefox. Play music on Spotify. Open the folder in VS Code. "
                  "Search for the PDF. What's the volume?")


class Transcriber:
    def __init__(self, model_size: str = "small.en", threads: int = 4, beam_size: int = 5):
        from faster_whisper import WhisperModel
        self.model_size = model_size
        self.model = WhisperModel(model_size, device="cpu", compute_type="int8", cpu_threads=threads)
        self.english_only = model_size.endswith(".en")
        self.beam_size = beam_size
        self.last_seconds = 0.0
        self.vocabulary: list[str] = []  # names Whisper should spell right (artists, projects…)

    def text(self, pcm: bytes, prompt: str | None = None, beam_size: int | None = None) -> str:
        """Raw transcript (no cleanup)."""
        start = time.monotonic()
        segments, _info = self.model.transcribe(
            to_float(pcm), language="en" if self.english_only else None,
            beam_size=beam_size or self.beam_size, vad_filter=False,
            condition_on_previous_text=False, initial_prompt=prompt)
        text = " ".join(s.text.strip() for s in segments).strip()
        self.last_seconds = time.monotonic() - start
        return text

    def command(self, pcm: bytes) -> str:
        """Transcribe a request, minus any leading wake phrase and noise-only output."""
        prompt = COMMAND_PROMPT + (" " + ", ".join(self.vocabulary) + "." if self.vocabulary else "")
        return strip_wake_word(self.text(pcm, prompt))


# ---------- matching ----------

_HALLUCINATIONS = {"", "you", "thank you.", "thanks for watching!", "thank you for watching.", "bye.", "."}
# Words that may come before the wake word: greetings and how Whisper hears them.
_LEADING = {"hey", "hi", "hay", "he", "a", "okay", "ok", "oh", "yeah", "yo", "here", "so", "um", "uh", "and",
            "you", "ya"}
# Mishearings seen on the user's voice that fuzzy matching alone misses.
_KNOWN_MISHEARINGS = {"era", "eora", "ora", "rora", "aroura", "arura", "orura", "eeyore", "aior", "aora"}


def _letters(word: str) -> str:
    return re.sub(r"[^a-z]", "", word.lower())


def _sounds_like_aurora(word: str) -> bool:
    w = _letters(word)
    if len(w) < 3:
        return False
    if w in _KNOWN_MISHEARINGS:
        return True
    return difflib.SequenceMatcher(None, w, "aurora").ratio() >= 0.6


def wake_word_position(text: str, max_leading: int = 2) -> int | None:
    """If `text` starts with the wake word, return the word index just after it, else None.

    Only greetings/fillers ("hey", "yeah", …) may come before it, at most `max_leading`
    of them, so "In that era, people…" doesn't count. Also matches a name split in two
    ("a rora", "E-O-R-A").
    """
    words = text.split()
    for i in range(min(max_leading + 1, len(words))):
        if _sounds_like_aurora(words[i]):
            return i + 1
        if i + 1 < len(words) and _sounds_like_aurora(words[i] + words[i + 1]):
            return i + 2
        if _letters(words[i]) not in _LEADING:
            return None
    return None


def might_be_wake(text: str) -> bool:
    """Starts like a greeting ("Hey…", "Here you…") — worth a second look by a better model."""
    words = text.split()
    return bool(words) and _letters(words[0]) in _LEADING


def strip_wake_word(text: str) -> str:
    if text.strip().lower() in _HALLUCINATIONS:
        return ""
    pos = wake_word_position(text)
    if pos is not None:
        text = " ".join(text.split()[pos:]).lstrip(" ,.!?-")
        text = text[:1].upper() + text[1:]
    return "" if text.strip().lower() in _HALLUCINATIONS else text


_YES = {"yes", "yeah", "yep", "yup", "sure", "allow", "okay", "ok", "go", "proceed", "correct", "confirm"}
_NO = {"no", "nope", "nah", "deny", "cancel", "stop", "don't", "dont", "negative"}


def parse_yes_no(text: str) -> bool | None:
    words = [w.strip(".,!?").lower() for w in text.split()]
    if any(w in _NO for w in words):
        return False
    if any(w in _YES for w in words):
        return True
    return None
