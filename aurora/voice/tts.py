"""Text-to-speech with Piper (local, CPU)."""

from __future__ import annotations

from pathlib import Path


class Voice:
    def __init__(self, model_path: Path):
        try:
            from piper_tts import PiperVoice  # piper-tts 1.9+
        except ImportError:
            from piper import PiperVoice
        self.voice = PiperVoice.load(str(model_path))
        self.rate = int(self.voice.config.sample_rate)

    def synthesize(self, text: str) -> tuple[bytes, int]:
        """Return (int16 mono PCM, sample rate)."""
        if hasattr(self.voice, "synthesize_stream_raw"):  # piper-tts 1.2
            pcm = b"".join(self.voice.synthesize_stream_raw(text))
        else:  # piper-tts 1.3+: synthesize() yields AudioChunk objects
            pcm = b"".join(chunk.audio_int16_bytes for chunk in self.voice.synthesize(text))
        return pcm, self.rate
