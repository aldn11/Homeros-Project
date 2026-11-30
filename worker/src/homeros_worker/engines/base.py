from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class VoiceInfo:
    id: str
    name: str
    lang: str
    voice_hash: str
    is_custom: bool = False


@dataclass(frozen=True, slots=True)
class SynthesisResult:
    wav_bytes: bytes
    sample_rate: int
    duration_seconds: float


@runtime_checkable
class EngineAdapter(Protocol):
    engine_name: str
    engine_version: str
    device_type: str
    sample_rate: int

    def list_voices(self) -> list[VoiceInfo]: ...

    def synthesize(
        self,
        text: str,
        voice_id: str,
        lang: str = "en-us",
        speed: float = 1.0,
    ) -> SynthesisResult: ...
