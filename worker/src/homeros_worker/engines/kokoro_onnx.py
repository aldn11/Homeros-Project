from __future__ import annotations

import io
import os
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import soundfile as sf
from kokoro_onnx import EspeakConfig, Kokoro

from homeros_worker.engines.base import SynthesisResult, VoiceInfo
from homeros_worker.voices.discovery import (
    VoiceCatalog,
    discover_voices,
    load_custom_bin_voice,
    sanitize_voice_tensor,
)

DEFAULT_SAMPLE_RATE = 24000
DEFAULT_TRAILING_SILENCE_MS = 150


class KokoroBackend(Protocol):
    voices: Mapping[str, np.ndarray]

    def get_voices(self) -> list[str]: ...

    def create(
        self,
        text: str,
        voice: str | np.ndarray,
        speed: float = 1.0,
        lang: str = "en-us",
    ) -> tuple[np.ndarray, int]: ...


def detect_device_type(providers: Iterable[str]) -> str:
    """Map ONNX Runtime execution provider names to Homeros device_type."""
    provider_set = set(providers)
    if "CUDAExecutionProvider" in provider_set:
        return "cuda"
    if "ROCMExecutionProvider" in provider_set:
        return "rocm"
    if "CoreMLExecutionProvider" in provider_set:
        return "coreml"
    if "CPUExecutionProvider" in provider_set:
        return "cpu"
    return "unknown"


def build_espeak_config(
    *,
    espeak_library_path: str | None = None,
    espeak_data_path: str | None = None,
) -> EspeakConfig | None:
    """Build cross-platform EspeakConfig only when explicitly configured via settings or env."""
    lib_path = espeak_library_path or os.environ.get("PHONEMIZER_ESPEAK_LIBRARY") or None
    data_path = espeak_data_path or os.environ.get("ESPEAK_DATA_PATH") or None
    if lib_path is None and data_path is None:
        return None
    return EspeakConfig(lib_path=lib_path, data_path=data_path)


def _resolve_int_env(explicit: int | None, env_var: str) -> int | None:
    if explicit is not None:
        return explicit
    raw = os.environ.get(env_var)
    if raw is None or not raw.strip():
        return None
    return int(raw)


def create_onnx_session(
    model_path: Path,
    *,
    omp_num_threads: int | None = None,
    onnxruntime_num_threads: int | None = None,
) -> Any:
    """Create an ONNX Runtime InferenceSession with optional thread limits.

    Sets OMP_NUM_THREADS before importing onnxruntime so OpenMP honors the limit,
    and explicitly configures SessionOptions intra/inter-op thread counts.
    """
    resolved_omp = _resolve_int_env(omp_num_threads, "OMP_NUM_THREADS")
    if resolved_omp is not None and resolved_omp > 0:
        os.environ["OMP_NUM_THREADS"] = str(resolved_omp)

    import onnxruntime as ort

    resolved_ort = _resolve_int_env(onnxruntime_num_threads, "ONNXRUNTIME_NUM_THREADS")
    sess_options = ort.SessionOptions()
    if resolved_ort is not None and resolved_ort > 0:
        sess_options.intra_op_num_threads = resolved_ort
        sess_options.inter_op_num_threads = resolved_ort

    providers = ort.get_available_providers()
    return ort.InferenceSession(str(model_path), sess_options=sess_options, providers=providers)


def _load_custom_pt_voice(path: Path) -> np.ndarray:
    try:
        import torch  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            f"Cannot load PyTorch voicepack '{path.name}' without torch installed; "
            "convert the voicepack to raw float32 .bin or install torch."
        ) from exc

    tensor = torch.load(str(path), map_location="cpu", weights_only=True)
    if hasattr(tensor, "detach"):
        arr = tensor.detach().cpu().numpy()
    else:
        arr = np.asarray(tensor, dtype=np.float32)
    return sanitize_voice_tensor(arr)


class KokoroOnnxEngine:
    """Kokoro-82M ONNX EngineAdapter with dynamic built-in + custom voice discovery."""

    def __init__(
        self,
        *,
        kokoro: KokoroBackend | None = None,
        model_path: Path | None = None,
        voices_bin_path: Path | None = None,
        voices_dir: Path | None = None,
        engine_version: str = "1.0",
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        trailing_silence_ms: int = DEFAULT_TRAILING_SILENCE_MS,
        omp_num_threads: int | None = None,
        onnxruntime_num_threads: int | None = None,
        thermal_delay_seconds: float = 0.0,
        espeak_library_path: str | None = None,
        espeak_data_path: str | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.engine_name = "kokoro-onnx"
        self.engine_version = engine_version
        self.sample_rate = sample_rate
        self._trailing_silence_ms = trailing_silence_ms
        self._voices_dir = voices_dir
        self._thermal_delay_seconds = max(0.0, thermal_delay_seconds)
        self._sleep_fn = sleep_fn
        self._custom_tensor_cache: dict[tuple[str, str], np.ndarray] = {}

        if kokoro is not None:
            self._kokoro: Any = kokoro
        else:
            if model_path is None or voices_bin_path is None:
                raise ValueError(
                    "KokoroOnnxEngine requires either an injected `kokoro` backend "
                    "or both `model_path` and `voices_bin_path`."
                )
            session = create_onnx_session(
                model_path,
                omp_num_threads=omp_num_threads,
                onnxruntime_num_threads=onnxruntime_num_threads,
            )
            espeak_cfg = build_espeak_config(
                espeak_library_path=espeak_library_path,
                espeak_data_path=espeak_data_path,
            )
            self._kokoro = Kokoro.from_session(
                session=session,
                voices_path=str(voices_bin_path),
                espeak_config=espeak_cfg,
            )

        sess = getattr(self._kokoro, "sess", None)
        providers = (
            sess.get_providers()
            if sess is not None and hasattr(sess, "get_providers")
            else []
        )
        self.device_type = detect_device_type(providers)

    def _discover_catalog(self) -> VoiceCatalog:
        builtin_voices = getattr(self._kokoro, "voices", None)
        if not isinstance(builtin_voices, Mapping):
            builtin_voices = self._kokoro.get_voices()
        return discover_voices(
            engine_name=self.engine_name,
            engine_version=self.engine_version,
            builtin_voices=builtin_voices,
            voices_dir=self._voices_dir,
        )

    def list_voices(self) -> list[VoiceInfo]:
        return self._discover_catalog().voices

    def _resolve_voice_input(self, voice_id: str, catalog: VoiceCatalog) -> str | np.ndarray:
        custom_path = catalog.custom_paths.get(voice_id)
        if custom_path is None:
            return voice_id

        voice_info = next((v for v in catalog.voices if v.id == voice_id), None)
        cache_key = (voice_id, voice_info.voice_hash if voice_info else "")
        cached = self._custom_tensor_cache.get(cache_key)
        if cached is not None:
            return cached

        suffix = custom_path.suffix.lower()
        if suffix == ".bin":
            tensor = load_custom_bin_voice(custom_path)
        elif suffix == ".pt":
            tensor = _load_custom_pt_voice(custom_path)
        else:
            raise ValueError(f"Unsupported custom voicepack extension: {custom_path.suffix}")

        self._custom_tensor_cache[cache_key] = tensor
        return tensor

    def synthesize(
        self,
        text: str,
        voice_id: str,
        lang: str = "en-us",
        speed: float = 1.0,
    ) -> SynthesisResult:
        catalog = self._discover_catalog()
        voice_input = self._resolve_voice_input(voice_id, catalog)

        audio, sample_rate = self._kokoro.create(
            text,
            voice=voice_input,
            speed=speed,
            lang=lang,
        )

        audio_arr = np.asarray(audio, dtype=np.float32).reshape(-1)
        audio_arr = np.clip(np.nan_to_num(audio_arr, nan=0.0, posinf=0.0, neginf=0.0), -1.0, 1.0)

        silence_frames = int(int(sample_rate) * (self._trailing_silence_ms / 1000.0))
        if silence_frames > 0:
            audio_arr = np.concatenate(
                [audio_arr, np.zeros(silence_frames, dtype=np.float32)]
            )

        buffer = io.BytesIO()
        sf.write(buffer, audio_arr, int(sample_rate), format="WAV", subtype="PCM_16")

        if self._thermal_delay_seconds > 0:
            self._sleep_fn(self._thermal_delay_seconds)

        duration_seconds = len(audio_arr) / float(sample_rate)
        return SynthesisResult(
            wav_bytes=buffer.getvalue(),
            sample_rate=int(sample_rate),
            duration_seconds=duration_seconds,
        )
