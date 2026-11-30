from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from homeros_worker.engines.base import VoiceInfo

VOICE_TENSOR_SHAPE: tuple[int, int, int] = (512, 1, 256)
VOICE_TENSOR_ELEMENTS: int = 512 * 1 * 256
VOICE_TENSOR_BYTES: int = VOICE_TENSOR_ELEMENTS * 4
CUSTOM_VOICE_EXTENSIONS: tuple[str, ...] = (".bin", ".pt")

_LANG_PREFIX_MAP: dict[str, tuple[str, str]] = {
    "a": ("en-us", "English US"),
    "b": ("en-gb", "English UK"),
    "e": ("es", "Spanish"),
    "f": ("fr-fr", "French"),
    "h": ("hi", "Hindi"),
    "i": ("it", "Italian"),
    "j": ("ja", "Japanese"),
    "p": ("pt-br", "Portuguese BR"),
    "z": ("cmn", "Mandarin"),
}

_GENDER_PREFIX_MAP: dict[str, str] = {
    "f": "Female",
    "m": "Male",
}


@dataclass(frozen=True, slots=True)
class VoiceCatalog:
    voices: list[VoiceInfo]
    custom_paths: dict[str, Path]


def hash_voice_file(path: Path) -> str:
    """Return the deterministic SHA-256 hex digest of a voicepack file's raw bytes."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def hash_voice_tensor(tensor: np.ndarray) -> str:
    """Return the deterministic SHA-256 hex digest of a canonical float32 voice tensor."""
    canonical = np.ascontiguousarray(tensor, dtype="<f4")
    return hashlib.sha256(canonical.tobytes()).hexdigest()


def hash_builtin_voice_id(engine_name: str, engine_version: str, voice_id: str) -> str:
    """Fallback deterministic hash for a built-in voice ID."""
    payload = f"{engine_name}:{engine_version}:{voice_id}".encode()
    return hashlib.sha256(payload).hexdigest()


def infer_voice_metadata(voice_id: str, *, is_custom: bool) -> tuple[str, str]:
    """Infer (display_name, lang) from Kokoro naming conventions with safe fallback."""
    parts = voice_id.split("_", maxsplit=1)
    if len(parts) == 2 and len(parts[0]) == 2 and parts[0][0] in _LANG_PREFIX_MAP:
        lang_code, lang_label = _LANG_PREFIX_MAP[parts[0][0]]
        gender = _GENDER_PREFIX_MAP.get(parts[0][1])
        pretty_stem = parts[1].replace("_", " ").replace("-", " ").title()
        suffix = f" ({gender})" if gender else ""
        custom_tag = " [Custom]" if is_custom else ""
        return f"{lang_label} - {pretty_stem}{suffix}{custom_tag}", lang_code

    pretty = voice_id.replace("_", " ").replace("-", " ").title()
    if is_custom:
        return f"{pretty} [Custom]", "en-us"
    return pretty, "en-us"


def sanitize_voice_tensor(tensor: np.ndarray) -> np.ndarray:
    """Sanitize NaN/Inf values and safely normalize standard deviation for (512, 1, 256) tensors."""
    arr = np.asarray(tensor, dtype=np.float32)
    if arr.size != VOICE_TENSOR_ELEMENTS:
        raise ValueError(
            f"Invalid voice tensor size: expected {VOICE_TENSOR_ELEMENTS} elements "
            f"for shape {VOICE_TENSOR_SHAPE}, got {arr.size}"
        )
    arr = arr.reshape(VOICE_TENSOR_SHAPE)
    sanitized = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32, copy=False)

    std = float(np.std(sanitized))
    if np.isfinite(std) and std > 1e-6:
        mean = float(np.mean(sanitized))
        sanitized = ((sanitized - mean) / std).astype(np.float32, copy=False)

    return np.ascontiguousarray(sanitized, dtype=np.float32)


def load_custom_bin_voice(path: Path) -> np.ndarray:
    """Load and sanitize a raw float32 .bin custom voicepack shaped (512, 1, 256)."""
    raw_bytes = path.read_bytes()
    if len(raw_bytes) != VOICE_TENSOR_BYTES:
        raise ValueError(
            f"Invalid custom .bin voicepack '{path.name}': expected {VOICE_TENSOR_BYTES} bytes "
            f"for shape {VOICE_TENSOR_SHAPE}, got {len(raw_bytes)}"
        )
    raw_tensor = np.frombuffer(raw_bytes, dtype="<f4").reshape(VOICE_TENSOR_SHAPE)
    return sanitize_voice_tensor(raw_tensor)


def discover_voices(
    *,
    engine_name: str,
    engine_version: str,
    builtin_voices: Mapping[str, np.ndarray] | Iterable[str],
    voices_dir: Path | None = None,
) -> VoiceCatalog:
    """Discover built-in Kokoro voices and custom .bin/.pt voicepacks with SHA-256 hashes."""
    discovered: dict[str, VoiceInfo] = {}
    custom_paths: dict[str, Path] = {}

    if isinstance(builtin_voices, Mapping):
        for voice_id in sorted(builtin_voices.keys()):
            name, lang = infer_voice_metadata(voice_id, is_custom=False)
            voice_hash = hash_voice_tensor(builtin_voices[voice_id])
            discovered[voice_id] = VoiceInfo(
                id=voice_id,
                name=name,
                lang=lang,
                voice_hash=voice_hash,
                is_custom=False,
            )
    else:
        for voice_id in sorted(builtin_voices):
            name, lang = infer_voice_metadata(voice_id, is_custom=False)
            voice_hash = hash_builtin_voice_id(engine_name, engine_version, voice_id)
            discovered[voice_id] = VoiceInfo(
                id=voice_id,
                name=name,
                lang=lang,
                voice_hash=voice_hash,
                is_custom=False,
            )

    if voices_dir is not None and voices_dir.is_dir():
        for entry in sorted(voices_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_file():
                continue
            if entry.suffix.lower() not in CUSTOM_VOICE_EXTENSIONS:
                continue
            voice_id = entry.stem
            name, lang = infer_voice_metadata(voice_id, is_custom=True)
            discovered[voice_id] = VoiceInfo(
                id=voice_id,
                name=name,
                lang=lang,
                voice_hash=hash_voice_file(entry),
                is_custom=True,
            )
            custom_paths[voice_id] = entry

    return VoiceCatalog(
        voices=list(discovered.values()),
        custom_paths=custom_paths,
    )
