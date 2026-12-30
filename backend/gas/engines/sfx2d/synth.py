"""Deterministic pure-NumPy + stdlib wave procedural SFX synthesizer and WAV QA gate."""

from __future__ import annotations

import copy
import io
import math
import re
import wave
from pathlib import Path
from typing import Any

import numpy as np

SCHEMA_VERSION = "gamecraft.sfxspec.v1"
DEFAULT_SAMPLE_RATE = 22050
ALLOWED_SAMPLE_RATES = frozenset({11025, 16000, 22050, 32000, 44100, 48000})
VALID_WAVEFORMS = frozenset({"sine", "square", "triangle", "saw", "noise"})
MAX_VOICES = 16
MAX_VARIATIONS = 4
MAX_DURATION_SEC = 10.0
MIN_DURATION_SEC = 0.03
_MINI_ENGINE_KINDS = frozenset({"mini_wx", "mini_tt", "wechat_minigame", "douyin_minigame"})
_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")
_ALLOWED_VOICE_KEYS = frozenset(
    {
        "name",
        "waveform",
        "startHz",
        "endHz",
        "startSec",
        "durationSec",
        "gain",
        "attackSec",
        "decaySec",
        "sustainLevel",
        "releaseSec",
        "duty",
        "vibratoHz",
        "vibratoDepthHz",
        "arpeggioHz",
        "lowpassHz",
    }
)


_VOICE_KEY_ALIASES: dict[str, str] = {
    "type": "waveform",
    "wave": "waveform",
    "freqStart": "startHz",
    "startFreq": "startHz",
    "freqEnd": "endHz",
    "endFreq": "endHz",
    "duration": "durationSec",
    "delay": "startSec",
    "offsetSec": "startSec",
    "volume": "gain",
    "attack": "attackSec",
    "decay": "decaySec",
    "sustain": "sustainLevel",
    "release": "releaseSec",
}
_WAVEFORM_ALIASES: dict[str, str] = {
    "sawtooth": "saw",
    "tri": "triangle",
    "white_noise": "noise",
    "whitenoise": "noise",
}


def _canonicalize_voice_dict(v: dict[str, Any]) -> dict[str, Any]:
    """Accept common LLM shorthand keys (freqStart/freqEnd/duration/volume/sawtooth) without loosening validation."""
    out: dict[str, Any] = {}
    freq_single = None
    for k, val in v.items():
        if k in ("freq", "frequency", "hz"):
            freq_single = val
            continue
        target = _VOICE_KEY_ALIASES.get(k, k)
        if target in out and k != target:
            continue
        out[target] = val
    if freq_single is not None:
        out.setdefault("startHz", freq_single)
        out.setdefault("endHz", freq_single)
    if "waveform" in out and isinstance(out["waveform"], str):
        wf = out["waveform"].strip().lower()
        out["waveform"] = _WAVEFORM_ALIASES.get(wf, wf)
    return out


def sanitize_slug(raw: Any, fallback: str = "sfx") -> str:
    txt = str(raw or "").strip()
    s = _SLUG_RE.sub("_", txt).strip("_-").lower()
    return s[:48] if s else fallback


def _fnum(val: Any, field: str, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{field} 必须为有限数值（{lo}..{hi}）。")
    f = float(val)
    if not math.isfinite(f) or f < lo or f > hi:
        raise ValueError(f"{field} 超出范围 {lo}..{hi}（实际 {f}）。")
    return f


def _inum(val: Any, field: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{field} 必须为整数（{lo}..{hi}）。")
    if isinstance(val, float) and (not math.isfinite(val) or int(val) != val):
        raise ValueError(f"{field} 必须为整数（{lo}..{hi}）。")
    iv = int(val)
    if iv < lo or iv > hi:
        raise ValueError(f"{field} 超出范围 {lo}..{hi}（实际 {iv}）。")
    return iv


def normalize_sfx_spec(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("SfxSpec 必须为对象。")
    title = str(raw.get("title") or raw.get("name") or "").strip()[:80]
    if not title:
        raise ValueError("缺少音效标题 title。")
    sr = _inum(raw.get("sampleRate", DEFAULT_SAMPLE_RATE), "sampleRate", 11025, 48000)
    if sr not in ALLOWED_SAMPLE_RATES:
        raise ValueError(f"sampleRate 不支持：{sr}（允许 {sorted(ALLOWED_SAMPLE_RATES)}）。")
    seed = _inum(raw.get("seed", 42), "seed", 0, 2**31 - 1)
    normalize_peak = _fnum(raw.get("normalizePeak", 0.84), "normalizePeak", 0.1, 0.95)
    variations = _inum(raw.get("variations", 1), "variations", 1, MAX_VARIATIONS)
    variation_spread = _fnum(raw.get("variationSpread", 0.05), "variationSpread", 0.0, 0.25)

    raw_voices = raw.get("voices")
    if not isinstance(raw_voices, list) or not raw_voices:
        raise ValueError("voices 必须为非空数组。")
    if len(raw_voices) > MAX_VOICES:
        raise ValueError(f"voices 数量超过上限 {MAX_VOICES}。")

    voices: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    max_end = 0.0
    for idx, raw_v in enumerate(raw_voices):
        if not isinstance(raw_v, dict):
            raise ValueError(f"voices[{idx}] 必须为对象。")
        v = _canonicalize_voice_dict(raw_v)
        unknown = sorted(set(v.keys()) - _ALLOWED_VOICE_KEYS)
        if unknown:
            raise ValueError(f"voices[{idx}] 包含不支持的字段：{', '.join(unknown)}。")
        vname = sanitize_slug(v.get("name"), f"voice_{idx + 1}")
        if vname in seen_names:
            vname = f"{vname}_{idx + 1}"
        seen_names.add(vname)
        wf = str(v.get("waveform") or "sine").strip().lower()
        if wf not in VALID_WAVEFORMS:
            raise ValueError(f"voices[{idx}].waveform 不支持：{wf!r}（允许 {sorted(VALID_WAVEFORMS)}）。")
        start_hz = _fnum(v.get("startHz", 440.0), f"voices[{idx}].startHz", 20.0, 12000.0)
        end_hz = _fnum(v.get("endHz", start_hz), f"voices[{idx}].endHz", 20.0, 12000.0)
        start_sec = _fnum(v.get("startSec", 0.0), f"voices[{idx}].startSec", 0.0, MAX_DURATION_SEC - MIN_DURATION_SEC)
        dur_sec = _fnum(v.get("durationSec", 0.25), f"voices[{idx}].durationSec", MIN_DURATION_SEC, MAX_DURATION_SEC)
        if start_sec + dur_sec > MAX_DURATION_SEC:
            raise ValueError(f"voices[{idx}] 总时长超出上限 {MAX_DURATION_SEC}s。")
        max_end = max(max_end, start_sec + dur_sec)
        gain = _fnum(v.get("gain", 0.8), f"voices[{idx}].gain", 0.01, 1.0)
        attack = _fnum(v.get("attackSec", 0.005), f"voices[{idx}].attackSec", 0.0, dur_sec)
        decay = _fnum(v.get("decaySec", 0.05), f"voices[{idx}].decaySec", 0.0, dur_sec)
        sustain = _fnum(v.get("sustainLevel", 0.5), f"voices[{idx}].sustainLevel", 0.0, 1.0)
        release = _fnum(v.get("releaseSec", 0.04), f"voices[{idx}].releaseSec", 0.0, dur_sec)
        duty = _fnum(v.get("duty", 0.5), f"voices[{idx}].duty", 0.1, 0.9)
        vib_hz = _fnum(v.get("vibratoHz", 0.0), f"voices[{idx}].vibratoHz", 0.0, 40.0)
        vib_depth = _fnum(v.get("vibratoDepthHz", 0.0), f"voices[{idx}].vibratoDepthHz", 0.0, 400.0)
        lp_raw = v.get("lowpassHz")
        lowpass_hz = _fnum(lp_raw, f"voices[{idx}].lowpassHz", 80.0, float(sr) * 0.45) if lp_raw is not None else None
        arp_raw = v.get("arpeggioHz")
        arpeggio: list[float] = []
        if arp_raw is not None:
            if not isinstance(arp_raw, list) or not (1 <= len(arp_raw) <= 16):
                raise ValueError(f"voices[{idx}].arpeggioHz 必须为 1..16 个频率数值数组。")
            arpeggio = [_fnum(x, f"voices[{idx}].arpeggioHz[{ai}]", 20.0, 12000.0) for ai, x in enumerate(arp_raw)]

        voices.append(
            {
                "name": vname,
                "waveform": wf,
                "startHz": start_hz,
                "endHz": end_hz,
                "startSec": start_sec,
                "durationSec": dur_sec,
                "gain": gain,
                "attackSec": attack,
                "decaySec": decay,
                "sustainLevel": sustain,
                "releaseSec": release,
                "duty": duty,
                "vibratoHz": vib_hz,
                "vibratoDepthHz": vib_depth,
                "arpeggioHz": arpeggio,
                "lowpassHz": lowpass_hz,
            }
        )

    if max_end < MIN_DURATION_SEC:
        raise ValueError(f"音效总时长过短（< {MIN_DURATION_SEC}s）。")

    return {
        "schemaVersion": SCHEMA_VERSION,
        "title": title,
        "sampleRate": sr,
        "seed": seed,
        "normalizePeak": normalize_peak,
        "variations": variations,
        "variationSpread": variation_spread,
        "voices": voices,
    }


def apply_sfx_patches(base_spec: dict[str, Any], args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    merged = copy.deepcopy(base_spec)
    issues: list[str] = []
    for k in ("title", "sampleRate", "seed", "normalizePeak", "variations", "variationSpread"):
        if k in args and args[k] is not None:
            merged[k] = copy.deepcopy(args[k])
    if args.get("voices") is not None:
        merged["voices"] = copy.deepcopy(args["voices"])
        return merged, issues

    voices = copy.deepcopy(merged.get("voices") or [])

    def _find(ref: Any) -> int | None:
        if isinstance(ref, int) and not isinstance(ref, bool):
            return ref if 0 <= ref < len(voices) else None
        if isinstance(ref, str):
            s = ref.strip()
            for i, v in enumerate(voices):
                if str(v.get("name") or "") == s:
                    return i
        return None

    if args.get("voicePatches") is not None:
        patches = args["voicePatches"]
        if not isinstance(patches, list):
            issues.append("voicePatches 必须为数组。")
        else:
            for pi, p in enumerate(patches):
                if not isinstance(p, dict):
                    issues.append(f"voicePatches[{pi}] 必须为对象。")
                    continue
                idx = _find(p.get("name") if p.get("name") is not None else p.get("index"))
                if idx is None:
                    issues.append(f"voicePatches[{pi}] 未找到声部：{p.get('name') or p.get('index')}")
                    continue
                for k, v in p.items():
                    if k != "index":
                        voices[idx][k] = copy.deepcopy(v)

    if args.get("removeVoices") is not None:
        rems = args["removeVoices"]
        if not isinstance(rems, list):
            issues.append("removeVoices 必须为数组。")
        else:
            drop: set[int] = set()
            for ri, ref in enumerate(rems):
                idx = _find(ref)
                if idx is None:
                    issues.append(f"removeVoices[{ri}] 未找到声部：{ref}")
                else:
                    drop.add(idx)
            if drop:
                voices = [v for i, v in enumerate(voices) if i not in drop]

    if args.get("addVoices") is not None:
        adds = args["addVoices"]
        if not isinstance(adds, list):
            issues.append("addVoices 必须为数组。")
        else:
            voices.extend(copy.deepcopy(adds))

    merged["voices"] = voices
    if issues:
        return copy.deepcopy(base_spec), issues
    return merged, issues


def _adsr_envelope(n: int, sr: int, attack_s: float, decay_s: float, sustain: float, release_s: float) -> np.ndarray:
    env = np.full(n, sustain, dtype=np.float64)
    a = min(n, max(0, int(round(attack_s * sr))))
    d = min(max(0, n - a), max(0, int(round(decay_s * sr))))
    r = min(n, max(0, int(round(release_s * sr))))
    if a > 0:
        env[:a] = np.linspace(0.0, 1.0, a, endpoint=False)
    if d > 0:
        env[a : a + d] = np.linspace(1.0, sustain, d, endpoint=False)
    if r > 0:
        tail = env[n - r :]
        env[n - r :] = tail * np.linspace(1.0, 0.0, r, endpoint=True)
    # 3ms anti-click edge taper
    edge = min(n // 4, max(1, int(round(0.003 * sr))))
    if edge > 1:
        env[:edge] *= np.linspace(0.0, 1.0, edge)
        env[-edge:] *= np.linspace(1.0, 0.0, edge)
    return env


def _one_pole_lowpass(sig: np.ndarray, sr: int, cutoff_hz: float) -> np.ndarray:
    rc = 1.0 / (2.0 * math.pi * max(20.0, cutoff_hz))
    dt = 1.0 / float(sr)
    alpha = dt / (rc + dt)
    out = np.empty_like(sig)
    prev = 0.0
    for i in range(len(sig)):
        prev = prev + alpha * (float(sig[i]) - prev)
        out[i] = prev
    return out


def _render_single_variation(spec: dict[str, Any], *, variation_index: int) -> bytes:
    sr = int(spec["sampleRate"])
    voices = spec["voices"]
    total_sec = max(float(v["startSec"]) + float(v["durationSec"]) for v in voices)
    total_samples = max(int(round(total_sec * sr)), int(round(MIN_DURATION_SEC * sr)))
    mix = np.zeros(total_samples, dtype=np.float64)

    rng = np.random.default_rng(int(spec["seed"]) + variation_index * 7919)
    spread = float(spec.get("variationSpread", 0.05))
    pitch_mul = 1.0 if variation_index == 0 else float(1.0 + rng.uniform(-spread, spread))

    for vi, v in enumerate(voices):
        start_i = int(round(float(v["startSec"]) * sr))
        n = max(1, int(round(float(v["durationSec"]) * sr)))
        if start_i >= total_samples:
            continue
        n = min(n, total_samples - start_i)
        t = np.arange(n, dtype=np.float64) / float(sr)
        wf = v["waveform"]

        if wf == "noise":
            vrng = np.random.default_rng(int(spec["seed"]) + variation_index * 1009 + vi * 131)
            raw = vrng.uniform(-1.0, 1.0, size=n)
        else:
            arp = v.get("arpeggioHz") or []
            if arp:
                step_idx = np.minimum(len(arp) - 1, (np.arange(n) * len(arp)) // max(1, n))
                freq = np.asarray([float(arp[k]) * pitch_mul for k in step_idx], dtype=np.float64)
            else:
                f0 = float(v["startHz"]) * pitch_mul
                f1 = float(v["endHz"]) * pitch_mul
                if abs(f0 - f1) < 1e-6:
                    freq = np.full(n, f0, dtype=np.float64)
                else:
                    freq = np.geomspace(max(20.0, f0), max(20.0, f1), n)
            vib_hz = float(v.get("vibratoHz", 0.0))
            vib_depth = float(v.get("vibratoDepthHz", 0.0))
            if vib_hz > 0.0 and vib_depth > 0.0:
                freq = np.maximum(20.0, freq + vib_depth * np.sin(2.0 * math.pi * vib_hz * t))
            phase = np.cumsum(2.0 * math.pi * freq / float(sr))
            if wf == "sine":
                raw = np.sin(phase)
            elif wf == "square":
                duty = float(v.get("duty", 0.5))
                frac = (phase / (2.0 * math.pi)) % 1.0
                raw = np.where(frac < duty, 1.0, -1.0)
            elif wf == "triangle":
                frac = (phase / (2.0 * math.pi)) % 1.0
                raw = 4.0 * np.abs(frac - 0.5) - 1.0
            else:  # saw
                frac = (phase / (2.0 * math.pi)) % 1.0
                raw = 2.0 * frac - 1.0

        lp = v.get("lowpassHz")
        if lp is not None:
            raw = _one_pole_lowpass(raw, sr, float(lp))

        env = _adsr_envelope(
            n,
            sr,
            float(v["attackSec"]),
            float(v["decaySec"]),
            float(v["sustainLevel"]),
            float(v["releaseSec"]),
        )
        mix[start_i : start_i + n] += raw * env * float(v["gain"])

    # Remove DC offset cleanly
    mix = mix - float(np.mean(mix))
    peak = float(np.max(np.abs(mix))) if len(mix) else 0.0
    target_peak = float(spec.get("normalizePeak", 0.84))
    if peak > 1e-9:
        mix = mix * (target_peak / peak)
    pcm = np.clip(np.round(mix * 32767.0), -32767, 32767).astype("<i2")

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf_out:
        wf_out.setnchannels(1)
        wf_out.setsampwidth(2)
        wf_out.setframerate(sr)
        wf_out.writeframes(pcm.tobytes())
    return buf.getvalue()


def render_sfx_wav_bytes(spec: dict[str, Any]) -> list[tuple[str, bytes]]:
    """Render 1..4 deterministic mono 16-bit PCM WAV buffers from a normalized SfxSpec."""
    slug = sanitize_slug(spec.get("title"), "sfx")
    count = int(spec.get("variations", 1))
    out: list[tuple[str, bytes]] = []
    for i in range(count):
        fname = f"{slug}.wav" if count == 1 else f"{slug}_v{i + 1}.wav"
        out.append((fname, _render_single_variation(spec, variation_index=i)))
    return out


def audit_wav_file(path: Path) -> dict[str, Any]:
    """Deterministic WAV integrity, loudness, silence, clipping, and DC-offset QA."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        with wave.open(str(path), "rb") as w:
            channels = w.getnchannels()
            sampwidth = w.getsampwidth()
            sr = w.getframerate()
            nframes = w.getnframes()
            raw = w.readframes(nframes)
    except Exception as exc:
        return {"passed": False, "errors": [f"INVALID_WAV: {exc}"], "warnings": [], "metrics": {}}

    if sampwidth != 2 or channels not in (1, 2) or sr < 8000 or nframes <= 0:
        return {
            "passed": False,
            "errors": [f"UNSUPPORTED_WAV_FORMAT: ch={channels}, width={sampwidth}, sr={sr}, frames={nframes}"],
            "warnings": [],
            "metrics": {},
        }

    samples = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    duration_sec = round(nframes / float(sr), 4)
    peak = float(np.max(np.abs(samples)))
    rms = float(np.sqrt(np.mean(samples * samples)))
    dc_offset = float(np.mean(samples))
    clipped_ratio = float(np.mean(np.abs(samples) >= 0.995))
    peak_dbfs = round(20.0 * math.log10(max(peak, 1e-9)), 2)
    rms_dbfs = round(20.0 * math.log10(max(rms, 1e-9)), 2)

    if peak < 0.005 or rms_dbfs < -55.0:
        errors.append(f"SILENT_AUDIO: peak={peak:.4f}, rms={rms_dbfs}dBFS")
    if clipped_ratio > 0.05:
        errors.append(f"EXCESSIVE_CLIPPING: ratio={clipped_ratio:.3f}")
    if abs(dc_offset) > 0.15:
        errors.append(f"DC_OFFSET_HIGH: dc={dc_offset:.3f}")
    if duration_sec < MIN_DURATION_SEC:
        errors.append(f"DURATION_TOO_SHORT: {duration_sec}s")
    if duration_sec > MAX_DURATION_SEC:
        warnings.append(f"音效时长 {duration_sec}s 较长，注意内存与包体体积。")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "metrics": {
            "channels": channels,
            "sampleWidthBytes": sampwidth,
            "sampleRate": sr,
            "frames": nframes,
            "durationSec": duration_sec,
            "peakDbfs": peak_dbfs,
            "rmsDbfs": rms_dbfs,
            "dcOffset": round(dc_offset, 5),
            "clippedRatio": round(clipped_ratio, 5),
            "bytes": path.stat().st_size,
        },
    }


def resolve_audio_budget(engine_kind: str, *, total_bytes: int = 0) -> dict[str, Any]:
    ek = str(engine_kind or "web").strip().lower()
    warnings: list[str] = []
    if ek in _MINI_ENGINE_KINDS:
        pkg_limit = 4 * 1024 * 1024
        pct = round((total_bytes / pkg_limit) * 100.0, 2) if total_bytes > 0 else 0.0
        if total_bytes > 256 * 1024:
            warnings.append(f"本次 WAV 音频总计 {total_bytes} 字节（占小游戏 4MB 主包 {pct}%），建议降采样至 22050Hz 或移入分包。")
        return {"engineKind": ek, "mainPackageBudgetBytes": pkg_limit, "totalBytes": total_bytes, "mainPackageBudgetPct": pct, "warnings": warnings}
    return {"engineKind": ek, "totalBytes": total_bytes, "warnings": warnings}
