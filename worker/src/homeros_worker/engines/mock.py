from __future__ import annotations

import hashlib
import io
import math
import struct
import wave

from homeros_worker.engines.base import SynthesisResult, VoiceInfo

DEFAULT_SAMPLE_RATE = 24000
DEFAULT_TRAILING_SILENCE_MS = 150


def compute_builtin_voice_hash(engine_name: str, engine_version: str, voice_id: str) -> str:
    payload = f"{engine_name}:{engine_version}:{voice_id}".encode()
    return hashlib.sha256(payload).hexdigest()


class MockEngine:
    """Deterministic sine-wave TTS engine for tests and local development."""

    def __init__(
        self,
        *,
        engine_name: str = "mock",
        engine_version: str = "1.0",
        device_type: str = "cpu",
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        trailing_silence_ms: int = DEFAULT_TRAILING_SILENCE_MS,
    ) -> None:
        self.engine_name = engine_name
        self.engine_version = engine_version
        self.device_type = device_type
        self.sample_rate = sample_rate
        self.trailing_silence_ms = trailing_silence_ms
        self._voices: list[VoiceInfo] = [
            VoiceInfo(
                id="af_heart",
                name="English US - Heart (Female)",
                lang="en-us",
                voice_hash=compute_builtin_voice_hash(engine_name, engine_version, "af_heart"),
                is_custom=False,
            ),
            VoiceInfo(
                id="am_michael",
                name="English US - Michael (Male)",
                lang="en-us",
                voice_hash=compute_builtin_voice_hash(engine_name, engine_version, "am_michael"),
                is_custom=False,
            ),
        ]

    def list_voices(self) -> list[VoiceInfo]:
        return list(self._voices)

    def synthesize(
        self,
        text: str,
        voice_id: str,
        lang: str = "en-us",
        speed: float = 1.0,
    ) -> SynthesisResult:
        del lang  # Unused by mock sine generator; kept for EngineAdapter signature.

        digest = hashlib.sha256(f"{voice_id}:{text}".encode()).digest()
        freq_hz = 220.0 + (int.from_bytes(digest[:2], "big") % 440)

        # Deterministic duration between 0.2s and 1.5s, scaled by speed.
        base_duration = min(1.5, max(0.2, len(text.strip()) * 0.015))
        tone_duration = max(0.1, base_duration / max(speed, 0.25))

        tone_frames = int(self.sample_rate * tone_duration)
        silence_frames = int(self.sample_rate * (self.trailing_silence_ms / 1000.0))
        amplitude = 12000

        samples = [
            int(amplitude * math.sin(2.0 * math.pi * freq_hz * i / self.sample_rate))
            for i in range(tone_frames)
        ]
        samples.extend([0] * silence_frames)

        pcm_bytes = struct.pack(f"<{len(samples)}h", *samples)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(pcm_bytes)

        total_frames = tone_frames + silence_frames
        duration_seconds = total_frames / self.sample_rate
        return SynthesisResult(
            wav_bytes=buffer.getvalue(),
            sample_rate=self.sample_rate,
            duration_seconds=duration_seconds,
        )
