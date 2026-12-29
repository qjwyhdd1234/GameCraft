"""Zero-dependency deterministic 2D/Web/Mini-Game procedural SFX synthesis & WAV QA engine."""

from .store import SfxAssetStore
from .synth import (
    DEFAULT_SAMPLE_RATE,
    MAX_DURATION_SEC,
    MAX_VARIATIONS,
    MAX_VOICES,
    SCHEMA_VERSION,
    VALID_WAVEFORMS,
    apply_sfx_patches,
    audit_wav_file,
    normalize_sfx_spec,
    render_sfx_wav_bytes,
    resolve_audio_budget,
)

__all__ = [
    "DEFAULT_SAMPLE_RATE",
    "MAX_DURATION_SEC",
    "MAX_VARIATIONS",
    "MAX_VOICES",
    "SCHEMA_VERSION",
    "SfxAssetStore",
    "VALID_WAVEFORMS",
    "apply_sfx_patches",
    "audit_wav_file",
    "normalize_sfx_spec",
    "render_sfx_wav_bytes",
    "resolve_audio_budget",
]
