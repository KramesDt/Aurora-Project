"""Microphone input and speaker output through PipeWire's pw-record / pw-play."""

from __future__ import annotations

import collections
import subprocess
import threading
import wave
from typing import Iterator

import numpy as np

RATE = 16000            # what Vosk and Whisper expect
FRAME_MS = 80
FRAME_SAMPLES = RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2  # int16 mono


class FrameSource:
    """Anything that yields 80 ms int16 mono frames at 16 kHz."""

    def frames(self) -> Iterator[bytes]:
        raise NotImplementedError

    def clear(self) -> None:
        """Drop audio buffered while nobody was listening."""

    def close(self) -> None:
        pass


class Microphone(FrameSource):
    """Reads the default PipeWire source on a background thread.

    Continuous reading keeps pw-record from stalling while the assistant is busy;
    stale audio is dropped with clear().
    """

    def __init__(self, max_buffer_seconds: float = 3.0):
        self._proc = subprocess.Popen(
            ["pw-record", "--rate", str(RATE), "--channels", "1", "--format", "s16", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        self._buf: collections.deque[bytes] = collections.deque(
            maxlen=int(max_buffer_seconds * 1000 / FRAME_MS))
        self._cond = threading.Condition()
        self._closed = False
        threading.Thread(target=self._reader, daemon=True, name="mic-reader").start()

    def _reader(self) -> None:
        pending = b""
        stream = self._proc.stdout
        while not self._closed:
            chunk = stream.read(FRAME_BYTES)
            if not chunk:
                break
            pending += chunk
            while len(pending) >= FRAME_BYTES:
                frame, pending = pending[:FRAME_BYTES], pending[FRAME_BYTES:]
                with self._cond:
                    self._buf.append(frame)
                    self._cond.notify()
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def frames(self) -> Iterator[bytes]:
        while True:
            with self._cond:
                while not self._buf and not self._closed:
                    self._cond.wait()
                if not self._buf:
                    return
                frame = self._buf.popleft()
            yield frame

    def clear(self) -> None:
        with self._cond:
            self._buf.clear()

    def close(self) -> None:
        self._closed = True
        self._proc.terminate()


class WavSource(FrameSource):
    """Frames from a 16 kHz mono WAV file, followed by silence. For tests."""

    def __init__(self, path: str, trailing_silence_s: float = 3.0):
        with wave.open(path, "rb") as w:
            assert w.getframerate() == RATE and w.getnchannels() == 1 and w.getsampwidth() == 2
            data = w.readframes(w.getnframes())
        data += b"\x00\x00" * int(RATE * trailing_silence_s)
        frames = [data[i:i + FRAME_BYTES] for i in range(0, len(data) - FRAME_BYTES + 1, FRAME_BYTES)]
        self._iter = iter(frames)  # one shared stream, like a live microphone

    def frames(self) -> Iterator[bytes]:
        yield from self._iter


def to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def rms(frame: bytes) -> float:
    samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0


class Speaker:
    """Plays int16 mono PCM. One sound at a time; stop() cuts it off."""

    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def play(self, pcm: bytes, rate: int, wait: bool = True) -> None:
        self.stop()
        with self._lock:
            self._proc = subprocess.Popen(
                ["pw-play", "--rate", str(rate), "--channels", "1", "--format", "s16", "-"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            proc = self._proc
        try:
            proc.stdin.write(pcm)
            proc.stdin.close()
        except (BrokenPipeError, ValueError):
            return  # stopped while writing
        if wait:
            proc.wait()

    def stop(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.kill()
            self._proc = None

    @property
    def playing(self) -> bool:
        with self._lock:
            return bool(self._proc and self._proc.poll() is None)


def chime(kind: str = "start", rate: int = 22050) -> bytes:
    """Short two-note tones: rising for 'start listening', falling for 'stop'."""
    notes = {"start": (660, 880), "stop": (880, 590), "error": (330, 260)}[kind]
    out = []
    for freq in notes:
        t = np.arange(int(rate * 0.09)) / rate
        tone = np.sin(2 * np.pi * freq * t) * np.hanning(t.size) * 0.25
        out.append(tone)
    return (np.concatenate(out) * 32767).astype(np.int16).tobytes()
