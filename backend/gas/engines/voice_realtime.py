"""GameCraft Built-In Dual-Engine Native Realtime Voice Core.

Provides native, zero-mode, barge-in-ready real-time voice inside Dynamic Island,
directly driving Milestone 1's `VoiceAdapterEngine` (9 semantic primitives + Proposal Deck):

  Engine A — `local_hybrid` (Zero-Mode Context Gate + Local ONNX / Instant Multimodal ASR + Edge-TTS):
    1. Frontend EdgeWebView2 streams 16kHz Int16 PCM with hardware WebRTC AEC + noise suppression.
    2. Local speech endpointing (Silero VAD ONNX when present, crisp adaptive RMS/hangover fallback).
    3. Local speaker verification (WeSpeaker / 3D-Speaker ONNX, 5s enrollment) labels every segment
       as `[主人]` or `[旁人/手机外放]` — NEVER toggling any clunky mode switch!
    4. Bilingual CN/EN speech recognition: local SenseVoice-Small INT8 ONNX (<120ms + emotion tags)
       when downloaded, with instant multimodal `gemini-2.5-flash-lite` WAV fallback before download!
    5. Zero-Mode Diarized Context Gate powered by `gemini-decision-2` (`POST /v1beta/decisions`,
       zero output tokens, calibrated probabilities):
         - `execute`  -> executes matching VoiceAdapter 9-primitive + speaks via `edge-tts` (barge-in!)
         - `suggest`  -> silent 5s Transparent Liquid Glass suggestion pill on Dynamic Island!
         - `ignore`   -> 100% silent noop (phone calls, bystander chatter, audience commentary).

  Engine B — `gemini_live` (Native Cloud Full-Duplex Gemini Live WebSocket):
    - Connects directly via `websockets` to Gemini `BidiGenerateContent`
      (`models/gemini-2.5-flash-native-audio-latest`, `gemini-3.1-flash-live-preview`, `gemini-4-live`),
      binding all 9 GameCraft voice primitives + `voice_noop_ignore` as native function calls and
      streaming 24kHz native voice directly back to WebView2!

  Mutual Exclusion:
    - Automatically yields & pauses built-in mic whenever an external voice agent
      (Skydive / Freefall / Opensky) is active on `VoiceAdapterEngine`.
"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
import io
import json
import math
import os
from pathlib import Path
import re
import struct
import tarfile
import time
from typing import Any, Awaitable, Callable
import uuid
import wave

import httpx
import numpy as np
import websockets

from ..config import APP_DATA_DIR, ConfigStore
from .proxy import create_async_http_client, resolve_proxy_settings
from .voice_adapter import VOICE_MCP_TOOL_SPECS, VoiceAdapterEngine
from .voice_intent_engine import sanitize_spoken_summary

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

VOICE_MODELS_DIR = APP_DATA_DIR / "models" / "voice"
VOICEPRINT_PATH = APP_DATA_DIR / "voiceprint_owner.json"

VALID_ENGINES = ("fusion_auto", "local_hybrid", "gemini_live")
VALID_LISTEN_MODES = ("always_on", "push_to_talk")
VALID_LIVE_MODELS = (
    "gemini-4-live",
    "gemini-3.8-live",
    "gemini-3.1-flash-live-preview",
    "gemini-2.5-flash-native-audio-latest",
)
DEFAULT_TTS_VOICE = "zh-CN-XiaoxiaoNeural"
HOT_DUPLEX_WINDOW_SEC = 20.0

# Official k2-fsa/sherpa-onnx lightweight model URLs (downloaded on-demand)
_SILERO_VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
_SENSEVOICE_TAR_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2"
)
_SPEAKER_EMB_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
    "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
)

_SENSEVOICE_DIR_NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
_SILERO_FILE = "silero_vad.onnx"
_SPEAKER_FILE = "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"

_AFFIRM_RE = re.compile(
    r"^(嗯|嗯嗯|好|好的|行|可以|调吧|改吧|做吧|确认|就这个|来吧|yes|yeah|sure|ok|okay|do it|go ahead)[。！!，,\s]*$",
    re.IGNORECASE,
)
_STOP_RE = re.compile(r"(停一下|别改了|先停|急停|全部停止|stop now|cancel that|abort)", re.IGNORECASE)
_UNDO_RE = re.compile(r"(撤回|撤销|复原|还原|改回去|恢复原样|undo|revert)", re.IGNORECASE)
_APPROVE_RE = re.compile(r"(确认执行|放行|允许执行|可以开始|确认修改|approve|confirm execute)", re.IGNORECASE)
_REJECT_RE = re.compile(r"(算了|取消吧|拒绝|别执行|不要改|reject|cancel execution)", re.IGNORECASE)
_CHOICE_A_RE = re.compile(r"(选\s*a|方案\s*a|第一个|第一套|切\s*a|option\s*a|first one)", re.IGNORECASE)
_CHOICE_B_RE = re.compile(r"(选\s*b|方案\s*b|第二个|第二套|切\s*b|option\s*b|second one)", re.IGNORECASE)
_CHOICE_C_RE = re.compile(r"(选\s*c|方案\s*c|第三个|第三套|切\s*c|option\s*c|third one)", re.IGNORECASE)
_PREVIEW_RE = re.compile(r"(试看|看看效果|预览|切一下|切换看看|preview|try)", re.IGNORECASE)
_COMMIT_RE = re.compile(r"(就选|拍板|确认做|开始做|用这个|采用|commit|build it|go with)", re.IGNORECASE)
_TUNE_RE = re.compile(
    r"(雾淡|雾浓|亮一点|更亮|暗一点|更暗|暖一点|更暖|冷一点|更冷|晚.*小时|早.*小时|放大|缩小|贴地|鲜艳|泛光|brighter|darker|warmer|cooler|fog)",
    re.IGNORECASE,
)
_VIEW_RE = re.compile(r"(切到画布|看画布|切到实机|看实机|抓拍|拍一张|前后对比|show canvas|show studio|capture)", re.IGNORECASE)
_BYSTANDER_HINT_RE = re.compile(r"(兄弟们|家人们|大家看|观众|弹幕|喂.*听得到|晚上吃啥|几点吃饭|待会儿再聊)", re.IGNORECASE)


def _pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _pcm16_to_float32(pcm_bytes: bytes) -> np.ndarray:
    if not pcm_bytes:
        return np.zeros((0,), dtype=np.float32)
    arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    return arr / 32768.0


def _rms_energy(pcm_bytes: bytes) -> float:
    if len(pcm_bytes) < 4:
        return 0.0
    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    return float(math.sqrt(float(np.mean(samples * samples)) + 1e-12))


def _cosine_sim(a: list[float] | np.ndarray, b: list[float] | np.ndarray) -> float:
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na < 1e-8 or nb < 1e-8:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def _get_gemini_key_and_base(cfg_store: ConfigStore) -> tuple[str, str]:
    cfg = cfg_store.load()
    eng = cfg.get("engine") or {}
    provs = cfg.get("providers") or {}
    keys = [k.strip() for k in (eng.get("geminiApiKeys") or []) if isinstance(k, str) and k.strip()]
    if keys:
        base = str(eng.get("geminiBaseUrl") or "https://generativelanguage.googleapis.com").rstrip("/")
        return keys[0], base
    gem = provs.get("gemini") or {}
    k2 = str(gem.get("apiKey") or "").strip()
    if k2:
        base = str(gem.get("baseUrl") or "https://generativelanguage.googleapis.com").rstrip("/")
        return k2, base
    return "", "https://generativelanguage.googleapis.com"


def _clean_json_schema_for_gemini(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip unsupported JSON-Schema keywords (like `default`) for Gemini Live function declarations."""
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in ("default", "additionalProperties", "$schema"):
            continue
        if isinstance(v, dict):
            out[k] = _clean_json_schema_for_gemini(v)
        elif isinstance(v, list):
            cleaned_list = [_clean_json_schema_for_gemini(x) if isinstance(x, dict) else x for x in v]
            if k == "enum":
                cleaned_list = [x for x in cleaned_list if x != ""]
            out[k] = cleaned_list
        else:
            out[k] = v
    return out


class VoiceRealtimeEngine:
    """Manages GameCraft's built-in dual-engine real-time voice + zero-mode context gate."""

    def __init__(
        self,
        *,
        config_store: ConfigStore,
        voice_adapter: VoiceAdapterEngine,
        broadcast: BroadcastFn,
    ) -> None:
        self.config_store = config_store
        self.voice_adapter = voice_adapter
        self._broadcast = broadcast

        # Live runtime state
        self._active_sessions: int = 0
        self._listening: bool = False
        self._speaking: bool = False
        self._gate_state: str = "idle"  # idle | guarding | hot_duplex | yielded
        self._hot_until: float = 0.0
        self._last_ai_spoke_at: float = 0.0
        self._last_transcript: dict[str, Any] | None = None

        # Rolling 15-second diarized context buffer (owner + bystander/phone speech)
        self._context_ring: deque[dict[str, Any]] = deque(maxlen=16)

        # Active 5-second silent Dynamic Island suggestion pill (medium confidence)
        self._active_suggestion: dict[str, Any] | None = None

        # Owner local voiceprint embedding (WeSpeaker / 3D-Speaker)
        self._owner_embedding: list[float] | None = self._load_voiceprint()

        # Lazy-loaded sherpa-onnx engines
        self._sherpa_asr: Any = None
        self._sherpa_spk: Any = None
        self._download_state: dict[str, Any] = {
            "downloading": False,
            "stage": "",
            "progress": 0,
            "error": "",
        }
        self._download_task: asyncio.Task[Any] | None = None

    # ------------------------------------------------------------------
    # Persistent Settings & Model Discovery
    # ------------------------------------------------------------------
    def _cfg(self) -> dict[str, Any]:
        raw = self.config_store.load().get("voiceRealtime")
        return dict(raw) if isinstance(raw, dict) else {}

    def get_settings(self) -> dict[str, Any]:
        c = self._cfg()
        key, _ = _get_gemini_key_and_base(self.config_store)
        engine = str(c.get("engine") or "fusion_auto").strip()
        if engine not in VALID_ENGINES:
            engine = "fusion_auto"
        listen_mode = str(c.get("listenMode") or "always_on").strip()
        if listen_mode not in VALID_LISTEN_MODES:
            listen_mode = "always_on"
        live_model = str(c.get("liveModel") or VALID_LIVE_MODELS[0]).strip()
        if live_model not in VALID_LIVE_MODELS:
            live_model = VALID_LIVE_MODELS[0]
        return {
            "engine": engine,
            "listenMode": listen_mode,
            "liveModel": live_model,
            "ttsVoice": str(c.get("ttsVoice") or DEFAULT_TTS_VOICE),
            "ttsEnabled": bool(c.get("ttsEnabled", True)),
            "useDecisionGate": bool(c.get("useDecisionGate", True)),
            "hasGeminiKey": bool(key),
            "voiceprintThreshold": float(c.get("voiceprintThreshold") or 0.44),
        }

    async def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        clean: dict[str, Any] = {}
        if "engine" in patch and patch["engine"] in VALID_ENGINES:
            clean["engine"] = patch["engine"]
        if "listenMode" in patch and patch["listenMode"] in VALID_LISTEN_MODES:
            clean["listenMode"] = patch["listenMode"]
        if "liveModel" in patch and patch["liveModel"] in VALID_LIVE_MODELS:
            clean["liveModel"] = patch["liveModel"]
        if "ttsVoice" in patch and str(patch["ttsVoice"]).strip():
            clean["ttsVoice"] = str(patch["ttsVoice"]).strip()
        if "ttsEnabled" in patch:
            clean["ttsEnabled"] = bool(patch["ttsEnabled"])
        if "useDecisionGate" in patch:
            clean["useDecisionGate"] = bool(patch["useDecisionGate"])
        if clean:
            self.config_store.update({"voiceRealtime": clean})
        st = self.status()
        await self._emit_ui({"type": "voice_live_status", "live": st})
        return st

    def _model_paths(self) -> dict[str, Path]:
        sv_dir = VOICE_MODELS_DIR / _SENSEVOICE_DIR_NAME
        return {
            "vad": VOICE_MODELS_DIR / _SILERO_FILE,
            "asr_model": sv_dir / "model.int8.onnx",
            "asr_tokens": sv_dir / "tokens.txt",
            "speaker": VOICE_MODELS_DIR / _SPEAKER_FILE,
        }

    def local_models_status(self) -> dict[str, Any]:
        paths = self._model_paths()
        vad_ok = paths["vad"].is_file()
        asr_ok = paths["asr_model"].is_file() and paths["asr_tokens"].is_file()
        spk_ok = paths["speaker"].is_file()
        sherpa_installed = False
        try:
            import sherpa_onnx  # noqa: F401
            sherpa_installed = True
        except Exception:
            sherpa_installed = False
        return {
            "sherpaInstalled": sherpa_installed,
            "vadReady": vad_ok,
            "senseVoiceReady": asr_ok,
            "speakerModelReady": spk_ok,
            "allReady": sherpa_installed and vad_ok and asr_ok and spk_ok,
            "downloading": bool(self._download_state["downloading"]),
            "downloadStage": self._download_state["stage"],
            "downloadProgress": int(self._download_state["progress"]),
            "downloadError": self._download_state["error"],
        }

    def status(self) -> dict[str, Any]:
        # Auto-expire silent suggestion pill after 7 seconds
        if self._active_suggestion and (time.time() - float(self._active_suggestion.get("createdAt") or 0)) > 7.5:
            self._active_suggestion = None
        ext_active = self.voice_adapter.external_voice_active()
        hot_rem = max(0, int(round(self._hot_until - time.monotonic()))) if self._gate_state == "hot_duplex" else 0
        eff_gate = "yielded" if ext_active else (self._gate_state if self._listening else "idle")
        return {
            "settings": self.get_settings(),
            "models": self.local_models_status(),
            "voiceprintEnrolled": bool(self._owner_embedding),
            "activeSessions": self._active_sessions,
            "listening": self._listening and not ext_active,
            "speaking": self._speaking,
            "gateState": eff_gate,
            "hotRemainingSec": hot_rem,
            "yieldedToExternal": ext_active,
            "externalClientName": self.voice_adapter.status().get("primaryClientName", "") if ext_active else "",
            "lastTranscript": self._last_transcript,
            "activeSuggestion": self._active_suggestion,
            "availableLiveModels": list(VALID_LIVE_MODELS),
        }

    async def _emit_ui(self, ev: dict[str, Any]) -> None:
        try:
            await self._broadcast(ev)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # On-Demand Local ONNX Model Downloader (Silero VAD + SenseVoice + 3D-Speaker)
    # ------------------------------------------------------------------
    async def start_model_download(self) -> dict[str, Any]:
        if self._download_task and not self._download_task.done():
            return self.local_models_status()
        self._download_state = {"downloading": True, "stage": "准备下载本地语音模型…", "progress": 2, "error": ""}
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
        self._download_task = asyncio.create_task(self._download_models_bg(), name="GAS-VoiceModelDL")
        return self.local_models_status()

    async def _download_file(self, client: httpx.AsyncClient, url: str, dest: Path, label: str, p_start: int, p_end: int) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        async with client.stream("GET", url, follow_redirects=True) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or 0)
            got = 0
            last_emit = 0.0
            with open(tmp, "wb") as fh:
                async for chunk in resp.aiter_bytes(chunk_size=131072):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    got += len(chunk)
                    now = time.monotonic()
                    if now - last_emit > 0.45:
                        last_emit = now
                        frac = (got / total) if total > 0 else 0.5
                        pct = int(p_start + (p_end - p_start) * min(1.0, frac))
                        self._download_state["stage"] = f"下载 {label} ({got // (1024 * 1024)}MB)"
                        self._download_state["progress"] = pct
                        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
        tmp.replace(dest)

    async def _download_models_bg(self) -> None:
        VOICE_MODELS_DIR.mkdir(parents=True, exist_ok=True)
        paths = self._model_paths()
        net_cfg = self.config_store.load().get("network") or {}
        try:
            async with create_async_http_client(network_cfg=net_cfg, timeout=300.0) as client:
                if not paths["vad"].is_file():
                    self._download_state["stage"] = "下载 Silero VAD (2MB)…"
                    await self._emit_ui({"type": "voice_live_status", "live": self.status()})
                    await self._download_file(client, _SILERO_VAD_URL, paths["vad"], "Silero VAD", 5, 15)

                if not paths["speaker"].is_file():
                    self._download_state["stage"] = "下载 3D-Speaker 声纹模型 (28MB)…"
                    await self._emit_ui({"type": "voice_live_status", "live": self.status()})
                    await self._download_file(client, _SPEAKER_EMB_URL, paths["speaker"], "3D-Speaker 声纹", 16, 35)

                if not (paths["asr_model"].is_file() and paths["asr_tokens"].is_file()):
                    tar_dest = VOICE_MODELS_DIR / f"{_SENSEVOICE_DIR_NAME}.tar.bz2"
                    self._download_state["stage"] = "下载 SenseVoice 中英双语识别 (160MB)…"
                    await self._emit_ui({"type": "voice_live_status", "live": self.status()})
                    await self._download_file(client, _SENSEVOICE_TAR_URL, tar_dest, "SenseVoice 双语模型", 36, 90)
                    self._download_state["stage"] = "解压 SenseVoice 模型…"
                    self._download_state["progress"] = 92
                    await self._emit_ui({"type": "voice_live_status", "live": self.status()})

                    def _extract() -> None:
                        with tarfile.open(tar_dest, "r:bz2") as tf:
                            base = VOICE_MODELS_DIR.resolve()
                            for mem in tf.getmembers():
                                target = (base / mem.name).resolve()
                                if base not in target.parents and target != base:
                                    continue
                                tf.extract(mem, VOICE_MODELS_DIR)
                        tar_dest.unlink(missing_ok=True)

                    await asyncio.to_thread(_extract)

            self._download_state = {"downloading": False, "stage": "本地语音模型已全部就绪", "progress": 100, "error": ""}
            self._sherpa_asr = None
            self._sherpa_spk = None
        except Exception as exc:
            self._download_state = {"downloading": False, "stage": "", "progress": 0, "error": str(exc)[:180]}
        finally:
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})

    # ------------------------------------------------------------------
    # Local Voiceprint Enrollment & Speaker Diarization (WeSpeaker / 3D-Speaker)
    # ------------------------------------------------------------------
    def _load_voiceprint(self) -> list[float] | None:
        try:
            if VOICEPRINT_PATH.is_file():
                d = json.loads(VOICEPRINT_PATH.read_text(encoding="utf-8"))
                emb = d.get("embedding")
                if isinstance(emb, list) and len(emb) >= 64:
                    return [float(x) for x in emb]
        except Exception:
            pass
        return None

    def _ensure_speaker_extractor(self) -> Any:
        if self._sherpa_spk is not None:
            return self._sherpa_spk
        p = self._model_paths()["speaker"]
        if not p.is_file():
            return None
        try:
            import sherpa_onnx

            cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(p),
                num_threads=2,
                debug=False,
                provider="cpu",
            )
            self._sherpa_spk = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
            return self._sherpa_spk
        except Exception:
            return None

    def _compute_embedding_sync(self, pcm_bytes: bytes) -> list[float] | None:
        ext = self._ensure_speaker_extractor()
        if ext is None or len(pcm_bytes) < 6400:  # < 0.2s
            return None
        samples = _pcm16_to_float32(pcm_bytes)
        stream = ext.create_stream()
        stream.accept_waveform(16000, samples.tolist())
        stream.input_finished()
        if not ext.is_ready(stream):
            return None
        emb = ext.compute(stream)
        return [float(x) for x in emb]

    async def enroll_owner_voiceprint(self, pcm_bytes: bytes) -> dict[str, Any]:
        """Enroll 3-6 seconds of owner 16kHz Int16 PCM into local speaker verification profile."""
        if not self._model_paths()["speaker"].is_file():
            return {
                "ok": False,
                "error": "尚未下载本地 3D-Speaker 声纹模型，请先点击「下载本地语音模型」后再录入 5 秒声纹。",
            }
        emb = await asyncio.to_thread(self._compute_embedding_sync, pcm_bytes)
        if not emb:
            return {"ok": False, "error": "录音太短或未检测到清晰人声，请靠近麦克风正常说 3~5 秒。"}
        self._owner_embedding = emb
        VOICEPRINT_PATH.parent.mkdir(parents=True, exist_ok=True)
        VOICEPRINT_PATH.write_text(
            json.dumps({"embedding": emb, "enrolledAt": int(time.time()), "dim": len(emb)}, ensure_ascii=False),
            encoding="utf-8",
        )
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
        return {"ok": True, "dim": len(emb), "spokenSummary": "主人声纹已录入锁定，现在起闲聊和手机外放都会自动区分。"}

    async def clear_owner_voiceprint(self) -> dict[str, Any]:
        self._owner_embedding = None
        try:
            VOICEPRINT_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
        return {"ok": True}

    async def identify_speaker(self, pcm_bytes: bytes) -> tuple[str, float]:
        """Return `(speaker_label, similarity)` where speaker_label is `'owner'` or `'other'`."""
        if not self._owner_embedding:
            return ("owner", 1.0)
        emb = await asyncio.to_thread(self._compute_embedding_sync, pcm_bytes)
        if not emb:
            return ("owner", 0.5)
        sim = _cosine_sim(emb, self._owner_embedding)
        thresh = float(self.get_settings().get("voiceprintThreshold", 0.44))
        return ("owner" if sim >= thresh else "other", round(sim, 3))

    # ------------------------------------------------------------------
    # Local SenseVoice-Small ASR (<120ms) + Instant Multimodal Flash Fallback
    # ------------------------------------------------------------------
    def _ensure_sensevoice(self) -> Any:
        if self._sherpa_asr is not None:
            return self._sherpa_asr
        paths = self._model_paths()
        if not (paths["asr_model"].is_file() and paths["asr_tokens"].is_file()):
            return None
        try:
            import sherpa_onnx

            self._sherpa_asr = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(paths["asr_model"]),
                tokens=str(paths["asr_tokens"]),
                num_threads=4,
                use_itn=True,
                debug=False,
                language="auto",
            )
            return self._sherpa_asr
        except Exception:
            return None

    def _transcribe_local_sync(self, pcm_bytes: bytes) -> tuple[str, str]:
        rec = self._ensure_sensevoice()
        if rec is None:
            return ("", "")
        samples = _pcm16_to_float32(pcm_bytes)
        stream = rec.create_stream()
        stream.accept_waveform(16000, samples.tolist())
        rec.decode_stream(stream)
        res = stream.result
        text = str(getattr(res, "text", "") or "").strip()
        emotion = str(getattr(res, "emotion", "") or "").strip()
        return (text, emotion)

    async def transcribe_pcm(self, pcm_bytes: bytes) -> tuple[str, str, str]:
        """Return `(text, emotion, backend_used)` using local SenseVoice first, Gemini multimodal fallback second."""
        if self._model_paths()["asr_model"].is_file():
            txt, emo = await asyncio.to_thread(self._transcribe_local_sync, pcm_bytes)
            if txt:
                return (txt, emo, "sensevoice_local")

        # Instant zero-download fallback using user's Gemini Flash-Lite multimodal audio understanding!
        key, base = _get_gemini_key_and_base(self.config_store)
        if not key or len(pcm_bytes) < 3200:
            return ("", "", "none")
        wav_b64 = base64.b64encode(_pcm16_to_wav_bytes(pcm_bytes, 16000)).decode("ascii")
        net_cfg = self.config_store.load().get("network") or {}
        try:
            async with create_async_http_client(network_cfg=net_cfg, timeout=10.0) as client:
                r = await client.post(
                    f"{base}/v1beta/models/gemini-2.5-flash-lite:generateContent",
                    params={"key": key},
                    json={
                        "contents": [
                            {
                                "role": "user",
                                "parts": [
                                    {"inlineData": {"mimeType": "audio/wav", "data": wav_b64}},
                                    {
                                        "text": (
                                            "逐字精准转写这段音频（支持中英文混说，只输出转写文本本身；"
                                            "如果只是背景噪音或无人声则输出空字符串）。"
                                        )
                                    },
                                ],
                            }
                        ],
                        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 120},
                    },
                )
                if r.status_code == 200:
                    parts = (((r.json().get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
                    txt = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
                    if txt and txt not in ("空", "无", "(无)", "[无]"):
                        return (txt, "NEUTRAL", "gemini_audio_fast")
        except Exception:
            pass
        return ("", "", "none")

    # ------------------------------------------------------------------
    # Zero-Mode Diarized Ambient Context Gate (`gemini-decision-2` + Fallback)
    # ------------------------------------------------------------------
    def _record_context(self, speaker: str, text: str, emotion: str = "") -> None:
        now = time.time()
        self._context_ring.append({"speaker": speaker, "text": text[:160], "emotion": emotion, "at": now})
        # Prune entries older than 20s
        while self._context_ring and (now - self._context_ring[0]["at"]) > 20.0:
            self._context_ring.popleft()

    def _format_context_for_gate(self, current_text: str, emotion: str = "") -> str:
        now = time.time()
        st = self.voice_adapter.status()
        prop = st.get("activeProposal")
        lines = []
        if now - self._last_ai_spoke_at <= 18.0:
            lines.append(f"[对话热态]: GameCraft AI 在 {int(now - self._last_ai_spoke_at)} 秒前刚向主人发问或回复过。")
        if prop:
            opts = " / ".join(f"{o['key']}:{o['title']}" for o in (prop.get("options") or [])[:3])
            lines.append(f"[画布当前打开方案台]: {opts}")
        if st.get("pendingApprovals"):
            lines.append(f"[灵动岛正等待确认]: {st['pendingApprovals'][0].get('title')}")
        if self._active_suggestion and (now - float(self._active_suggestion.get("createdAt") or 0)) <= 7.5:
            lines.append(f"[灵动岛刚浮出无声建议]: {self._active_suggestion.get('label')}")

        recent = [x for x in list(self._context_ring)[:-1] if (now - x["at"]) <= 15.0]
        if recent:
            lines.append("[过去15秒环境对话记录]:")
            for x in recent[-5:]:
                who = "[主人]" if x["speaker"] == "owner" else "[旁人/手机外放]"
                lines.append(f"  {who}: {x['text']}")

        emo_str = f" (语气:{emotion})" if emotion and emotion != "NEUTRAL" else ""
        lines.append(f"[主人刚刚说完]{emo_str}: {current_text}")
        return "\n".join(lines)

    async def evaluate_ambient_gate(
        self,
        utterance: str,
        *,
        emotion: str = "",
        force_addressed: bool = False,
    ) -> dict[str, Any]:
        """Zero-Mode Per-Utterance Gate powered by `gemini-decision-2` (zero output tokens!)."""
        text = (utterance or "").strip()
        if not text:
            return {"decision": "ignore", "confidence": 1.0, "route": "observe", "choice": "none"}

        now = time.time()
        # Instant hot-path for pending silent suggestion affirmation ("嗯 / 调吧")
        if self._active_suggestion and (now - float(self._active_suggestion.get("createdAt") or 0)) <= 7.5:
            if _AFFIRM_RE.match(text):
                return {
                    "decision": "execute",
                    "confidence": 0.99,
                    "route": "accept_suggestion",
                    "choice": "none",
                    "source": "hot_suggestion",
                }

        # Instant hard-stop / undo / choice hot-paths when forced (PTT) or hot-turn
        if force_addressed:
            route = self._heuristic_route(text)
            return {
                "decision": "execute",
                "confidence": 0.98,
                "route": route["route"],
                "choice": route["choice"],
                "source": "ptt_direct",
            }

        key, base = _get_gemini_key_and_base(self.config_store)
        if key and self.get_settings().get("useDecisionGate", True):
            ctx_input = self._format_context_for_gate(text, emotion)
            body = {
                "model": "gemini-decision-2",
                "input": ctx_input,
                "questions": {
                    "gate": {
                        "type": "choice",
                        "instructions": (
                            "Decide whether [主人刚刚说完] is addressing the GameCraft game-dev AI assistant "
                            "(consider whether [主人] is replying to [旁人/手机外放] on a phone call or talking to a stream audience, "
                            "even if game terms appear casually)."
                        ),
                        "criteria": {
                            "execute": "Clearly giving a command, edit, choice (A/B/C), stop/undo, or answering GameCraft AI's question.",
                            "suggest": "Muttering or thinking aloud about a visual/gameplay flaw in the game without directly commanding AI.",
                            "ignore": "Replying to [旁人/手机外放], phone call conversation, talking to viewers/friends, or unrelated chatter.",
                        },
                    },
                    "route": {
                        "type": "choice",
                        "instructions": "If addressed to GameCraft AI, which primary action best fits?",
                        "criteria": {
                            "explore_intent": "Vague/open aesthetic, mood, or gameplay idea needing 2-3 options on Canvas.",
                            "refine_proposal": "Picking, previewing, tweaking, or committing option A/B/C on an open proposal deck.",
                            "tune_live": "Direct live adjustment to lighting, fog, warmth, brightness, time of day, object scale/grounding, or config value.",
                            "direct_view": "Switching between Studio/Canvas view, capturing screenshot, or toggling before/after compare.",
                            "steer_or_stop": "Stopping, undoing, reverting, approving/rejecting confirmation, or steering a running task.",
                            "dispatch": "Clear concrete request to build/code/model a specific game feature or asset.",
                        },
                    },
                    "choice_key": {
                        "type": "choice",
                        "instructions": "If picking or previewing an option on the proposal deck, which key?",
                        "criteria": {
                            "A": "Option A or first option.",
                            "B": "Option B or second option.",
                            "C": "Option C or third option.",
                            "none": "No option key specified.",
                        },
                    },
                },
            }
            net_cfg = self.config_store.load().get("network") or {}
            try:
                async with create_async_http_client(network_cfg=net_cfg, timeout=8.0) as client:
                    r = await client.post(
                        f"{base}/v1beta/decisions",
                        headers={"x-goog-api-key": key},
                        json=body,
                    )
                    if r.status_code == 200:
                        ans = r.json().get("answers") or {}
                        g = ans.get("gate") or {}
                        rt = ans.get("route") or {}
                        ck = ans.get("choice_key") or {}
                        probs = g.get("probabilities") or {}
                        p_exec = float(probs.get("execute") or 0.0)
                        p_sugg = float(probs.get("suggest") or 0.0)
                        p_ign = float(probs.get("ignore") or 0.0)
                        if p_ign >= 0.55:
                            decision = "ignore"
                            conf = p_ign
                        elif p_exec >= 0.62:
                            decision = "execute"
                            conf = p_exec
                        elif p_sugg + p_exec >= 0.48:
                            decision = "suggest"
                            conf = max(p_sugg, p_exec)
                        else:
                            decision = "ignore"
                            conf = p_ign
                        return {
                            "decision": decision,
                            "confidence": round(conf, 3),
                            "probabilities": probs,
                            "route": str(rt.get("choice") or "explore_intent"),
                            "choice": str(ck.get("choice") or "none"),
                            "source": "gemini-decision-2",
                        }
            except Exception:
                pass

        # Fast offline heuristic fallback
        if _BYSTANDER_HINT_RE.search(text):
            return {"decision": "ignore", "confidence": 0.9, "route": "observe", "choice": "none", "source": "heuristic"}
        # If bystander spoke <5s ago and utterance is short conversational reply without command/visual cues
        has_recent_other = any(x["speaker"] == "other" and (now - x["at"]) < 5.0 for x in self._context_ring)
        if has_recent_other and not re.search(r"(帮我|把|切|选|停|撤回|调|改|加|建|工坊|gamecraft|画面|光线|太暗|太亮|有点暗|有点亮)", text, re.IGNORECASE):
            return {"decision": "ignore", "confidence": 0.82, "route": "observe", "choice": "none", "source": "heuristic"}
        hr = self._heuristic_route(text)
        # Muttering detection ("感觉有点..." without imperative verb) -> suggest!
        if re.search(r"^(感觉|好像|觉得|有点|看着)", text) and not re.search(r"(帮我|把|给我|切|选|调|改|加)", text):
            return {"decision": "suggest", "confidence": 0.65, "route": hr["route"], "choice": hr["choice"], "source": "heuristic"}
        return {"decision": "execute", "confidence": 0.85, "route": hr["route"], "choice": hr["choice"], "source": "heuristic"}

    def _heuristic_route(self, text: str) -> dict[str, str]:
        choice = "none"
        if _CHOICE_A_RE.search(text):
            choice = "A"
        elif _CHOICE_B_RE.search(text):
            choice = "B"
        elif _CHOICE_C_RE.search(text):
            choice = "C"

        if _STOP_RE.search(text) or _UNDO_RE.search(text) or _APPROVE_RE.search(text) or _REJECT_RE.search(text):
            return {"route": "steer_or_stop", "choice": choice}
        if choice != "none" and self.voice_adapter.status().get("activeProposal"):
            return {"route": "refine_proposal", "choice": choice}
        if _VIEW_RE.search(text):
            return {"route": "direct_view", "choice": choice}
        if _TUNE_RE.search(text) and not re.search(r"(方案|几个方向|梦幻|宫崎骏|童话|好玩|互动)", text):
            return {"route": "tune_live", "choice": choice}
        if re.search(r"(感觉|好像|想要|不够|太干|太闷|冷清|宫崎骏|梦幻|童话|好玩|互动|什么方向|不知道)", text):
            return {"route": "explore_intent", "choice": choice}
        return {"route": "dispatch", "choice": choice}

    # ------------------------------------------------------------------
    # Execute Routed Intent -> VoiceAdapter 9 Primitives
    # ------------------------------------------------------------------
    async def execute_routed_utterance(
        self,
        utterance: str,
        gate_verdict: dict[str, Any],
    ) -> dict[str, Any]:
        route = str(gate_verdict.get("route") or "explore_intent")
        choice = str(gate_verdict.get("choice") or "none")
        text = utterance.strip()

        if route == "accept_suggestion" and self._active_suggestion:
            sug = self._active_suggestion
            self._active_suggestion = None
            await self._emit_ui({"type": "voice_live_suggestion", "suggestion": None})
            return await self.execute_routed_utterance(
                str(sug.get("utterance") or text),
                {"route": sug.get("route") or "explore_intent", "choice": sug.get("choice") or "none"},
            )

        # Call VoiceAdapter marked as builtin so it doesn't self-suppress built-in mic!
        self.voice_adapter.touch_client(client_name="GameCraft 内置语音", transport="ws", client_id="builtin:island", builtin=True)

        if route == "steer_or_stop":
            if _STOP_RE.search(text):
                act = "stop"
            elif _UNDO_RE.search(text):
                act = "undo"
            elif _APPROVE_RE.search(text):
                act = "approve"
            elif _REJECT_RE.search(text):
                act = "reject"
            else:
                act = "steer"
            return await self.voice_adapter.call_tool(
                "gamecraft_voice_steer_or_stop",
                {"action": act, "message": text},
                client_name="GameCraft 内置语音",
                transport="ws",
                client_id="builtin:island",
            )

        if route == "refine_proposal":
            mode = "commit" if _COMMIT_RE.search(text) else ("preview" if _PREVIEW_RE.search(text) or choice != "none" else "refine")
            want_imgs = bool(re.search(r"(画图|效果图|出图|概念图|看看图)", text))
            return await self.voice_adapter.call_tool(
                "gamecraft_voice_refine_or_commit",
                {
                    "choice": "" if choice == "none" else choice,
                    "tweaks": text,
                    "mode": mode,
                    "want_images": want_imgs,
                    "user_confirmed": mode == "commit",
                },
                client_name="GameCraft 内置语音",
                transport="ws",
                client_id="builtin:island",
            )

        if route == "tune_live":
            return await self.voice_adapter.call_tool(
                "gamecraft_voice_tune_live",
                {"category": "lighting", "action": "delta", "tweaks": text},
                client_name="GameCraft 内置语音",
                transport="ws",
                client_id="builtin:island",
            )

        if route == "direct_view":
            pane = "canvas" if "画布" in text or "canvas" in text.lower() else ("spatial" if "实机" in text or "studio" in text.lower() else "")
            cap = "current" if re.search(r"(抓拍|拍一张|截一张|capture)", text, re.IGNORECASE) else ""
            return await self.voice_adapter.call_tool(
                "gamecraft_voice_direct_view",
                {"pane": pane, "capture_preset": cap},
                client_name="GameCraft 内置语音",
                transport="ws",
                client_id="builtin:island",
            )

        if route == "dispatch":
            return await self.voice_adapter.call_tool(
                "gamecraft_voice_dispatch",
                {"instruction": text, "user_confirmed": False},
                client_name="GameCraft 内置语音",
                transport="ws",
                client_id="builtin:island",
            )

        # Default: explore_intent (safe, visual, fast A/B/C divergence!)
        want_imgs = bool(re.search(r"(画图|效果图|出图|概念图|画几张)", text))
        return await self.voice_adapter.call_tool(
            "gamecraft_voice_explore_intent",
            {"utterance": text, "want_images": want_imgs},
            client_name="GameCraft 内置语音",
            transport="ws",
            client_id="builtin:island",
        )

    async def process_local_utterance(
        self,
        *,
        text: str,
        speaker: str = "owner",
        similarity: float = 1.0,
        emotion: str = "",
        force_addressed: bool = False,
        send_ws: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """Full zero-mode pipeline for one speech segment: diarize -> decision-2 gate -> act/suggest/ignore -> TTS."""
        clean = (text or "").strip()
        if not clean:
            return {"decision": "ignore", "spokenSummary": ""}

        self._record_context(speaker, clean, emotion)
        self._last_transcript = {
            "speaker": speaker,
            "similarity": similarity,
            "text": clean,
            "emotion": emotion,
            "at": int(time.time()),
        }

        # Non-owner (phone speaker / bystander) is NEVER executed — only kept in 15s context ring!
        if speaker != "owner":
            out = {
                "decision": "ignore",
                "reason": "non_owner_voiceprint",
                "speaker": speaker,
                "similarity": similarity,
                "text": clean,
                "spokenSummary": "",
            }
            if send_ws:
                await send_ws({"type": "transcript", **self._last_transcript, "decision": "ignore", "reason": "旁人声纹已忽略"})
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})
            return out

        verdict = await self.evaluate_ambient_gate(clean, emotion=emotion, force_addressed=force_addressed)
        decision = verdict["decision"]
        self._last_transcript["decision"] = decision
        self._last_transcript["confidence"] = verdict.get("confidence", 0)
        self._last_transcript["gateSource"] = verdict.get("source", "")

        if send_ws:
            await send_ws(
                {
                    "type": "transcript",
                    **self._last_transcript,
                    "decision": decision,
                    "confidence": verdict.get("confidence", 0),
                    "gateSource": verdict.get("source", ""),
                }
            )

        # Low confidence -> 100% silent ignore!
        if decision == "ignore":
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})
            return {"decision": "ignore", "verdict": verdict, "text": clean, "spokenSummary": ""}

        # Medium confidence -> 5-second Silent Liquid Glass Suggestion Pill on Dynamic Island (NO voice interruption!)
        if decision == "suggest":
            short_lbl = clean[:18] + ("…" if len(clean) > 18 else "")
            sug = {
                "id": f"vs_{uuid.uuid4().hex[:8]}",
                "label": f"要处理「{short_lbl}」吗？",
                "utterance": clean,
                "route": verdict.get("route") or "explore_intent",
                "choice": verdict.get("choice") or "none",
                "confidence": verdict.get("confidence", 0.6),
                "createdAt": time.time(),
            }
            self._active_suggestion = sug
            await self._emit_ui({"type": "voice_live_suggestion", "suggestion": sug})
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})
            if send_ws:
                await send_ws({"type": "suggestion", "suggestion": sug})
            return {"decision": "suggest", "suggestion": sug, "verdict": verdict, "spokenSummary": ""}

        # High confidence -> Execute & Speak back via Edge-TTS!
        self._active_suggestion = None
        await self._emit_ui({"type": "voice_live_suggestion", "suggestion": None})
        res = await self.execute_routed_utterance(clean, verdict)
        spoken = sanitize_spoken_summary(str(res.get("spokenSummary") or "已处理完成。"))
        self._last_ai_spoke_at = time.time()

        if send_ws:
            await send_ws({"type": "reply", "spokenSummary": spoken, "result": res, "verdict": verdict})
            if self.get_settings().get("ttsEnabled", True) and spoken:
                mp3_b64 = await self.synthesize_edge_tts_b64(spoken)
                if mp3_b64:
                    await send_ws({"type": "tts_audio", "mime": "audio/mpeg", "data": mp3_b64, "text": spoken})

        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
        return {"decision": "execute", "spokenSummary": spoken, "result": res, "verdict": verdict}

    async def accept_active_suggestion(self, suggestion_id: str = "") -> dict[str, Any]:
        sug = self._active_suggestion
        if not sug or (suggestion_id and sug.get("id") != suggestion_id):
            return {"ok": False, "error": "Suggestion expired"}
        self._active_suggestion = None
        await self._emit_ui({"type": "voice_live_suggestion", "suggestion": None})
        res = await self.execute_routed_utterance(
            str(sug.get("utterance") or ""),
            {"route": sug.get("route") or "explore_intent", "choice": sug.get("choice") or "none"},
        )
        self._last_ai_spoke_at = time.time()
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
        return {"ok": True, "result": res, "spokenSummary": res.get("spokenSummary", "")}

    # ------------------------------------------------------------------
    # Edge-TTS Neural Voice Synthesis (Zero-Cost, <300ms, CN+EN Bilingual)
    # ------------------------------------------------------------------
    async def synthesize_edge_tts_b64(self, text: str) -> str:
        clean = sanitize_spoken_summary(text, max_chars=120)
        if not clean:
            return ""
        voice = str(self.get_settings().get("ttsVoice") or DEFAULT_TTS_VOICE)
        proxy_cfg = resolve_proxy_settings(self.config_store.load().get("network"))
        proxy_url = proxy_cfg.get("effectiveProxy") or None
        try:
            import edge_tts

            comm = edge_tts.Communicate(clean, voice, proxy=proxy_url)
            buf = bytearray()
            async for chunk in comm.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    buf.extend(chunk["data"])
            return base64.b64encode(bytes(buf)).decode("ascii") if buf else ""
        except Exception:
            return ""

    # ------------------------------------------------------------------
    # WebSocket Live Session Runner (`fusion_auto` | `local_hybrid` | `gemini_live`)
    # ------------------------------------------------------------------
    async def handle_live_websocket(self, websocket: Any) -> None:
        await websocket.accept()
        self._active_sessions += 1
        self._listening = True
        settings = self.get_settings()
        engine = settings["engine"]
        self._gate_state = "hot_duplex" if engine == "gemini_live" else "guarding"
        self._hot_until = 0.0
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})

        try:
            await websocket.send_json({"type": "ready", "status": self.status()})
            if engine == "fusion_auto" and settings["hasGeminiKey"]:
                await self._run_fusion_auto_bridge(websocket, settings)
            elif engine == "gemini_live" and settings["hasGeminiKey"]:
                await self._run_gemini_live_bridge(websocket, settings)
            else:
                await self._run_local_hybrid_bridge(websocket, settings)
        except Exception as exc:
            try:
                await websocket.send_json({"type": "error", "message": str(exc)[:220]})
            except Exception:
                pass
        finally:
            self._active_sessions = max(0, self._active_sessions - 1)
            if self._active_sessions == 0:
                self._listening = False
                self._speaking = False
                self._gate_state = "idle"
                self._hot_until = 0.0
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})

    def _is_instant_hot_command(self, text: str, verdict: dict[str, Any]) -> bool:
        """Ultra-short deterministic commands (<0.4s local execution, zero cloud Live round-trip!)."""
        route = str(verdict.get("route") or "")
        choice = str(verdict.get("choice") or "none")
        if route == "steer_or_stop" and (_STOP_RE.search(text) or _UNDO_RE.search(text) or _APPROVE_RE.search(text) or _REJECT_RE.search(text)):
            return True
        if route == "direct_view" and len(text) <= 18:
            return True
        if route == "refine_proposal" and choice != "none" and len(text) <= 18 and not _COMMIT_RE.search(text):
            return True
        if route == "accept_suggestion":
            return True
        return False

    def _build_gemini_live_setup(self, settings: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        key, base = _get_gemini_key_and_base(self.config_store)
        ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
        live_url = f"{ws_base}/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key={key}"
        model_name = f"models/{settings['liveModel']}"

        proxy_cfg = resolve_proxy_settings(self.config_store.load().get("network"))
        eff_proxy = proxy_cfg.get("effectiveProxy") or ""
        if eff_proxy:
            os.environ["HTTPS_PROXY"] = eff_proxy
            os.environ["HTTP_PROXY"] = eff_proxy

        fn_decls = [
            {
                "name": t["name"],
                "description": t["description"],
                "parameters": _clean_json_schema_for_gemini(t["inputSchema"]),
            }
            for t in VOICE_MCP_TOOL_SPECS
        ]
        fn_decls.append(
            {
                "name": "voice_noop_ignore",
                "description": "Call silently when background chatter, phone call, or bystander conversation is NOT addressed to GameCraft AI.",
                "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}},
            }
        )
        system_inst = (
            "你是 GameCraft（造梦工坊）的原生实时游戏开发语音搭档，正在陪伴用户边看实机画面边开发 Roblox/3D 游戏。\n"
            "【核心纪律】：\n"
            "1. 默认零模式防打扰：如果你听到用户在打电话、和旁人聊天、或对着观众解说（哪怕提到游戏词汇），立刻静默调用 `voice_noop_ignore`，绝对不要出声打断。\n"
            "2. 用户说出模糊感觉（如不够梦幻、太冷清、想加好玩互动）时，先调用 `gamecraft_voice_explore_intent` 在画布铺出 A/B/C 方案，用 1~2 句自然口语引导用户边看边挑。\n"
            "3. 用户要调光影、改大小、切视图、急停、撤回或确认时，直接调对应 `gamecraft_voice_*` 工具；口播回复严格控制在 1~2 句轻松自然的中文，绝不念文件路径、代码或 JSON。"
        )
        setup_msg = {
            "setup": {
                "model": model_name,
                "generationConfig": {"responseModalities": ["AUDIO"]},
                "systemInstruction": {"parts": [{"text": system_inst}]},
                "tools": [{"functionDeclarations": fn_decls}],
            }
        }
        return live_url, setup_msg, bool(eff_proxy)

    async def _run_fusion_auto_bridge(self, websocket: Any, settings: dict[str, Any]) -> None:
        """Fused Super-Engine:
        1) Guarding state (0 idle cloud audio cost): Local VAD + 3D-Speaker voiceprint + SenseVoice + gemini-decision-2.
           - `ignore` -> silent
           - `suggest` -> 5s silent Dynamic Island Liquid Glass pill
           - `execute` (instant hot command) -> <0.4s local execution + Edge-TTS
           - `execute` (conversation / creative / complex) -> opens Gemini 4 Live + 20s Full-Duplex Hot Window!
        2) Hot Duplex state (20s rolling window): raw 16kHz PCM streams directly to Gemini 4 Live (0ms extra lag,
           real-time barge-in & native 24kHz voice), auto-closing back to Guarding after 20s silence OR bystander voiceprint!
        """
        pcm_buf = bytearray()
        hot_spk_buf = bytearray()
        in_speech = False
        silence_frames = 0
        speech_frames = 0
        ptt_active = False
        listen_mode = settings.get("listenMode", "always_on")

        gws: Any = None
        gws_reader_task: asyncio.Task[Any] | None = None
        hot_guard_task: asyncio.Task[Any] | None = None

        async def _send(msg: dict[str, Any]) -> None:
            await websocket.send_json(msg)

        async def _set_gate(state: str, hot_sec: float = 0.0) -> None:
            self._gate_state = state
            self._hot_until = (time.monotonic() + hot_sec) if state == "hot_duplex" and hot_sec > 0 else 0.0
            await _send(
                {
                    "type": "gate_state",
                    "gateState": state,
                    "hotRemainingSec": int(round(hot_sec)) if state == "hot_duplex" else 0,
                    "liveModel": settings["liveModel"],
                }
            )
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})

        async def _close_hot_live(reason: str = "idle_timeout") -> None:
            nonlocal gws, gws_reader_task
            t = gws_reader_task
            gws_reader_task = None
            if t and not t.done():
                t.cancel()
            ws_live = gws
            gws = None
            hot_spk_buf.clear()
            if self._gate_state == "hot_duplex":
                await _set_gate("guarding", 0.0)
                await _send({"type": "hot_window_closed", "reason": reason})
            if ws_live is not None:
                async def _bg_close(conn: Any) -> None:
                    try:
                        await asyncio.wait_for(conn.close(), timeout=0.6)
                    except Exception:
                        pass

                asyncio.create_task(_bg_close(ws_live), name="GAS-FusionLiveClose")

        async def _open_hot_live(opening_utterance: str = "") -> bool:
            nonlocal gws, gws_reader_task
            if gws is not None:
                self._hot_until = time.monotonic() + HOT_DUPLEX_WINDOW_SEC
                if opening_utterance:
                    try:
                        await gws.send(
                            json.dumps(
                                {
                                    "clientContent": {
                                        "turns": [{"role": "user", "parts": [{"text": opening_utterance}]}],
                                        "turnComplete": True,
                                    }
                                }
                            )
                        )
                    except Exception:
                        await _close_hot_live("send_error")
                        return False
                await _set_gate("hot_duplex", HOT_DUPLEX_WINDOW_SEC)
                return True

            live_url, setup_msg, use_proxy = self._build_gemini_live_setup(settings)
            try:
                ws_live = await websockets.connect(
                    live_url,
                    proxy=use_proxy,
                    open_timeout=10,
                    max_size=8 * 1024 * 1024,
                )
                await ws_live.send(json.dumps(setup_msg))
                await asyncio.wait_for(ws_live.recv(), timeout=10.0)
            except Exception:
                return False

            gws = ws_live
            await _set_gate("hot_duplex", HOT_DUPLEX_WINDOW_SEC)
            await _send({"type": "gemini_live_connected", "model": settings["liveModel"], "fusionHot": True})

            async def _read_gemini() -> None:
                try:
                    async for raw in ws_live:
                        txt = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                        try:
                            payload = json.loads(txt)
                        except ValueError:
                            continue
                        sc = payload.get("serverContent")
                        if isinstance(sc, dict):
                            if sc.get("interrupted"):
                                await _send({"type": "interrupted"})
                            mt = sc.get("modelTurn")
                            if isinstance(mt, dict):
                                for part in mt.get("parts") or []:
                                    inl = part.get("inlineData") if isinstance(part, dict) else None
                                    if isinstance(inl, dict) and inl.get("data"):
                                        self._last_ai_spoke_at = time.time()
                                        self._hot_until = time.monotonic() + HOT_DUPLEX_WINDOW_SEC
                                        await _send(
                                            {
                                                "type": "pcm24_audio",
                                                "mime": inl.get("mimeType") or "audio/pcm;rate=24000",
                                                "data": inl["data"],
                                            }
                                        )
                        tc = payload.get("toolCall")
                        if isinstance(tc, dict):
                            self._hot_until = time.monotonic() + HOT_DUPLEX_WINDOW_SEC
                            fresps = []
                            for fc in tc.get("functionCalls") or []:
                                fc_id = str(fc.get("id") or "")
                                fc_name = str(fc.get("name") or "")
                                fc_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                                if fc_name == "voice_noop_ignore":
                                    fresps.append({"id": fc_id, "name": fc_name, "response": {"ignored": True}})
                                    continue
                                self.voice_adapter.touch_client(
                                    client_name="GameCraft 融合语音",
                                    transport="ws",
                                    client_id="builtin:fusion",
                                    builtin=True,
                                )
                                res = await self.voice_adapter.call_tool(
                                    fc_name,
                                    fc_args,
                                    client_name="GameCraft 融合语音",
                                    transport="ws",
                                    client_id="builtin:fusion",
                                )
                                res.pop("_mcpImageBase64", None)
                                res.pop("_mcpImageMime", None)
                                fresps.append({"id": fc_id, "name": fc_name, "response": res})
                                await _send({"type": "tool_executed", "tool": fc_name, "result": res})
                            if fresps:
                                await ws_live.send(json.dumps({"toolResponse": {"functionResponses": fresps}}))
                except asyncio.CancelledError:
                    pass
                except Exception:
                    await _close_hot_live("upstream_closed")

            gws_reader_task = asyncio.create_task(_read_gemini(), name="GAS-FusionLiveReader")
            if opening_utterance:
                try:
                    await ws_live.send(
                        json.dumps(
                            {
                                "clientContent": {
                                    "turns": [{"role": "user", "parts": [{"text": opening_utterance}]}],
                                    "turnComplete": True,
                                }
                            }
                        )
                    )
                except Exception:
                    await _close_hot_live("opening_send_err")
                    return False
            return True

        async def _hot_idle_watchdog() -> None:
            try:
                while True:
                    await asyncio.sleep(1.0)
                    if self.voice_adapter.external_voice_active() and gws is not None:
                        await _close_hot_live("external_voice_yield")
                        continue
                    if self._gate_state == "hot_duplex" and self._hot_until > 0 and time.monotonic() >= self._hot_until:
                        await _close_hot_live("idle_20s_timeout")
            except asyncio.CancelledError:
                pass

        async def _handle_guarded_utterance(text: str, speaker: str, sim: float, emotion: str, force_addressed: bool) -> None:
            clean = (text or "").strip()
            if not clean:
                return
            self._record_context(speaker, clean, emotion)
            self._last_transcript = {
                "speaker": speaker,
                "similarity": sim,
                "text": clean,
                "emotion": emotion,
                "at": int(time.time()),
            }

            if speaker != "owner":
                self._last_transcript["decision"] = "ignore"
                await _send({"type": "transcript", **self._last_transcript, "reason": "旁人声纹已忽略"})
                await self._emit_ui({"type": "voice_live_status", "live": self.status()})
                return

            verdict = await self.evaluate_ambient_gate(clean, emotion=emotion, force_addressed=force_addressed)
            decision = verdict["decision"]
            self._last_transcript["decision"] = decision
            self._last_transcript["confidence"] = verdict.get("confidence", 0)
            self._last_transcript["gateSource"] = verdict.get("source", "")
            await _send({"type": "transcript", **self._last_transcript})

            if decision == "ignore":
                await self._emit_ui({"type": "voice_live_status", "live": self.status()})
                return

            if decision == "suggest":
                short_lbl = clean[:18] + ("…" if len(clean) > 18 else "")
                sug = {
                    "id": f"vs_{uuid.uuid4().hex[:8]}",
                    "label": f"要处理「{short_lbl}」吗？",
                    "utterance": clean,
                    "route": verdict.get("route") or "explore_intent",
                    "choice": verdict.get("choice") or "none",
                    "confidence": verdict.get("confidence", 0.6),
                    "createdAt": time.time(),
                }
                self._active_suggestion = sug
                await self._emit_ui({"type": "voice_live_suggestion", "suggestion": sug})
                await self._emit_ui({"type": "voice_live_status", "live": self.status()})
                await _send({"type": "suggestion", "suggestion": sug})
                return

            # Decision == "execute"
            self._active_suggestion = None
            await self._emit_ui({"type": "voice_live_suggestion", "suggestion": None})

            # Fast Lane (<0.4s local execution for stop / undo / quick pick / view switch)
            if self._is_instant_hot_command(clean, verdict):
                res = await self.execute_routed_utterance(clean, verdict)
                spoken = sanitize_spoken_summary(str(res.get("spokenSummary") or "已处理完成。"))
                self._last_ai_spoke_at = time.time()
                await _send({"type": "reply", "fastLane": True, "spokenSummary": spoken, "result": res, "verdict": verdict})
                if settings.get("ttsEnabled", True) and spoken:
                    mp3_b64 = await self.synthesize_edge_tts_b64(spoken)
                    if mp3_b64:
                        await _send({"type": "tts_audio", "mime": "audio/mpeg", "data": mp3_b64, "text": spoken})
                await self._emit_ui({"type": "voice_live_status", "live": self.status()})
                return

            # Full-Duplex Hot Lane -> Open Gemini 4 Live + 20s zero-lag direct audio window!
            opened = await _open_hot_live(opening_utterance=clean)
            if not opened:
                # Graceful automatic fallback to local 9-primitive + Edge-TTS if cloud Live unreachable
                res = await self.execute_routed_utterance(clean, verdict)
                spoken = sanitize_spoken_summary(str(res.get("spokenSummary") or "已处理完成。"))
                self._last_ai_spoke_at = time.time()
                await _send({"type": "reply", "fallbackLocal": True, "spokenSummary": spoken, "result": res, "verdict": verdict})
                if settings.get("ttsEnabled", True) and spoken:
                    mp3_b64 = await self.synthesize_edge_tts_b64(spoken)
                    if mp3_b64:
                        await _send({"type": "tts_audio", "mime": "audio/mpeg", "data": mp3_b64, "text": spoken})
                await self._emit_ui({"type": "voice_live_status", "live": self.status()})

        async def _flush_guarded_pcm(force_addressed: bool) -> None:
            nonlocal in_speech, silence_frames, speech_frames
            raw = bytes(pcm_buf)
            pcm_buf.clear()
            in_speech = False
            silence_frames = 0
            speech_frames = 0
            if len(raw) < 9600:
                return
            if self.voice_adapter.external_voice_active():
                await _send({"type": "yielded", "reason": "external_voice_active"})
                return
            speaker, sim = await self.identify_speaker(raw)
            text, emotion, _ = await self.transcribe_pcm(raw)
            if text:
                await _handle_guarded_utterance(text, speaker, sim, emotion, force_addressed)

        hot_guard_task = asyncio.create_task(_hot_idle_watchdog(), name="GAS-FusionWatchdog")
        try:
            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    break

                raw_bytes = msg.get("bytes")
                if raw_bytes:
                    if self.voice_adapter.external_voice_active():
                        if gws is not None:
                            await _close_hot_live("external_voice_yield")
                        pcm_buf.clear()
                        continue

                    rms = _rms_energy(raw_bytes)
                    # HOT DUPLEX WINDOW -> Zero-lag direct PCM streaming straight to Gemini 4 Live!
                    if self._gate_state == "hot_duplex" and gws is not None:
                        if rms >= 0.015:
                            self._hot_until = time.monotonic() + HOT_DUPLEX_WINDOW_SEC
                            # Background bystander check if owner voiceprint enrolled
                            if self._owner_embedding:
                                hot_spk_buf.extend(raw_bytes)
                                if len(hot_spk_buf) >= 32000:  # 1.0s of active speech
                                    probe = bytes(hot_spk_buf)
                                    hot_spk_buf.clear()
                                    spk, _ = await self.identify_speaker(probe)
                                    if spk != "owner":
                                        # Bystander/phone interrupted -> immediately retract gate!
                                        await _close_hot_live("bystander_voiceprint_detected")
                                        continue
                        try:
                            b64 = base64.b64encode(raw_bytes).decode("ascii")
                            await gws.send(
                                json.dumps(
                                    {
                                        "realtimeInput": {
                                            "mediaChunks": [{"mimeType": "audio/pcm;rate=16000", "data": b64}]
                                        }
                                    }
                                )
                            )
                        except Exception:
                            await _close_hot_live("stream_send_error")
                        continue

                    # GUARDING STATE -> Local VAD + Voiceprint + Decision-2 (0 idle cloud audio cost)
                    if listen_mode == "push_to_talk":
                        if ptt_active:
                            pcm_buf.extend(raw_bytes)
                            if len(pcm_buf) > 16000 * 2 * 18:
                                await _flush_guarded_pcm(force_addressed=True)
                        continue

                    if rms >= 0.016:
                        if not in_speech:
                            in_speech = True
                            speech_frames = 0
                            silence_frames = 0
                            await _send({"type": "vad", "speaking": True})
                        pcm_buf.extend(raw_bytes)
                        speech_frames += 1
                        silence_frames = 0
                        if len(pcm_buf) > 16000 * 2 * 15:
                            await _flush_guarded_pcm(force_addressed=False)
                    elif in_speech:
                        pcm_buf.extend(raw_bytes)
                        silence_frames += 1
                        if silence_frames >= 7:
                            await _send({"type": "vad", "speaking": False})
                            if speech_frames >= 3:
                                await _flush_guarded_pcm(force_addressed=False)
                            else:
                                pcm_buf.clear()
                                in_speech = False
                    continue

                txt = msg.get("text")
                if not txt:
                    continue
                try:
                    data = json.loads(txt)
                except ValueError:
                    continue
                mtype = str(data.get("type") or "").lower()
                if mtype == "ping":
                    await _send({"type": "pong", "gateState": self._gate_state})
                elif mtype == "barge_in":
                    self._speaking = False
                elif mtype == "close_hot":
                    await _close_hot_live("manual_close")
                elif mtype == "ptt_start":
                    listen_mode = "push_to_talk"
                    ptt_active = True
                    pcm_buf.clear()
                elif mtype == "ptt_end":
                    ptt_active = False
                    await _flush_guarded_pcm(force_addressed=True)
                elif mtype == "set_listen_mode":
                    listen_mode = str(data.get("listenMode") or "always_on")
                elif mtype == "text_sim":
                    speaker = str(data.get("speaker") or "owner")
                    sim_text = str(data.get("text") or "")
                    if self._gate_state == "hot_duplex" and gws is not None:
                        if speaker != "owner":
                            self._record_context("other", sim_text, "NEUTRAL")
                            await _close_hot_live("bystander_voiceprint_detected")
                            await _send({"type": "transcript", "speaker": "other", "text": sim_text, "decision": "ignore", "reason": "旁人介入已自动收闸"})
                        else:
                            await _open_hot_live(opening_utterance=sim_text)
                    else:
                        await _handle_guarded_utterance(
                            sim_text,
                            speaker,
                            float(data.get("similarity", 1.0 if speaker == "owner" else 0.2)),
                            str(data.get("emotion") or "NEUTRAL"),
                            bool(data.get("forceAddressed", False)),
                        )
        finally:
            if hot_guard_task and not hot_guard_task.done():
                hot_guard_task.cancel()
            await _close_hot_live("session_end")

    async def _run_local_hybrid_bridge(self, websocket: Any, settings: dict[str, Any]) -> None:
        """Receives 16kHz Int16 PCM frames or simulated text turns, runs VAD -> Voiceprint -> ASR -> Decision-2 -> TTS."""
        pcm_buf = bytearray()
        in_speech = False
        silence_frames = 0
        speech_frames = 0
        ptt_active = False
        listen_mode = settings.get("listenMode", "always_on")

        async def _send(msg: dict[str, Any]) -> None:
            await websocket.send_json(msg)

        async def _flush_utterance(force_addressed: bool) -> None:
            nonlocal pcm_buf, in_speech, silence_frames, speech_frames
            raw = bytes(pcm_buf)
            pcm_buf.clear()
            in_speech = False
            silence_frames = 0
            speech_frames = 0
            if len(raw) < 9600:  # < 0.3s
                return
            if self.voice_adapter.external_voice_active():
                await _send({"type": "yielded", "reason": "external_voice_active"})
                return

            speaker, sim = await self.identify_speaker(raw)
            text, emotion, asr_backend = await self.transcribe_pcm(raw)
            if not text:
                return
            await self.process_local_utterance(
                text=text,
                speaker=speaker,
                similarity=sim,
                emotion=emotion,
                force_addressed=force_addressed,
                send_ws=_send,
            )

        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break

            # Binary frame = 16kHz mono Int16 PCM chunk (~100ms = 3200 bytes)
            raw_bytes = msg.get("bytes")
            if raw_bytes:
                if self.voice_adapter.external_voice_active():
                    pcm_buf.clear()
                    continue
                rms = _rms_energy(raw_bytes)
                if listen_mode == "push_to_talk":
                    if ptt_active:
                        pcm_buf.extend(raw_bytes)
                        if len(pcm_buf) > 16000 * 2 * 18:  # 18s cap
                            await _flush_utterance(force_addressed=True)
                    continue

                # Always-on adaptive VAD endpointing (threshold 0.016, hangover ~750ms)
                if rms >= 0.016:
                    if not in_speech:
                        in_speech = True
                        speech_frames = 0
                        silence_frames = 0
                        await _send({"type": "vad", "speaking": True})
                    pcm_buf.extend(raw_bytes)
                    speech_frames += 1
                    silence_frames = 0
                    if len(pcm_buf) > 16000 * 2 * 15:
                        await _flush_utterance(force_addressed=False)
                elif in_speech:
                    pcm_buf.extend(raw_bytes)
                    silence_frames += 1
                    if silence_frames >= 7:  # ~700ms silence -> end of utterance
                        await _send({"type": "vad", "speaking": False})
                        if speech_frames >= 3:
                            await _flush_utterance(force_addressed=False)
                        else:
                            pcm_buf.clear()
                            in_speech = False
                continue

            # JSON control frame
            txt = msg.get("text")
            if not txt:
                continue
            try:
                data = json.loads(txt)
            except ValueError:
                continue
            mtype = str(data.get("type") or "").lower()
            if mtype == "ping":
                await _send({"type": "pong"})
            elif mtype == "barge_in":
                self._speaking = False
            elif mtype == "ptt_start":
                listen_mode = "push_to_talk"
                ptt_active = True
                pcm_buf.clear()
            elif mtype == "ptt_end":
                ptt_active = False
                await _flush_utterance(force_addressed=True)
            elif mtype == "set_listen_mode":
                listen_mode = str(data.get("listenMode") or "always_on")
            elif mtype == "text_sim":
                # Allows instant testing / text-hybrid fallback through the EXACT same Zero-Mode Gate!
                await self.process_local_utterance(
                    text=str(data.get("text") or ""),
                    speaker=str(data.get("speaker") or "owner"),
                    similarity=float(data.get("similarity", 1.0 if data.get("speaker", "owner") == "owner" else 0.2)),
                    emotion=str(data.get("emotion") or "NEUTRAL"),
                    force_addressed=bool(data.get("forceAddressed", False)),
                    send_ws=_send,
                )

    async def _run_gemini_live_bridge(self, websocket: Any, settings: dict[str, Any]) -> None:
        """Full-duplex cloud bridge to Gemini Live (`BidiGenerateContent`) with all 9 tools bound natively."""
        key, base = _get_gemini_key_and_base(self.config_store)
        ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
        live_url = f"{ws_base}/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key={key}"
        model_name = f"models/{settings['liveModel']}"

        # Apply GameCraft proxy env for websockets
        proxy_cfg = resolve_proxy_settings(self.config_store.load().get("network"))
        eff_proxy = proxy_cfg.get("effectiveProxy") or ""
        if eff_proxy:
            os.environ["HTTPS_PROXY"] = eff_proxy
            os.environ["HTTP_PROXY"] = eff_proxy

        fn_decls = [
            {
                "name": t["name"],
                "description": t["description"],
                "parameters": _clean_json_schema_for_gemini(t["inputSchema"]),
            }
            for t in VOICE_MCP_TOOL_SPECS
        ]
        fn_decls.append(
            {
                "name": "voice_noop_ignore",
                "description": "Call silently when background chatter, phone call, or bystander conversation is NOT addressed to GameCraft AI.",
                "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}},
            }
        )

        system_inst = (
            "你是 GameCraft（造梦工坊）的原生实时游戏开发语音助手，正在陪伴用户边看实机画面边开发 Roblox/3D 游戏。\n"
            "【核心纪律】：\n"
            "1. 默认零模式防打扰：如果你听到用户在打电话、和旁人聊天、或对着观众解说（哪怕提到游戏词汇），立刻静默调用 `voice_noop_ignore`，绝对不要出声打断。\n"
            "2. 用户说出模糊感觉（如不够梦幻、太冷清、想加好玩互动）时，先调用 `gamecraft_voice_explore_intent` 在画布铺出 A/B/C 方案，用 1~2 句轻松口语引导用户边看边挑。\n"
            "3. 用户要调光影、改大小、切视图、急停、撤回或确认时，直接调对应 `gamecraft_voice_*` 工具；口播回复严格控制在 1~2 句自然中文，绝不念路径、代码或 JSON。"
        )

        async with websockets.connect(live_url, proxy=bool(eff_proxy), open_timeout=12, max_size=8 * 1024 * 1024) as gws:
            await gws.send(
                json.dumps(
                    {
                        "setup": {
                            "model": model_name,
                            "generationConfig": {"responseModalities": ["AUDIO"]},
                            "systemInstruction": {"parts": [{"text": system_inst}]},
                            "tools": [{"functionDeclarations": fn_decls}],
                        }
                    }
                )
            )
            setup_raw = await asyncio.wait_for(gws.recv(), timeout=10.0)
            await websocket.send_json({"type": "gemini_live_connected", "model": settings["liveModel"]})

            async def _client_to_gemini() -> None:
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    raw_bytes = msg.get("bytes")
                    if raw_bytes:
                        if self.voice_adapter.external_voice_active():
                            continue
                        b64 = base64.b64encode(raw_bytes).decode("ascii")
                        await gws.send(
                            json.dumps(
                                {
                                    "realtimeInput": {
                                        "mediaChunks": [{"mimeType": "audio/pcm;rate=16000", "data": b64}]
                                    }
                                }
                            )
                        )
                    elif msg.get("text"):
                        try:
                            data = json.loads(msg["text"])
                        except ValueError:
                            continue
                        if data.get("type") == "text_sim" and data.get("text"):
                            await gws.send(
                                json.dumps(
                                    {
                                        "clientContent": {
                                            "turns": [{"role": "user", "parts": [{"text": str(data["text"])}]}],
                                            "turnComplete": True,
                                        }
                                    }
                                )
                            )
                        elif data.get("type") == "ping":
                            await websocket.send_json({"type": "pong"})

            async def _gemini_to_client() -> None:
                async for raw in gws:
                    txt = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                    try:
                        payload = json.loads(txt)
                    except ValueError:
                        continue

                    # 1. Native audio output chunks (24kHz PCM) + barge-in interruption
                    sc = payload.get("serverContent")
                    if isinstance(sc, dict):
                        if sc.get("interrupted"):
                            await websocket.send_json({"type": "interrupted"})
                        mt = sc.get("modelTurn")
                        if isinstance(mt, dict):
                            for part in mt.get("parts") or []:
                                inl = part.get("inlineData") if isinstance(part, dict) else None
                                if isinstance(inl, dict) and inl.get("data"):
                                    self._last_ai_spoke_at = time.time()
                                    await websocket.send_json(
                                        {
                                            "type": "pcm24_audio",
                                            "mime": inl.get("mimeType") or "audio/pcm;rate=24000",
                                            "data": inl["data"],
                                        }
                                    )

                    # 2. Native tool calls -> execute Milestone 1 9-primitive VoiceAdapter!
                    tc = payload.get("toolCall")
                    if isinstance(tc, dict):
                        fcalls = tc.get("functionCalls") or []
                        fresps = []
                        for fc in fcalls:
                            fc_id = str(fc.get("id") or "")
                            fc_name = str(fc.get("name") or "")
                            fc_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                            if fc_name == "voice_noop_ignore":
                                fresps.append({"id": fc_id, "name": fc_name, "response": {"ignored": True}})
                                continue
                            self.voice_adapter.touch_client(
                                client_name="Gemini Live 内置",
                                transport="ws",
                                client_id="builtin:gemini_live",
                                builtin=True,
                            )
                            res = await self.voice_adapter.call_tool(
                                fc_name,
                                fc_args,
                                client_name="Gemini Live 内置",
                                transport="ws",
                                client_id="builtin:gemini_live",
                            )
                            res.pop("_mcpImageBase64", None)
                            res.pop("_mcpImageMime", None)
                            fresps.append({"id": fc_id, "name": fc_name, "response": res})
                            await websocket.send_json({"type": "tool_executed", "tool": fc_name, "result": res})
                        if fresps:
                            await gws.send(json.dumps({"toolResponse": {"functionResponses": fresps}}))

            t1 = asyncio.create_task(_client_to_gemini())
            t2 = asyncio.create_task(_gemini_to_client())
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
            for d in done:
                exc = d.exception()
                if exc and not isinstance(exc, asyncio.CancelledError):
                    raise exc
