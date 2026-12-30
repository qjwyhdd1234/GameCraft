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
import threading
import base64
from collections import OrderedDict, deque
import io
import json
import math
from pathlib import Path
import re
import struct
import sys
import tarfile
import time
from typing import Any, Awaitable, Callable
import uuid
import wave

import httpx
import numpy as np
import websockets

from ..config import APP_DATA_DIR, ConfigStore
from .proxy import _matches_no_proxy, create_async_http_client, resolve_proxy_settings
from .voice_adapter import CREATIVE_TOOLS, ENGINE_NEUTRAL_TOOLS, VOICE_MCP_INSTRUCTIONS, VOICE_MCP_TOOL_SPECS, VoiceAdapterEngine
from .voice_intent_engine import sanitize_spoken_summary
from .voice_navigation import match_navigation

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

VOICE_MODELS_DIR = APP_DATA_DIR / "models" / "voice"
VOICEPRINT_PATH = APP_DATA_DIR / "voiceprint_owner.json"
VOICE_TRANSCRIPT_LOG_PATH = APP_DATA_DIR / "logs" / "voice_live_transcript.jsonl"
_SENSEVOICE_HF_BASE = "https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main"

def _bundled_voice_models_dir() -> Path | None:
    cands: list[Path] = []
    mp = getattr(sys, "_MEIPASS", None)
    if mp:
        cands.append(Path(mp) / "models" / "voice")
    try:
        ed = Path(sys.executable).resolve().parent
        cands.extend([ed / "_internal" / "models" / "voice", ed / "models" / "voice"])
    except Exception:
        pass
    try:
        cands.append(Path(__file__).resolve().parents[3] / "models" / "voice")
    except Exception:
        pass
    return next((c for c in cands if c.is_dir()), None)

_ONB_REJECT = frozenset({"你好","您好","好的","好呀","嗯","对","是的","没错","谢谢","可以","停下","跳过","下一步","继续","取消","同意","开启","hello","hi","hey","ok","okay","yes","no","stop","skip","next","cancel"})
_ONB_CONFIRM = frozenset({"对","对的","是的","是","没错","可以","好","好的","好呀","就这个","确定","确认","同意","开启","允许","没问题","行","授权","同意授权","yes","yeah","ok","okay","sure","confirm","agree","approve","right"})
_ONB_RETRY = frozenset({"不对","错了","重来","再试","换一个","重新","不是","重说","改一下","no","nope","wrong","retry","again","change"})
_ONB_NEXT = frozenset({"下一步","继续","跳过","进入","完成","开始","进工作台","进入工作台","next","continue","skip","enter","done","finish"})

def extract_custom_wake_word(text: str) -> tuple[str, str]:
    raw = (text or "").strip(" ，,。！？!?、;；:：'\"“”‘’\r\n\t ")
    if not raw:
        return ("", "没有听清，请再说一遍你想取的名字")
    s = re.sub(r"^(?:那|嗯|我想|我要|以后|就|你可以|帮我|请)?(?:以后)?(?:叫你|喊你|称呼你为|名字叫|改名叫|改叫|唤醒词是|唤醒词叫|就叫|叫|call\s+you|i\s+want\s+to\s+call\s+you|name\s+you|your\s+name\s+is|wake\s+word\s+is)\s*", "", raw, flags=re.IGNORECASE)
    s = re.sub(r"(?:吧|呀|啊|呢|好吗|好不好|行吗|可以吗|please)$", "", s, flags=re.IGNORECASE).strip(" ，,。！？!?、;；:：'\"“”‘’")
    ns = _norm_wake_text(s)
    if not ns or ns in _ONB_REJECT:
        return ("", "这个词平时太容易误触发啦，换一个 2~6 个字的专属名字吧")
    if len(ns) < 2:
        return ("", "名字太短容易误唤醒，请说一个 2~6 个字的名字")
    if len(ns) > 14:
        return ("", "名字有点长，换个简短顺口的（2~6 个字）更好唤醒")
    return (s, "")

def parse_onboarding_intent(text: str, *, phase: str = "pick_name", expected_name: str = "") -> dict[str, Any]:
    raw = (text or "").strip()
    cleaned_raw = _clean_jarvi_bpe_bleed(raw)
    nt = _norm_wake_text(cleaned_raw)
    matched_preset = ""
    if nt:
        for pid, words in WAKE_WORD_PRESETS.items():
            if match_wake_word(cleaned_raw, words):
                matched_preset = pid
                break
        if not matched_preset and phase == "pick_name" and _matches_jarvi_onboarding_relaxed(cleaned_raw):
            matched_preset = "jarvi"
    is_confirm = bool(nt and (nt in _ONB_CONFIRM or any(k in nt for k in ("同意","确认","确定","授权","就这个","没错","没问题"))))
    is_retry = bool(nt and (nt in _ONB_RETRY or any(k in nt for k in ("不对","重来","换一个","错了"))))
    is_next = bool(nt and (nt in _ONB_NEXT or any(k in nt for k in ("下一步","跳过","继续","进入工作台"))))
    wake_matched = False
    if expected_name and cleaned_raw:
        # Accept either variant, including the bilingual labels sent by older clients.
        variants = [v.strip().lower() for v in expected_name.split(" / ")]
        expected = next((words for pid, words in WAKE_WORD_PRESETS.items()
                         if any(v == pid or v in {w.lower() for w in words} for v in variants)), [expected_name])
        wake_matched = bool(match_wake_word(cleaned_raw, expected))
        if not wake_matched and phase == "test_wake" and any(v in ("jarvi", "贾维", "贾维斯", "jarvis") for v in variants):
            wake_matched = _matches_jarvi_onboarding_relaxed(cleaned_raw)
    extracted, reject_reason = ("", "")
    if phase == "pick_name" and raw and not matched_preset and not is_confirm and not is_retry and not is_next:
        extracted, reject_reason = extract_custom_wake_word(raw)
    return {"transcript": raw, "matchedPreset": matched_preset, "extractedWakeWord": extracted, "rejectReason": reject_reason, "isConfirm": is_confirm, "isRetry": is_retry, "isNext": is_next, "wakeMatched": wake_matched}

VALID_ENGINES = ("fusion_auto", "local_hybrid", "gemini_live")
VALID_LISTEN_MODES = ("always_on", "push_to_talk")
WAKE_WORD_PRESETS: dict[str, list[str]] = {
    "jarvi": ["贾维", "嘿贾维", "你好贾维", "贾维斯", "嘿贾维斯", "Jarvi", "Hey Jarvi", "Hi Jarvi"],
    "steve": ["史蒂夫", "嘿史蒂夫", "你好史蒂夫", "Steve", "Hey Steve", "Hi Steve"],
    "gamecraft": ["GameCraft", "嘿GameCraft", "Hey GameCraft", "Hi GameCraft", "Game Craft"],
}
DEFAULT_WAKE_PRESET = "jarvi"
DEFAULT_WAKE_WORDS = list(WAKE_WORD_PRESETS[DEFAULT_WAKE_PRESET])
_WAKE_PREFIX_HOMOPHONES: dict[str, tuple[str, ...]] = {
    "嘿": ("黑", "嗨", "哈", "海", "哎", "诶"),
}
_WAKE_HOMOPHONE_MAP: dict[str, tuple[str, ...]] = {
    "贾维": (
        "佳维", "家维", "嘉维", "加维", "甲维", "假维",
        "贾威", "贾伟", "贾卫", "贾唯", "贾微", "贾为", "贾位", "贾炜", "贾玮",
        "佳伟", "嘉伟", "家伟", "加伟", "甲伟", "假伟",
        "佳威", "嘉威", "家威", "加威", "甲威", "假威",
        "佳卫", "嘉卫", "家卫", "甲卫",
        "贾维斯", "佳维斯", "家维斯", "嘉维斯", "加维斯", "甲维斯", "假维斯",
        "贾威斯", "贾伟斯", "贾为斯", "价维斯",
    ),
    "jarvi": ("jarvy", "jarvee", "jarvie", "javi", "jarvis"),
    "史蒂夫": ("斯蒂夫", "史提夫", "施蒂夫", "史地夫", "世蒂夫", "师蒂夫", "史蒂芙", "斯蒂芙", "是蒂夫", "石蒂夫", "司蒂夫", "时蒂夫", "史迪夫", "斯迪夫", "史弟夫", "斯提夫", "斯地夫", "狮蒂夫"),
    "steve": ("steev", "steeve", "stiv", "stev", "steef", "stieve", "steave"),
}
_JARVI_GREETING_PREFIX_RE = r"(?:嘿|黑|嗨|哈|海|哎|诶|你好|您好|hey|hi)"
_JARVI_ACTION_LOOKAHEAD_RE = (
    r"(?=请|帮我|帮|打开|关闭|关掉|切换|切到|看看|看下|展开|进入|调出|把|能听|你能|你可以|"
    r"新建|创建|修改|调整|运行|测试|保存|导出|撤销|停|给我|来个|做个|写个|查一下|检查)"
)
_JARVI_NEAR_PAIR_RE = r"(?:价为|价位|解为|姐为|姐维|姐喂|解喂|嘉位|佳位|家位|甲位|加位|假位|贾违|贾围|贾尾|假微|甲微)"


def _clean_jarvi_bpe_bleed(text: str) -> str:
    """Repair known SenseVoice `language=auto` single-token Latin bleed inside Chinese '贾维'."""
    s = (text or "").strip()
    if not s:
        return s
    # e.g. '贾ia为' -> '贾为', '贾ia维' -> '贾维', '甲ia为' -> '甲为'
    s = re.sub(
        r"([贾假甲加嘉家佳嫁驾价夹])(?:ia|ya|a)\s*([维为威伟卫微唯危味位尾韦围违])",
        r"\1\2",
        s,
        flags=re.IGNORECASE,
    )
    # e.g. '你好，贾ia wei。' -> '你好，贾维。'
    s = re.sub(
        r"([贾假甲加嘉家佳嫁驾价夹])(?:ia|ya|a)?\s*wei\b",
        "贾维",
        s,
        flags=re.IGNORECASE,
    )
    # e.g. '嘿y贾为' -> '嘿贾为', '黑e甲为' -> '黑甲为'
    s = re.sub(
        r"([嘿黑嗨哈海])[yie]\s*([贾假甲加嘉家佳嫁驾价夹])",
        r"\1\2",
        s,
        flags=re.IGNORECASE,
    )
    return s


def _matches_jarvi_onboarding_relaxed(text: str) -> bool:
    """Relaxed Jarvi matcher ONLY for dedicated onboarding name-pick / wake-test prompts."""
    nf = _norm_wake_text(_clean_jarvi_bpe_bleed(text))
    if not nf:
        return False
    return bool(
        re.fullmatch(
            rf"{_JARVI_GREETING_PREFIX_RE}?(?:[贾假甲加嘉家佳嫁驾价夹解姐][维为威伟卫微唯危味位尾韦围违喂][斯丝思师]?|小位|甲鱼|贾鱼|驾鱼|驾驭|jarv(?:is|i|y|ee|ie)?|jharv|javi?|jv|jiaw(?:ei|i)|xiawei)",
            nf,
        )
    )
# Only explicit sleep/standby/exit-voice phrases may close the voice session locally.
# Task stop/cancel/pause/negation utterances belong to the model, never local sleep-word interceptors.
_SLEEP_EXACT_WORDS = set([
    "休眠", "待机", "回待机", "回待机吧", "先待机", "进入待机", "进入休眠",
    "退下", "退下吧", "先退下", "退出语音", "退出对话", "退出监听", "退出聆听", "退出助手", "退出语音助手",
    "关闭语音", "关掉语音", "关闭语音助手", "关掉语音助手", "停止聆听", "停止监听", "结束对话", "结束语音",
    "闭麦", "关麦", "拜拜", "再见", "晚安",
    "standby", "sleep", "gotosleep", "stoplistening", "dismiss", "bye", "byebye", "goodbye", "seeya", "goodnight",
])
_SLEEP_SUFFIXES = tuple([
    "休眠", "待机", "回待机", "进入待机", "进入休眠", "退下", "退下吧",
    "退出语音", "退出对话", "退出监听", "退出聆听", "退出助手", "退出语音助手",
    "关闭语音", "关掉语音", "关闭语音助手", "关掉语音助手", "停止聆听", "停止监听", "结束对话", "结束语音",
    "闭麦", "关麦", "拜拜", "再见", "晚安",
    "stoplistening", "sleep", "gotosleep", "standby", "dismiss", "bye", "goodbye", "goodnight",
])

def _norm_wake_text(text: str) -> str:
    return re.sub(r"[\s,，。！？!?、;；:：'“”‘’\-_.~～\"]+", "", (text or "").strip().lower())

def match_wake_word(text: str, wake_words: list[str] | None = None) -> tuple[str, str] | None:
    raw = _clean_jarvi_bpe_bleed(text)
    if not raw:
        return None
    words = [str(w).strip() for w in (wake_words or DEFAULT_WAKE_WORDS) if str(w).strip()] or list(DEFAULT_WAKE_WORDS)
    nf_raw = _norm_wake_text(raw)
    # Guard against common everyday false positives like "加微信"
    if "加微信" in nf_raw:
        return None
    # SenseVoice may transcribe “嘿贾维” as “黑甲为”. Ambiguous syllables
    # require an explicit action, and must respect the selected wake name.
    if "史蒂夫" in words or "Steve" in words:
        if "Hey Steve" not in words:
            words.append("Hey Steve")
        # A clipped English wake before Chinese speech must have an explicit command.
        joined = re.match(r"^hey[\s,，]*(?:te|stiv|stee?v)[\s,，。!！]*(?=请|帮我|打开|关闭|切换|把界面|你能听|能听)", raw, re.I)
        if joined:
            return ("Hey Steve", raw[joined.end():].strip())
    # Short Chinese names can be decoded as pinyin or mixed script. Limit
    # these aliases to a complete greeting, never a fragment in ordinary speech.
    if "贾维" in words or "甲鱼" in words:
        if re.fullmatch(rf"{_JARVI_GREETING_PREFIX_RE}?(?:甲ia鱼|[甲贾驾][鱼余于]|驾驭|[jx]iayuu?)", nf_raw):
            return ("甲鱼" if "甲鱼" in words else "贾维", "")
    if "贾维" in words:
        # Complete standalone greeting forms (bare '假为' intentionally excluded to preserve false-positive guard).
        if re.fullmatch(rf"{_JARVI_GREETING_PREFIX_RE}?(?:jiawei|xiawei|jarv(?:is)?|jharv|(?:{_JARVI_NEAR_PAIR_RE})[斯丝思师]?)", nf_raw):
            return ("贾维", "")
        if re.fullmatch(rf"{_JARVI_GREETING_PREFIX_RE}(?:(?:假为|甲为|佳为|嘉为|家为|加为)[斯丝思师]?|小位|jav|jv)", nf_raw):
            return ("贾维", "")
        # Prefixed or bare near-homophone immediately followed by an explicit assistant action verb.
        alias = re.match(
            rf"^(?:{_JARVI_GREETING_PREFIX_RE})?[\s,，]*(?:(?:假为|甲为|佳为|嘉为|家为|加为|{_JARVI_NEAR_PAIR_RE})[斯丝思师]?|甲鱼|贾鱼|驾驭)[\s,，。!！]*{_JARVI_ACTION_LOOKAHEAD_RE}",
            raw,
            flags=re.IGNORECASE,
        )
        if alias:
            return ("贾维", raw[alias.end():].strip())
    cands: list[tuple[str, str]] = []
    seen_nw: set[str] = set()
    def _add(nw: str, orig: str) -> None:
        if nw and nw not in seen_nw:
            seen_nw.add(nw)
            cands.append((nw, orig))
    def _add_with_prefixes(nw: str, orig: str) -> None:
        _add(nw, orig)
        for pfx, alt_pfxs in _WAKE_PREFIX_HOMOPHONES.items():
            if nw.startswith(pfx):
                rest = nw[len(pfx):]
                for ap in alt_pfxs:
                    _add(ap + rest, orig)
    for w in words:
        nw = _norm_wake_text(w)
        _add_with_prefixes(nw, w)
        for base, homos in _WAKE_HOMOPHONE_MAP.items():
            if base in nw:
                for h in homos:
                    _add_with_prefixes(nw.replace(base, h), w)
    cands.sort(key=lambda x: len(x[0]), reverse=True)
    cleaned = re.sub(r"^[\s,，。！？!?、]+", "", raw)
    nf = _norm_wake_text(cleaned)
    if not nf:
        return None
    for nw, orig in cands:
        if nf == nw:
            return (orig, "")
        if nf.startswith(nw):
            pat = r"^[\s,，。！？!?、]*" + r"[\s,，。！？!?、]*".join(re.escape(ch) for ch in nw) + r"[\s,，。！？!?、:：]*"
            m = re.match(pat, cleaned, flags=re.IGNORECASE)
            return (orig, cleaned[m.end():].strip() if m else nf[len(nw):].strip())
        idx = nf.find(nw)
        if 0 < idx <= 2 and len(nf) <= len(nw) + 18:
            pat = r"[\s,，。！？!?、]*".join(re.escape(ch) for ch in nw) + r"[\s,，。！？!?、:：]*"
            m = re.search(pat, cleaned, flags=re.IGNORECASE)
            return (orig, cleaned[m.end():].strip() if m else nf[idx + len(nw):].strip())
    return None

def match_sleep_word(text: str) -> str | None:
    norm = _norm_wake_text(text)
    if not norm or len(norm) > 14:
        return None
    if norm in _SLEEP_EXACT_WORDS:
        return norm
    for w in _SLEEP_SUFFIXES:
        if norm.endswith(w) and len(norm) <= len(w) + 4:
            return w
    return None

VALID_LIVE_MODELS = (
    "gemini-3.1-flash-live-preview",
    "gemini-2.5-flash-native-audio-latest",
    "gemini-live-duplex-1",
    "gemini-live-1",
    "gemini-4-live",
    "gemini-3.8-live",
)
LIVE_MODEL_FALLBACK_ORDER = (
    "gemini-4-live",
    "gemini-live-1",
    "gemini-3.8-live",
    "gemini-3.1-flash-live-preview",
    "gemini-live-duplex-1",
    "gemini-2.5-flash-native-audio-latest",
)
DEFAULT_TTS_VOICE = "jarvis_cn"
_TTS_CACHE_MAX_ENTRIES = 32
VOICE_TTS_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "jarvis_cn",
        "label": "贾维斯 · 全息沉稳男声（推荐）",
        "edgeVoice": "zh-CN-YunyangNeural",
        "rate": "-2%",
        "pitch": "-6Hz",
        "holoDsp": True,
        "liveVoice": "Charon",
        "description": "沉稳磁性、带全息声学空间感的管家男声",
    },
    {
        "id": "jarvis_deep",
        "label": "指挥官 · 深沉磁性男声",
        "edgeVoice": "zh-CN-YunjianNeural",
        "rate": "-3%",
        "pitch": "-8Hz",
        "holoDsp": True,
        "liveVoice": "Fenrir",
        "description": "更低沉浑厚的钢铁侠中控风格男声",
    },
    {
        "id": "jarvis_en",
        "label": "英伦管家 · Oliver (UK)",
        "edgeVoice": "en-GB-OliverNeural",
        "rate": "-2%",
        "pitch": "-5Hz",
        "holoDsp": True,
        "liveVoice": "Charon",
        "description": "纯正英式口音的礼貌 AI 管家",
    },
    {
        "id": "butler_warm",
        "label": "温润伙伴 · 云希男声",
        "edgeVoice": "zh-CN-YunxiNeural",
        "rate": "+0%",
        "pitch": "-3Hz",
        "holoDsp": False,
        "liveVoice": "Puck",
        "description": "自然清朗、无电音修饰的对话男声",
    },
    {
        "id": "zh-CN-XiaoxiaoNeural",
        "label": "温柔女声 · 晓晓",
        "edgeVoice": "zh-CN-XiaoxiaoNeural",
        "rate": "+0%",
        "pitch": "+0Hz",
        "holoDsp": False,
        "liveVoice": "Aoede",
        "description": "自然温暖的女声播报",
    },
)
VOICE_TTS_PRESET_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in VOICE_TTS_PRESETS}
_LEGACY_LIVE_VOICE_TO_PRESET: dict[str, str] = {
    "charon": "jarvis_cn",
    "fenrir": "jarvis_deep",
    "puck": "butler_warm",
    "zephyr": "butler_warm",
    "kore": "zh-CN-XiaoxiaoNeural",
    "aoede": "zh-CN-XiaoxiaoNeural",
}


def resolve_tts_profile(voice_id: str | None) -> dict[str, Any]:
    raw = str(voice_id or "").strip()
    if raw in VOICE_TTS_PRESET_MAP:
        return dict(VOICE_TTS_PRESET_MAP[raw])
    mapped = _LEGACY_LIVE_VOICE_TO_PRESET.get(raw.lower())
    if mapped and mapped in VOICE_TTS_PRESET_MAP:
        return dict(VOICE_TTS_PRESET_MAP[mapped])
    if "Neural" in raw:
        return {
            "id": raw,
            "label": raw,
            "edgeVoice": raw,
            "rate": "+0%",
            "pitch": "+0Hz",
            "holoDsp": False,
            "liveVoice": "Charon",
            "description": "",
        }
    return dict(VOICE_TTS_PRESET_MAP[DEFAULT_TTS_VOICE])
HOT_DUPLEX_WINDOW_SEC = 25.0
RPD_GUARD_HOT_WINDOW_SEC = 55.0
RATE_LIMIT_COOLDOWN_SEC = 75.0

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
_STOP_RE = re.compile(r"(停|停下|停止|停一下|别改了|先停|急停|全部停止|取消|stop|stop now|cancel that|abort)", re.IGNORECASE)
_APPROVE_RE = re.compile(r"(确认执行|放行|允许执行|可以开始|确认修改|approve|confirm execute)", re.IGNORECASE)
_REJECT_RE = re.compile(r"(算了|取消吧|拒绝|别执行|不要改|reject|cancel execution)", re.IGNORECASE)
_PROGRESS_RE = re.compile(r"(?:你|现在|目前|刚才的|这个|那个|任务|生成|工作|的|请问|帮我|看一下)*(?:在做吗|做得怎么样了?|进度(?:如何|怎么样|到哪了)?|做到哪(?:里|一步)?了|做好了?吗|做完了?吗|还在做吗|有没有在做|生成好了?吗)[呢啊？?。!！]*")
_VIEW_RE = re.compile(r"(切到画布|看画布|切到实机|看实机|抓拍|拍一张|前后对比|show canvas|show studio|capture)", re.IGNORECASE)
_HEARING_RE = re.compile(
    r"(?:喂|你好|在吗)?(?:你|现在|你现在)?(?:能不能|可以|能|有没(?:有)?|还(?:能)?|是否能)?"
    r"听(?:得|的)?(?:到|见|清楚|清)(?:我(?:的声音|的?话|在?说(?:的)?话|说的)?|声音)?(?:了|的)?(?:吗|嘛|么|没|没有)|"
    r"canyouhearme(?:now)?", re.I,
)


def _hearing_check(text: str) -> bool:
    return bool(_HEARING_RE.fullmatch(_norm_wake_text(text)))


_CAPABILITY_RE = re.compile(
    r"(你能做什么|你可以做什么|能干什么|能干嘛|有什么功能|怎么用|你是谁|介绍一下|帮我介绍|what can you do|who are you|help me)",
    re.IGNORECASE,
)
_BYSTANDER_HINT_RE = re.compile(r"(兄弟们|家人们|大家看|观众|弹幕|喂.*听得到|晚上吃啥|几点吃饭|待会儿再聊)", re.IGNORECASE)

def _control_action(text: str) -> str:
    command = text.strip().rstrip("。！! ")
    for pattern, action in ((_STOP_RE, "stop"), (_APPROVE_RE, "approve"), (_REJECT_RE, "reject")):
        if pattern.fullmatch(command):
            return action
    return ""


class _LiveInput:
    """One upstream connection owns its own transcript and delivery IDs."""

    def __init__(self) -> None:
        self.fragments: list[str] = []
        self.original = ""
        self.request_id = ""
        self.calls: dict[str, dict[str, Any]] = {}


def _match_local_ui_control(text: str) -> tuple[str, dict[str, Any]] | None:
    t = (text or "").strip()
    if not t:
        return None
    hit = match_navigation(t)
    if hit:
        return hit
    t = re.sub(r"^(?:麻烦|请|帮我|给我|先)+", "", t).rstrip("。！! ")
    if re.search(r"(别|不要|不用|不许|不能|不想|先不|不需要|并非).{0,5}(打开|关|切|改|进入|展开|显示|收起)", t):
        return None
    if re.fullmatch(r"(打开|开启|恢复)(?:一下|我的|这个|软件的|左边的)?(语音播报|播报|朗读|语音回复|声音)|^(开声|读出来|说话吧)$", t):
        return ("voice.set_tts", {"enabled": True})
    if re.fullmatch(r"(关闭|关掉|停止)(?:一下|我的|这个|软件的|左边的)?(语音播报|播报|朗读|语音回复|声音)|^(静音|仅文字|只看文字|闭嘴|别说话|别读了)$", t):
        return ("voice.set_tts", {"enabled": False})
    if re.fullmatch(r"(关闭|关掉|暂停|停止)(?:一下|我的|这个|软件的|左边的)?(语音|麦克风|监听|听写)|^(闭麦|先休息|暂停语音)$", t):
        return ("voice.stop", {})
    theme = re.fullmatch(
        r"(?:(?:把)?(?:软件)?(?:界面|主题|界面主题)?(?:切到|切成|换成|换为|切换到|改成|改为|调成|调为|设为|打开))"
        r"(浅色|亮色|深色|暗色|跟随系统|系统|light|dark|system)(?:\s*(?:主题|模式|界面|theme|mode))?"
        r"|(?:把)?(?:软件)?(?:界面|主题|界面主题)?(浅色|亮色|深色|暗色|跟随系统|系统|light|dark|system)\s*(?:主题|模式|界面|theme|mode)",
        t, re.I,
    )
    if theme:
        value = (theme[1] or theme[2]).lower()
        return "ui.set_theme", {"theme": "light" if value in ("浅色", "亮色", "light") else
                                "dark" if value in ("深色", "暗色", "dark") else "system"}
    if t == "跟随系统":
        return "ui.set_theme", {"theme": "system"}
    if re.fullmatch(r"(打开|开启|进入|看下|看看)(?:一下|我的|这个|软件的|左边的)?(设置|偏好|配置)", t):
        return ("ui.toggle_panel", {"panel": "settings", "open": True})
    if re.fullmatch(r"(关闭|关掉|退出)(?:一下|我的|这个|软件的|左边的)?(设置|偏好|配置)", t):
        return ("ui.toggle_panel", {"panel": "settings", "open": False})
    if re.fullmatch(r"(打开|开启|进入|看下|看看)(?:一下|我的|这个|软件的|左边的)?(进化控制台|自进化|进化面板)", t):
        return ("ui.toggle_panel", {"panel": "evolution", "open": True})
    if re.fullmatch(r"(关闭|关掉|退出)(?:一下|我的|这个|软件的|左边的)?(进化控制台|自进化|进化面板)", t):
        return ("ui.toggle_panel", {"panel": "evolution", "open": False})
    if re.fullmatch(r"(打开|展开|显示)(?:一下|我的|这个|软件的|左边的)?(侧边栏|历史列表|会话列表)", t):
        return ("ui.toggle_panel", {"panel": "sidebar", "open": True})
    if re.fullmatch(r"(关闭|关掉|收起|隐藏)(?:一下|我的|这个|软件的|左边的)?(侧边栏|历史列表|会话列表)", t):
        return ("ui.toggle_panel", {"panel": "sidebar", "open": False})
    if re.fullmatch(r"(收起|折叠|隐藏|关掉)(?:一下|我的|这个|软件的|左边的)?(右侧栏|右边栏|右侧|右边|右栏|工作台)", t):
        return ("ui.set_layout", {"rightPaneCollapsed": True})
    if re.fullmatch(r"(展开|打开|显示)(?:一下|我的|这个|软件的|左边的)?(右侧栏|右边栏|右侧|右边|右栏|工作台)", t):
        return ("ui.set_layout", {"rightPaneCollapsed": False})
    if re.fullmatch(r"(打开|切到|切换)(?:一下|我的|这个|软件的|左边的)?(网页伴侣|Gemini\s*网页)", t, re.I):
        return ("ui.set_left_view", {"mode": "gemini_web"})
    if re.fullmatch(r"(关闭|关掉|退出)(?:一下|我的|这个|软件的|左边的)?(网页伴侣|Gemini\s*网页)|(回到|切回)(?:一下|我的|这个|软件的|左边的)?(统一对话|主对话)", t, re.I):
        return ("ui.set_left_view", {"mode": "unified"})
    return None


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


def _prepare_speech(pcm: bytes) -> tuple[bytes, int]:
    """Trim quiet edges, apply bounded gain, and pad clean silence context for short clips."""
    if len(pcm) < 640 or len(pcm) % 2:
        return b"", 0
    x = _pcm16_to_float32(pcm)
    blocks = x[:len(x) // 320 * 320].reshape(-1, 320)
    levels = np.sqrt(np.mean(blocks ** 2, axis=1))
    voiced = np.flatnonzero(levels >= max(0.0010, float(levels.max()) * 0.05))
    if not len(voiced):
        return b"", 0
    x = x[max(0, int(voiced[0]) - 6) * 320:(int(voiced[-1]) + 7) * 320]
    peak = float(np.max(np.abs(x)))
    gain = min(24.0, max(1.0, 0.72 / max(peak, 1e-6)))
    normed = (x * (32768 * gain)).clip(-32768, 32767).astype("<i2")
    # Pad 160 ms of clean zero silence on both edges of short (< 2 s) clips so SenseVoice
    # receives full onset/offset acoustic context on 2-syllable wake words like "贾维".
    if len(normed) < 32000:
        pad = np.zeros(2560, dtype="<i2")
        normed = np.concatenate((pad, normed, pad))
    return normed.tobytes(), len(voiced) * 20


_VOICEPRINT_MISS = "声纹未匹配，未执行指令。请在灵动岛重新录入 5 秒声纹。"
_UNCLEAR = "没听清，请靠近麦克风再说一次。"


def _cosine_sim(a: list[float] | np.ndarray, b: list[float] | np.ndarray) -> float:
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na < 1e-8 or nb < 1e-8:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def _get_all_gemini_keys_and_base(cfg_store: ConfigStore) -> tuple[list[str], str]:
    """Return all deduplicated Gemini API keys across engine.geminiApiKeys and providers.gemini.apiKey."""
    cfg = cfg_store.load()
    eng = cfg.get("engine") or {}
    provs = cfg.get("providers") or {}
    gem = provs.get("gemini") or {}
    raw_keys: list[str] = []
    for k in (eng.get("geminiApiKeys") or []):
        if isinstance(k, str) and k.strip():
            raw_keys.append(k.strip())
    k2 = str(gem.get("apiKey") or "").strip()
    if k2:
        raw_keys.append(k2)
    seen: set[str] = set()
    uniq: list[str] = []
    for k in raw_keys:
        if k not in seen:
            seen.add(k)
            uniq.append(k)
    base = str(
        eng.get("geminiBaseUrl")
        or gem.get("baseUrl")
        or "https://generativelanguage.googleapis.com"
    ).rstrip("/")
    return uniq, base


def _get_gemini_key_and_base(cfg_store: ConfigStore) -> tuple[str, str]:
    keys, base = _get_all_gemini_keys_and_base(cfg_store)
    return (keys[0] if keys else ""), base


def _is_rate_limit_error(exc_or_msg: Any) -> bool:
    s = str(exc_or_msg or "").lower()
    return any(
        tok in s
        for tok in (
            "429",
            "resource_exhausted",
            "rate_limit",
            "quota_exceeded",
            "too_many_requests",
            "1011",
            "quota",
            "limit exceeded",
        )
    )


def _hot_window_for_model(model: str) -> float:
    """Keep Free-tier RPD-capped models (live-1: 20 RPD, duplex-1: 5 RPD) alive longer per session."""
    if model in ("gemini-live-1", "gemini-live-duplex-1"):
        return RPD_GUARD_HOT_WINDOW_SEC
    return HOT_DUPLEX_WINDOW_SEC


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


async def _finish_before_cancel(task: asyncio.Future[Any]) -> Any:
    """Let a stateful worker or a cleanup finish before propagating cancellation."""
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


async def _cancel_and_wait(*tasks: asyncio.Task[Any] | None) -> None:
    # A Live reader may initiate its own upstream shutdown.
    current = asyncio.current_task()
    owned = [task for task in tasks if task is not None and task is not current]
    for task in owned:
        if not task.done() and not task.cancelling():
            task.cancel()
    if owned:
        await _finish_before_cancel(asyncio.gather(*owned, return_exceptions=True))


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

        # One desktop microphone and one UI suggestion slot. A new socket takes
        # ownership only after the previous bridge and its children have exited.
        self._session_lock = asyncio.Lock()
        self._session_task: asyncio.Task[None] | None = None
        self._session_ws: Any = None
        self._background: set[asyncio.Task[Any]] = set()
        self._closing = False

        # Owner local voiceprint embedding (WeSpeaker / 3D-Speaker)
        self._owner_embedding: list[float] | None = self._load_voiceprint()

        # Lazy-loaded sherpa-onnx engines
        self._asr_lock = threading.Lock()
        self._sherpa_asr: Any = None
        self._sherpa_asr_zh: Any = None
        self._sherpa_spk: Any = None
        self._tts_epoch: int = 0
        self._tts_task: asyncio.Task | None = None
        self._tts_cache: OrderedDict[tuple[str, str, str, str], str] = OrderedDict()
        self._download_state: dict[str, Any] = {
            "downloading": False,
            "stage": "",
            "progress": 0,
            "error": "",
        }
        self._download_task: asyncio.Task[Any] | None = None

        # Multi-Account Key Pool & Auto-Fallback state (Free-tier anti-rate-limit!)
        self._active_key_idx: int = 0
        self._key_cooldowns: dict[tuple[int, str], float] = {}
        self._model_cooldowns: dict[str, float] = {}
        self._asr_model_cooldowns: dict[str, float] = {}
        self._decision_gate_disabled_until: float = 0.0
        self._wb_stage_frame_jpeg: bytes = b""
        self._wb_stage_frame_id: int = 0
        self._wb_stage_frame_ts: float = 0.0
        self._wb_stage_editor: str = ""
        self._transcript_log_ring: deque[dict[str, Any]] = deque(maxlen=200)
        self._reset_session()

    def _reset_session(self) -> None:
        self._active_sessions = 0
        self._listening = False
        self._speaking = False
        self._gate_state = "idle"
        self._hot_until = 0.0
        self._last_ai_spoke_at = 0.0
        self._last_transcript: dict[str, Any] | None = None
        self._context_ring: deque[dict[str, Any]] = deque(maxlen=16)
        self._active_suggestion: dict[str, Any] | None = None
        self._sherpa_vad: Any = None
        self._active_live_model = ""
        self._last_asr_error = ""
        self._fallback_notice = ""
        self._fallback_notice_ts = 0.0
        self._last_vision_push_ts = 0.0
        self._last_vision_frame_id = 0
        self._reset_live_turn()

    def _reset_live_turn(self) -> None:
        # Transcript IDs and unfinished fragments belong to one upstream.
        self._live_transcript_sources: dict[str, str] = {}
        self._live_ai_turn_buf: list[str] = []
        self._live_turn_model: str = ""
        self._live_turn_tools: list[str] = []

    def _track(self, task: asyncio.Task[Any]) -> asyncio.Task[Any]:
        def finished(done: asyncio.Task[Any]) -> None:
            self._background.discard(done)
            if not done.cancelled():
                # A peer can disconnect during the reader's last status send.
                done.exception()

        self._background.add(task)
        task.add_done_callback(finished)
        return task

    # ------------------------------------------------------------------
    # Persistent Settings & Model Discovery
    # ------------------------------------------------------------------
    def _cfg(self) -> dict[str, Any]:
        raw = self.config_store.load().get("voiceRealtime")
        return dict(raw) if isinstance(raw, dict) else {}

    def get_settings(self) -> dict[str, Any]:
        c = self._cfg()
        keys, _ = _get_all_gemini_keys_and_base(self.config_store)
        engine = str(c.get("engine") or "fusion_auto").strip()
        if engine not in VALID_ENGINES:
            engine = "fusion_auto"
        listen_mode = str(c.get("listenMode") or "always_on").strip()
        if listen_mode not in VALID_LISTEN_MODES:
            listen_mode = "always_on"
        live_model = str(c.get("liveModel") or VALID_LIVE_MODELS[0]).strip()
        if live_model not in VALID_LIVE_MODELS:
            live_model = VALID_LIVE_MODELS[0]
        tts_voice = str(c.get("ttsVoice") or DEFAULT_TTS_VOICE)
        tts_profile = resolve_tts_profile(tts_voice)
        return {
            "engine": engine,
            "listenMode": listen_mode,
            "liveModel": live_model,
            "ttsVoice": tts_voice,
            "ttsHoloDsp": bool(tts_profile["holoDsp"]),
            "ttsEnabled": bool(c.get("ttsEnabled", False)),
            "useDecisionGate": bool(c.get("useDecisionGate", True)),
            "visionFeedEnabled": bool(c.get("visionFeedEnabled", True)),
            "hasGeminiKey": bool(keys),
            "keyCount": len(keys),
            "voiceprintThreshold": float(c.get("voiceprintThreshold") or 0.44),
            "wakeWordEnabled": bool(c.get("wakeWordEnabled", True)),
            "wakePreset": str(c.get("wakePreset") or DEFAULT_WAKE_PRESET),
            "wakeWords": [str(w).strip() for w in (c.get("wakeWords") or DEFAULT_WAKE_WORDS) if str(w).strip()] or list(DEFAULT_WAKE_WORDS),
            "wakeChimeEnabled": bool(c.get("wakeChimeEnabled", True)),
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
        if "visionFeedEnabled" in patch:
            clean["visionFeedEnabled"] = bool(patch["visionFeedEnabled"])
        if "wakeWordEnabled" in patch:
            clean["wakeWordEnabled"] = bool(patch["wakeWordEnabled"])
        if "wakeChimeEnabled" in patch:
            clean["wakeChimeEnabled"] = bool(patch["wakeChimeEnabled"])
        if "wakePreset" in patch:
            preset = str(patch["wakePreset"] or "").strip().lower()
            if preset in WAKE_WORD_PRESETS:
                clean["wakePreset"] = preset
                if "wakeWords" not in patch:
                    clean["wakeWords"] = list(WAKE_WORD_PRESETS[preset])
            elif preset == "custom":
                clean["wakePreset"] = "custom"
        if "wakeWords" in patch:
            raw_ww = patch["wakeWords"]
            if isinstance(raw_ww, str):
                ww = [x.strip() for x in re.split(r"[,，;；\n]+", raw_ww) if x.strip()]
            elif isinstance(raw_ww, list):
                ww = [str(x).strip() for x in raw_ww if str(x).strip()]
            else:
                ww = []
            if ww:
                clean["wakeWords"] = ww[:12]
        if clean:
            self.config_store.update({"voiceRealtime": clean})
        st = self.status()
        await self._emit_ui({"type": "voice_live_status", "live": st})
        return st

    def _model_paths(self) -> dict[str, Path]:
        b = _bundled_voice_models_dir()
        def _p(rel: str) -> Path:
            u = VOICE_MODELS_DIR / rel
            return u if u.is_file() else (b / rel if (b and (b / rel).is_file()) else u)
        return {
            "vad": _p(_SILERO_FILE),
            "asr_model": _p(f"{_SENSEVOICE_DIR_NAME}/model.int8.onnx"),
            "asr_tokens": _p(f"{_SENSEVOICE_DIR_NAME}/tokens.txt"),
            "speaker": _p(_SPEAKER_FILE),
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
            "bundled": bool((b := _bundled_voice_models_dir()) and (b / _SENSEVOICE_DIR_NAME / "model.int8.onnx").is_file()),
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
        notice = self._fallback_notice if (time.time() - self._fallback_notice_ts < 12.0) else ""
        st_settings = self.get_settings()
        return {
            "settings": st_settings,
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
            "ttsPresets": [dict(p) for p in VOICE_TTS_PRESETS],
            "keyCount": st_settings.get("keyCount", 0),
            "activeKeyIndex": (self._active_key_idx % max(1, st_settings.get("keyCount", 1))) + 1 if st_settings.get("keyCount", 0) > 0 else 0,
            "activeLiveModel": self._active_live_model if eff_gate == "hot_duplex" else "",
            "fallbackNotice": notice,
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
        if self._closing or (self._download_task and not self._download_task.done()):
            return self.local_models_status()
        self._download_state = {"downloading": True, "stage": "准备下载本地语音模型…", "progress": 2, "error": ""}
        self._download_task = asyncio.create_task(self._download_models_bg(), name="GAS-VoiceModelDL")
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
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
        try:
            VOICE_MODELS_DIR.mkdir(parents=True, exist_ok=True)
            paths = self._model_paths()
            net_cfg = self.config_store.load().get("network") or {}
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

                    await _finish_before_cancel(asyncio.create_task(asyncio.to_thread(_extract), name="GAS-VoiceExtract"))

            self._download_state = {"downloading": False, "stage": "本地语音模型已全部就绪", "progress": 100, "error": ""}
            self._sherpa_asr = None
            self._sherpa_asr_zh = None
            self._sherpa_spk = None
        except asyncio.CancelledError:
            self._download_state.update(downloading=False, stage="", progress=0)
            raise
        except Exception as exc:
            self._download_state = {"downloading": False, "stage": "", "progress": 0, "error": type(exc).__name__}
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
        trimmed, voiced_ms = _prepare_speech(pcm_bytes)
        if voiced_ms < 1600 or len(trimmed) < 64000:
            return {"ok": False, "error": "有效人声不足，请连续说两句完整的话，避免仅喊名字。"}
        if not (await asyncio.to_thread(self._transcribe_local_sync, trimmed))[0]:
            return {"ok": False, "error": "没有识别到清晰语音，原有声纹已保留，请重新录入。"}
        emb = await asyncio.to_thread(self._compute_embedding_sync, trimmed)
        if not emb:
            return {"ok": False, "error": "录音太短或未检测到清晰人声，请靠近麦克风正常说 3~5 秒。"}
        # Keep both the previous file and the running verifier intact on failure.
        tmp = VOICEPRINT_PATH.with_name(f".{VOICEPRINT_PATH.name}.{uuid.uuid4().hex}.tmp")
        try:
            VOICEPRINT_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"embedding": emb, "enrolledAt": int(time.time()), "dim": len(emb)}), encoding="utf-8")
            tmp.replace(VOICEPRINT_PATH)
        except OSError:
            return {"ok": False, "error": "声纹保存失败，请检查磁盘空间和写入权限。"}
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        self._owner_embedding = emb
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
        trimmed, voiced_ms = _prepare_speech(pcm_bytes)
        if voiced_ms < 120:
            return ("unknown", 0.0)
        emb = await asyncio.to_thread(self._compute_embedding_sync, trimmed)
        if not emb:
            return ("unknown", 0.0)
        sim = _cosine_sim(emb, self._owner_embedding)
        thresh = float(self.get_settings().get("voiceprintThreshold", 0.44))
        return ("owner" if sim >= thresh else "other", round(sim, 3))

    # ------------------------------------------------------------------
    # Local SenseVoice-Small ASR (<120ms) + Instant Multimodal Flash Fallback
    # ------------------------------------------------------------------
    def _ensure_silero_vad(self) -> Any:
        if self._sherpa_vad is not None:
            return self._sherpa_vad
        vad_path = self._model_paths().get("vad")
        if not vad_path or not vad_path.is_file():
            return None
        try:
            import sherpa_onnx  # type: ignore
            cfg = sherpa_onnx.VadModelConfig()
            cfg.silero_vad.model = str(vad_path)
            cfg.silero_vad.threshold = 0.45
            cfg.silero_vad.min_silence_duration = 0.25
            cfg.silero_vad.min_speech_duration = 0.12
            cfg.sample_rate = 16000
            cfg.num_threads = 1
            self._sherpa_vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=10.0)
            return self._sherpa_vad
        except Exception:
            return None

    def _is_speech_chunk(self, pcm_bytes: bytes, rms: float) -> bool:
        # Feed trailing silence as well so Silero can reset between utterances.
        vad = self._ensure_silero_vad()
        if vad is None:
            return rms >= 0.007
        try:
            samples = _pcm16_to_float32(pcm_bytes)
            if 0.001 <= rms < 0.035:
                samples = np.clip(samples * min(8.0, 0.035 / rms), -1.0, 1.0)
            vad.accept_waveform(samples.tolist())
            detected = bool(vad.is_speech_detected())
            while not vad.empty():
                vad.pop()
            return detected and rms >= 0.0025
        except Exception:
            return rms >= 0.007

    async def _detect_speech(self, pcm_bytes: bytes, rms: float) -> bool:
        # Cancelling to_thread alone cannot stop ONNX. Finish this frame before
        # clearing the detector, so a late initialization cannot reach the next WS.
        worker = asyncio.create_task(asyncio.to_thread(self._is_speech_chunk, pcm_bytes, rms), name="GAS-VoiceVAD")
        return await _finish_before_cancel(worker)

    def _ensure_sensevoice(self) -> Any:
        with self._asr_lock:
            return self._load_sensevoice()

    def _load_sensevoice(self) -> Any:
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

    def _load_sensevoice_zh(self) -> Any:
        if self._sherpa_asr_zh is not None:
            return self._sherpa_asr_zh
        paths = self._model_paths()
        if not (paths["asr_model"].is_file() and paths["asr_tokens"].is_file()):
            return None
        try:
            import sherpa_onnx

            self._sherpa_asr_zh = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(paths["asr_model"]),
                tokens=str(paths["asr_tokens"]),
                num_threads=4,
                use_itn=True,
                debug=False,
                language="zh",
            )
            return self._sherpa_asr_zh
        except Exception:
            return None

    def _transcribe_local_sync(self, pcm_bytes: bytes) -> tuple[str, str]:
        rec = self._ensure_sensevoice()
        if rec is None:
            return ("", "")
        trimmed, _ = _prepare_speech(pcm_bytes)
        if not trimmed:
            return ("", "")
        samples = _pcm16_to_float32(trimmed)
        stream = rec.create_stream()
        stream.accept_waveform(16000, samples.tolist())
        rec.decode_stream(stream)
        res = stream.result
        text = str(getattr(res, "text", "") or "").strip()
        emotion = str(getattr(res, "emotion", "") or "").strip()
        return (text, emotion)

    def _transcribe_local_zh_sync(self, pcm_bytes: bytes) -> tuple[str, str]:
        with self._asr_lock:
            rec = self._load_sensevoice_zh()
        if rec is None:
            return ("", "")
        trimmed, _ = _prepare_speech(pcm_bytes)
        if not trimmed:
            return ("", "")
        samples = _pcm16_to_float32(trimmed)
        stream = rec.create_stream()
        stream.accept_waveform(16000, samples.tolist())
        rec.decode_stream(stream)
        res = stream.result
        text = str(getattr(res, "text", "") or "").strip()
        emotion = str(getattr(res, "emotion", "") or "").strip()
        return (text, emotion)

    async def transcribe_pcm(self, pcm_bytes: bytes, *, allow_cloud_fallback: bool = True) -> tuple[str, str, str]:
        """Return `(text, emotion, backend_used)` using local SenseVoice first, Gemini multimodal fallback second."""
        self._last_asr_error = ""
        if self._model_paths()["asr_model"].is_file():
            txt, emo = await asyncio.to_thread(self._transcribe_local_sync, pcm_bytes)
            if not txt and self._sherpa_asr is None:
                self._last_asr_error = "本地语音模型加载失败，请在语音设置中检查模型文件。"
                return ("", "", "local_model_unavailable")
            return (txt, emo, "sensevoice_local" if txt else "sensevoice_empty")

        if not allow_cloud_fallback:
            self._last_asr_error = "本地语音模型尚未下载，当前模式已禁用云端转写回退。"
            return ("", "", "local_model_missing")
        # Instant zero-download fallback using user's Gemini Flash-Lite multimodal audio understanding!
        keys, base = _get_all_gemini_keys_and_base(self.config_store)
        if not keys or len(pcm_bytes) < 3200:
            if not keys:
                self._last_asr_error = "未配置 Gemini API Key，且尚未下载本地语音模型。"
            return ("", "", "none")
        wav_b64 = base64.b64encode(_pcm16_to_wav_bytes(pcm_bytes, 16000)).decode("ascii")
        net_cfg = self.config_store.load().get("network") or {}
        key = keys[self._active_key_idx % len(keys)]
        now_m = time.monotonic()
        asr_models = [m for m in ("gemini-3.5-flash-lite", "gemini-2.5-flash-lite") if self._asr_model_cooldowns.get(m, 0.0) <= now_m]
        if not asr_models:
            asr_models = ["gemini-3.5-flash-lite"]
        try:
            async with create_async_http_client(network_cfg=net_cfg, timeout=15.0, target_url=base, follow_redirects=False) as client:
                for asr_model in asr_models:
                    r = await client.post(
                        f"{base}/v1beta/models/{asr_model}:generateContent",
                        headers={"x-goog-api-key": key},
                        json={
                            "contents": [
                                {
                                    "role": "user",
                                    "parts": [
                                        {"inlineData": {"mimeType": "audio/wav", "data": wav_b64}},
                                        {
                                            "text": (
                                                "逐字精准转写这段音频（支持中英文混说，只输出转写文本本身，中文字间不要加空格；"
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
                        txt = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", txt)
                        if txt and txt not in ("空", "无", "(无)", "[无]"):
                            return (txt, "NEUTRAL", "gemini_audio_fast")
                        return ("", "", "empty")
                    if r.status_code in (400, 404):
                        self._asr_model_cooldowns[asr_model] = time.monotonic() + 3600.0
                    elif r.status_code in (429, 503) and len(keys) > 1:
                        self._active_key_idx = (self._active_key_idx + 1) % len(keys)
                        key = keys[self._active_key_idx]
                    # Never relay provider bodies or exception text. Both can
                    # echo request headers, URLs or proxy credentials.
                    self._last_asr_error = f"云端语音识别 {asr_model} HTTP {r.status_code}"
        except Exception as exc:
            self._last_asr_error = f"云端语音识别异常: {type(exc).__name__}"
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
        st = self.voice_adapter.status() if hasattr(self.voice_adapter, "status") else {}
        prop = st.get("activeProposal") if isinstance(st, dict) else None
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
        if _hearing_check(text):
            return {"decision": "execute", "confidence": 1.0, "route": "hearing_check",
                    "choice": "none", "source": "local_audio_check"}

        if force_addressed:
            return {
                "decision": "execute",
                "confidence": 0.98,
                "route": "dispatch",
                "choice": "none",
                "source": "ptt_direct",
            }

        keys, base = _get_all_gemini_keys_and_base(self.config_store)
        key = keys[self._active_key_idx % len(keys)] if keys else ""
        if key and self.get_settings().get("useDecisionGate", True) and time.monotonic() >= self._decision_gate_disabled_until:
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
                            "execute": (
                                "Clearly addressing GameCraft AI: giving a command, edit, choice (A/B/C), "
                                "stop/undo, answering GameCraft AI's question, or asking the assistant a direct question "
                                "(such as what it can do, how to use it, project status, or help)."
                            ),
                            "suggest": "Muttering or thinking aloud about a visual/gameplay flaw in the game without directly commanding AI.",
                            "ignore": "Replying to [旁人/手机外放], phone call conversation, talking to viewers/friends, or unrelated chatter.",
                        },
                    },
                },
            }
            net_cfg = self.config_store.load().get("network") or {}
            try:
                async with create_async_http_client(network_cfg=net_cfg, timeout=2.2, target_url=base, follow_redirects=False) as client:
                    r = await client.post(
                        f"{base}/v1beta/decisions",
                        headers={"x-goog-api-key": key},
                        json=body,
                    )
                    if r.status_code in (400, 404, 405, 501):
                        self._decision_gate_disabled_until = time.monotonic() + 1800.0
                    elif r.status_code in (429, 503):
                        self._decision_gate_disabled_until = time.monotonic() + 90.0
                        if len(keys) > 1:
                            self._active_key_idx = (self._active_key_idx + 1) % len(keys)
                    if r.status_code == 200:
                        ans = r.json().get("answers") or {}
                        g = ans.get("gate") or {}
                        probs = g.get("probabilities") or {}
                        p_exec = float(probs.get("execute") or 0.0)
                        p_sugg = float(probs.get("suggest") or 0.0)
                        p_ign = float(probs.get("ignore") or 0.0)
                        if p_ign >= 0.55 and not (_CAPABILITY_RE.fullmatch(text.rstrip("。？?！! ")) and p_ign < 0.78):
                            decision = "ignore"
                            conf = p_ign
                        elif p_exec >= 0.62 or (_CAPABILITY_RE.fullmatch(text.rstrip("。？?！! ")) and p_exec >= 0.35):
                            decision = "execute"
                            conf = max(p_exec, 0.75) if _CAPABILITY_RE.fullmatch(text.rstrip("。？?！! ")) else p_exec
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
                            **self._heuristic_route(text),
                            "source": "gemini-decision-2",
                        }
            except Exception:
                self._decision_gate_disabled_until = time.monotonic() + 90.0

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
        """Always dispatch accepted utterances to the unified Agent boundary.

        Local regex routing based on `_PROGRESS_RE`, `_AFFIRM_RE`, `_CAPABILITY_RE`,
        or implicit page switching is intentionally disabled so voice and text
        share the exact same `orchestrator.run_turn` and authorization policy.
        """
        _ = text
        return {"route": "dispatch", "choice": "none"}



    # ------------------------------------------------------------------
    # Execute Routed Intent -> VoiceAdapter 9 Primitives
    # ------------------------------------------------------------------
    def _redact_tool_failure(self, result: dict[str, Any]) -> dict[str, Any]:
        from .diagnostics_bundle import redact_diagnostics_text

        # Adapter exceptions can be repeated in both the error and spoken reply.
        try:
            keys, _ = _get_all_gemini_keys_and_base(self.config_store)
        except (AttributeError, OSError, ValueError):
            keys = []
        safe = dict(result)
        for field in ("error", "spokenSummary"):
            if isinstance(safe.get(field), str):
                safe[field] = redact_diagnostics_text(safe[field], extra_secrets=keys)
        return safe

    async def execute_routed_utterance(
        self,
        utterance: str,
        gate_verdict: dict[str, Any],
    ) -> dict[str, Any]:
        """Forward accepted voice utterances verbatim to the unified Agent loop.

        Only the pure hardware/mic diagnostic (`_hearing_check`) is handled locally.
        Verbal affirmations ("嗯"), progress queries, capability questions, and
        navigation phrasing are never hijacked before reaching the Agent.
        """
        _ = gate_verdict
        if _hearing_check(utterance):
            return {"ok": True, "mode": "sync", "spokenSummary": "能听到，你说的话我收到了。"}
        text = utterance.strip()
        # Call VoiceAdapter marked as builtin so it doesn't self-suppress built-in mic!
        self.voice_adapter.touch_client(client_name="GameCraft 内置语音", transport="ws", client_id="builtin:island", builtin=True)
        result = await self.voice_adapter.call_tool(
            "gamecraft_voice_dispatch",
            {"instruction": text},
            client_name="GameCraft 内置语音",
            transport="ws",
            client_id="builtin:island",
        )
        if result.get("error"):
            return await asyncio.to_thread(self._redact_tool_failure, result)
        return result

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
                "route": verdict.get("route") or "dispatch",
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
        if verdict.get("route") != "accept_suggestion":
            self._active_suggestion = None
            await self._emit_ui({"type": "voice_live_suggestion", "suggestion": None})
        res = await self.execute_routed_utterance(clean, verdict)
        spoken = sanitize_spoken_summary(str(res.get("spokenSummary") or "已处理完成。"))
        self._last_ai_spoke_at = time.time()

        if send_ws:
            await send_ws({"type": "reply", "spokenSummary": spoken, "result": res, "verdict": verdict})
            if self.get_settings().get("ttsEnabled", False) and spoken:
                self._queue_tts(spoken, send_ws)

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
            {"route": sug.get("route") or "dispatch", "choice": sug.get("choice") or "none"},
        )
        self._last_ai_spoke_at = time.time()
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
        return {"ok": True, "result": res, "spokenSummary": res.get("spokenSummary", "")}

    # ------------------------------------------------------------------
    # Edge-TTS Neural Voice Synthesis (Zero-Cost, <300ms, CN+EN Bilingual)
    # ------------------------------------------------------------------
    def _cancel_tts(self) -> asyncio.Task[Any] | None:
        self._tts_epoch += 1
        task, self._tts_task = self._tts_task, None
        if task and not task.done() and not task.cancelling():
            task.cancel()
        return task

    def _queue_tts(self, spoken: str, send_ws: Any) -> None:
        # Keep receiving microphone and interruption events during synthesis.
        previous = self._cancel_tts()
        if self._closing:
            return
        epoch = self._tts_epoch
        profile = resolve_tts_profile(self.get_settings().get("ttsVoice") or DEFAULT_TTS_VOICE)

        async def speak() -> None:
            try:
                if previous and not previous.done():
                    await asyncio.wait({previous})
                audio = await self.synthesize_edge_tts_b64(spoken)
                if audio and epoch == self._tts_epoch and not self.voice_adapter.external_voice_active():
                    await send_ws({
                        "type": "tts_audio",
                        "mime": "audio/mpeg",
                        "data": audio,
                        "text": spoken,
                        "voice": profile["id"],
                        "holoDsp": bool(profile["holoDsp"]),
                    })
            except Exception:
                # The reply is already visible. The client may have disconnected.
                return

        self._tts_task = self._track(asyncio.create_task(speak(), name="GAS-VoiceTTS"))

    async def synthesize_edge_tts_b64(
        self,
        text: str,
        *,
        voice_override: str | None = None,
        max_chars: int = 160,
        respect_epoch: bool = True,
    ) -> str:
        clean = sanitize_spoken_summary(text, max_chars=max_chars)
        if not clean:
            return ""
        profile = resolve_tts_profile(voice_override or self.get_settings().get("ttsVoice") or DEFAULT_TTS_VOICE)
        cache_key = (profile["edgeVoice"], profile["rate"], profile["pitch"], clean)
        cache = getattr(self, "_tts_cache", None)
        if cache is None:
            cache = OrderedDict()
            self._tts_cache = cache
        cached = cache.get(cache_key)
        if cached:
            cache.move_to_end(cache_key)
            return cached
        proxy_cfg = resolve_proxy_settings(self.config_store.load().get("network"))
        proxy_url = proxy_cfg.get("effectiveProxy") or None
        tts_ep = self._tts_epoch if respect_epoch else None
        try:
            import edge_tts

            comm = edge_tts.Communicate(
                clean,
                profile["edgeVoice"],
                rate=profile["rate"],
                pitch=profile["pitch"],
                proxy=proxy_url,
            )
            buf = bytearray()
            async for chunk in comm.stream():
                if respect_epoch and self._tts_epoch != tts_ep:
                    return ""
                if chunk.get("type") == "audio" and chunk.get("data"):
                    buf.extend(chunk["data"])
            if not buf or (respect_epoch and self._tts_epoch != tts_ep):
                return ""
            b64 = base64.b64encode(bytes(buf)).decode("ascii")
            cache[cache_key] = b64
            cache.move_to_end(cache_key)
            while len(cache) > _TTS_CACHE_MAX_ENTRIES:
                cache.popitem(last=False)
            return b64
        except Exception:
            return ""

    async def synthesize_tts_preview(
        self,
        text: str,
        *,
        voice: str | None = None,
        max_chars: int = 220,
    ) -> dict[str, Any]:
        limit = max(1, min(280, int(max_chars)))
        clean = sanitize_spoken_summary(text, max_chars=limit)
        profile = resolve_tts_profile(voice or self.get_settings().get("ttsVoice") or DEFAULT_TTS_VOICE)
        if not clean:
            return {
                "ok": False,
                "mime": "audio/mpeg",
                "data": "",
                "voice": profile["id"],
                "edgeVoice": profile["edgeVoice"],
                "holoDsp": bool(profile["holoDsp"]),
                "label": profile["label"],
                "cached": False,
                "error": "empty_text",
            }
        cache_key = (profile["edgeVoice"], profile["rate"], profile["pitch"], clean)
        cache = getattr(self, "_tts_cache", None)
        was_cached = bool(cache is not None and cache.get(cache_key))
        b64 = await self.synthesize_edge_tts_b64(
            text,
            voice_override=voice,
            max_chars=limit,
            respect_epoch=False,
        )
        out: dict[str, Any] = {
            "ok": bool(b64),
            "mime": "audio/mpeg",
            "data": b64,
            "voice": profile["id"],
            "edgeVoice": profile["edgeVoice"],
            "holoDsp": bool(profile["holoDsp"]),
            "label": profile["label"],
            "cached": bool(b64 and was_cached),
        }
        if not b64:
            out["error"] = "tts_unavailable"
        return out

    # ------------------------------------------------------------------
    # WebSocket Live Session Runner (`fusion_auto` | `local_hybrid` | `gemini_live`)
    # ------------------------------------------------------------------
    async def probe_wake_pcm(self, pcm16: bytes) -> dict[str, Any]:
        if not pcm16 or len(pcm16) < 3200:
            return {"ok": True, "text": "", "woke": False, "wakeWord": "", "remainder": ""}
        settings = self.get_settings()
        allow_fb = bool(settings.get("wakeCloudFallback", False))
        wake_words = settings.get("wakeWords")
        text, _, backend = await self.transcribe_pcm(pcm16, allow_cloud_fallback=allow_fb)
        clean = (text or "").strip()
        wm = match_wake_word(clean, wake_words) if clean else None
        # Dual-pass Chinese fallback on local SenseVoice when `language=auto` missed a short wake word
        # (prevents BPE mixed-script glitches like "贾ia为" or "解为" on real human "贾维").
        if not wm and backend in ("sensevoice_local", "sensevoice_empty"):
            zh_text, _ = await asyncio.to_thread(self._transcribe_local_zh_sync, pcm16)
            zh_clean = (zh_text or "").strip()
            if zh_clean:
                zh_wm = match_wake_word(zh_clean, wake_words)
                if zh_wm:
                    clean = zh_clean
                    wm = zh_wm
                    backend = "sensevoice_local_zh"
                elif not clean:
                    clean = zh_clean
                    backend = "sensevoice_local_zh"
        if wm and wm[1] and settings.get("engine") != "gemini_live" and getattr(self, "_owner_embedding", None):
            speaker, _ = await self.identify_speaker(pcm16)
            if speaker != "owner":
                return {"ok": False, "woke": False, "error": _VOICEPRINT_MISS}
        if not clean and self._last_asr_error:
            return {"ok": False, "woke": False, "error": self._last_asr_error, "asrBackend": backend}
        return {"ok": True, "text": clean, "woke": bool(wm), "wakeWord": wm[0] if wm else "", "remainder": wm[1] if wm else "", "asrBackend": backend, "cloudFallback": allow_fb}

    async def onboarding_listen_pcm(self, pcm16: bytes, *, phase: str = "pick_name", expected_name: str = "") -> dict[str, Any]:
        if not pcm16 or len(pcm16) < 3200:
            return {"ok": True, **parse_onboarding_intent("", phase=phase, expected_name=expected_name)}
        allow_fb = bool(self.get_settings().get("onboardingCloudFallback", False))
        text, _, backend = await self.transcribe_pcm(pcm16, allow_cloud_fallback=allow_fb)
        parsed = parse_onboarding_intent(text or "", phase=phase, expected_name=expected_name)
        needs_zh_retry = (
            backend in ("sensevoice_local", "sensevoice_empty")
            and (
                (phase == "pick_name" and not parsed["matchedPreset"])
                or (phase == "test_wake" and not parsed["wakeMatched"])
                or not (text or "").strip()
            )
        )
        if needs_zh_retry:
            zh_text, _ = await asyncio.to_thread(self._transcribe_local_zh_sync, pcm16)
            zh_clean = (zh_text or "").strip()
            if zh_clean:
                zh_parsed = parse_onboarding_intent(zh_clean, phase=phase, expected_name=expected_name)
                improved = (
                    (phase == "pick_name" and zh_parsed["matchedPreset"] and not parsed["matchedPreset"])
                    or (phase == "test_wake" and zh_parsed["wakeMatched"] and not parsed["wakeMatched"])
                    or (not (text or "").strip())
                )
                if improved:
                    text = zh_clean
                    parsed = zh_parsed
                    backend = "sensevoice_local_zh"
        if not text and self._last_asr_error:
            return {"ok": False, "error": self._last_asr_error}
        return {"ok": True, "asrBackend": backend, "cloudFallback": allow_fb, **parsed}

    async def handle_live_websocket(self, websocket: Any) -> None:
        async with self._session_lock:
            if self._closing:
                await websocket.close(code=1001)
                return
            await self._stop_session()
            await websocket.accept()
            self._session_ws = websocket
            self._active_sessions = 1
            self._listening = True
            task = asyncio.create_task(self._serve_live_websocket(websocket), name="GAS-VoiceSession")
            self._session_task = task
        try:
            # The bridge is ours to cancel, the ASGI request task is not.
            await asyncio.wait({task})
        finally:
            async with self._session_lock:
                if self._session_task is task:
                    await self._stop_session()
                    await self._emit_ui({"type": "voice_live_status", "live": self.status()})

    async def _stop_session(self) -> None:
        """Drain the current owner under _session_lock before resetting its state."""
        await _cancel_and_wait(self._session_task, self._cancel_tts())
        await _cancel_and_wait(*self._background)
        if self._session_ws is not None:
            try:
                await asyncio.wait_for(self._session_ws.close(), timeout=1.0)
            except Exception:
                pass  # The peer may already have disconnected.
        self._session_task = None
        self._session_ws = None
        self._reset_session()

    async def shutdown(self) -> None:
        """Stop accepting Live sessions and join all voice-owned work."""
        self._closing = True
        async with self._session_lock:
            await self._stop_session()
            await _cancel_and_wait(self._download_task)
            self._download_task = None
            self._download_state["downloading"] = False

    async def _serve_live_websocket(self, websocket: Any) -> None:
        try:
            settings = self.get_settings()
            engine = settings["engine"]
            self._gate_state = "connecting" if engine == "gemini_live" and settings["hasGeminiKey"] else "guarding"
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})
            await websocket.send_json({"type": "ready", "status": self.status()})
            if engine == "fusion_auto" and settings["hasGeminiKey"]:
                await self._run_fusion_auto_bridge(websocket, settings)
            elif engine == "gemini_live" and settings["hasGeminiKey"]:
                await self._run_gemini_live_bridge(websocket, settings)
            else:
                if engine == "gemini_live":
                    await websocket.send_json({"type": "live_fallback", "model": "local_hybrid",
                                               "message": "没有可用的 Gemini 配置，已改用本地语音。"})
                await self._run_local_hybrid_bridge(websocket, settings)
        except Exception as exc:
            try:
                await websocket.send_json({"type": "error", "message": f"实时语音连接异常: {type(exc).__name__}"})
            except Exception:
                pass

    @staticmethod
    def _match_local_workspace_or_system(text: str) -> tuple[str, dict[str, Any]] | None:
        t = (text or "").strip()
        if not t:
            return None
        t = t.rstrip("。！!？? ")
        if re.fullmatch(r"(?:请|麻烦|帮我|给我)?(?:检查更新|有没有新版本|检测更新|软件更新|查一下更新)", t):
            return "gamecraft_voice_system", {"action": "updater_check"}
        if re.fullmatch(r"(?:你用的|你是|现在用的|查看)?(?:当前模型|什么模型|当前引擎)(?:是什么|是哪一个)?", t):
            return "gamecraft_voice_system", {"action": "model_status"}
        switch = re.fullmatch(r"(?:切换|打开|换到|回到)(项目|会话)(?:到|为)?\s*([^\s，。,.!?！？]{1,40})", t)
        if switch and not re.search("然后|并|再|顺便", switch[2]):
            action = "switch_project" if switch[1] == "项目" else "switch_session"
            return "gamecraft_voice_workspace", {"action": action, "query": switch[2]}
        return None

    def _parse_director_voice_command(self, text: str, *, strict: bool = False) -> dict[str, Any]:
        t_bm = (text or "").strip().rstrip(" 。！!")
        if re.fullmatch(r"[，,。；;\n]|然后|并且|顺便|再把|并把", t_bm):
            return {}
        if re.fullmatch(r"(保存|存下|记住).{0,12}机位(?:(?:叫|命名为|为)\s*[^\s，。,.!?！？]{1,20})?", t_bm):
            ms = re.search(r"([1-6])\s*号", t_bm)
            ml = re.search(r"(?:叫|命名为|为)\s*([^\s，。,.!?！？]{1,20})", t_bm)
            return {"bookmark_action": "save", **({"bookmark_slot": int(ms.group(1))} if ms else {}), **({"bookmark_label": ml.group(1)} if ml else {})}
        if re.fullmatch(r"(切到|切换|回到|飞到|看).{0,6}机位", t_bm) or re.search(r"([1-6])\s*号机位", t_bm):
            ms = re.search(r"([1-6])\s*号", t_bm)
            ml = re.search(r"(?:切到|回到|飞到)\s*([^\s，。,.!?！？0-9]{1,20})机位", t_bm)
            return {"bookmark_action": "goto", **({"bookmark_slot": int(ms.group(1))} if ms else {}), **({"bookmark_label": ml.group(1)} if ml else {})}
        if re.fullmatch(r"(有哪些机位|机位列表|查看机位)", t_bm):
            return {"bookmark_action": "list"}
        """Parse director-grade camera, live-stream, zen-mode, map-locate & anatomical-region voice commands."""
        t = t_bm
        tl = t.lower()
        params: dict[str, Any] = {}

        if re.fullmatch(r"(打开|开启|切到|看).*(实时画面|实时流|实时实机|实机流)", t):
            params["live_stream"] = True
            params["pane"] = "spatial"
            return params
        if re.fullmatch(r"(关闭|关掉|退出).*(实时画面|实时流|实时实机)", t):
            params["live_stream"] = False
            return params
        if re.fullmatch(r"(进|开启|打开|切到)?(禅模式|纯画布|全屏看画面|全屏实机)", t):
            params["zen_mode"] = True
            params["live_stream"] = True
            params["pane"] = "spatial"
            return params
        if re.fullmatch(r"(退出|关闭|取消)(禅模式|全屏|纯画布)", t):
            params["zen_mode"] = False
            return params
        if re.fullmatch(r"(360|绕着看|转一圈|展台模式|环绕展示|慢慢转)", t):
            params["turntable"] = True
            return params
        if re.fullmatch(r"(停下旋转|别转了|停止环绕|定格机位)", t):
            params["turntable"] = False
            return params

        # Numbered disambiguation pick ("1号" / "2号" / "3号")
        m_cand = re.match(r"^(?:选|看|切到|飞到)?\s*([123])\s*号?$", t)
        if m_cand:
            params["candidate_index"] = int(m_cand.group(1))
            return params

        # Voice-driven fluorescent contour selection (0-token local MobileSAM!)
        if re.fullmatch(r"(清除选区|取消选区|去掉轮廓|取消高亮|清除轮廓)", t):
            params["segment_action"] = "clear"
            return params
        if re.fullmatch(r"(扩大选区|扩大一圈|选区大一点|选大一点|再扩一点)", t):
            params["segment_action"] = "expand"
            return params
        if re.fullmatch(r"(缩小选区|收紧一圈|选区小一点|收紧一点|选小一点)", t):
            params["segment_action"] = "shrink"
            return params
        m_merge = re.fullmatch(r"(?:把)?([123])\s*(?:号)?\s*(?:和|与|跟|\+)\s*([123])\s*(?:号)?\s*(?:合并|一起选|合起来)", t)
        if m_merge:
            params["segment_action"] = "merge"
            params["merge_indices"] = [int(m_merge.group(1)), int(m_merge.group(2))]
            return params
        if re.fullmatch(r"(合并选区|加上这个|一起选中)", t):
            params["segment_action"] = "merge"
            return params
        m_excl = re.fullmatch(r"(?:避开|去掉|排除|不要)\s*([123])\s*号", t)
        if m_excl:
            params["segment_action"] = "exclude"
            params["candidate_index"] = int(m_excl.group(1))
            return params
        if re.fullmatch(r"(避开旁边|剔除选区|排除这个)", t):
            params["segment_action"] = "exclude"
            return params
        m_seg_num = re.fullmatch(r"(?:把)?([123])\s*号?\s*(?:圈出来|轮廓选出来|高亮出来|锁定轮廓)", t)
        if m_seg_num:
            params["segment_action"] = "select"
            params["candidate_index"] = int(m_seg_num.group(1))
            return params
        m_seg_obj = re.fullmatch(r"(?:把|帮我)?(?:圈出|圈一下|轮廓选中|高亮轮廓|锁定轮廓)\s*(.*)", t)
        if m_seg_obj:
            params["segment_action"] = "select"
            q_seg = m_seg_obj.group(1).strip(" 。，！？,.!?")
            if q_seg and q_seg not in ("这个", "它", "这里", "当前", "当前物体"):
                params["locate_query"] = q_seg
            return params

        # Spatial coreference: "回到刚才那个 / 切回上一个"
        if re.fullmatch(r"(回到刚才|看刚才那个|切回上一个|上一个目标|刚才那个)", t) and len(t) <= 16:
            params["focus_previous"] = True
            return params

        # Orbit / Zoom / Presets
        if re.fullmatch(r"(往右转|向右转|镜头右转|右转一点)", t):
            params.update({"camera_action": "orbit", "yaw_deg": 32.0})
            return params
        if re.fullmatch(r"(往左转|向左转|镜头左转|左转一点)", t):
            params.update({"camera_action": "orbit", "yaw_deg": -32.0})
            return params
        if re.fullmatch(r"(拉近|凑近|放大看|近一点|推近)", t):
            params.update({"camera_action": "zoom", "delta": 10.0})
            return params
        if re.fullmatch(r"(拉远|退后|远一点|看全景)", t):
            params.update({"camera_action": "zoom", "delta": -14.0})
            return params
        if re.fullmatch(r"(俯视|顶视|从上看)", t):
            params["camera_preset"] = "top_down"
            return params
        if re.fullmatch(r"(看全图|整体氛围|鸟瞰|全局视角)", t):
            params["camera_preset"] = "overview_45"
            return params
        if re.fullmatch(r"(第一人称|玩家视角|走进去看)", t):
            params["camera_preset"] = "first_person"
            return params
        if re.fullmatch(r"(聚焦选中|居中看|对准选中)", t):
            params["camera_action"] = "focus_selected"
            return params

        # Large-map semantic fly-to ("帮我找到酒馆里的吧台" / "把镜头移到喷泉" / "飞到城堡")
        m_loc = re.fullmatch(r"(?:帮我)?(?:找到|找一下|定位到|把镜头移到|镜头移到|飞到|看看那个|对准)\s*(.+)", t)
        if m_loc:
            q = m_loc.group(1).strip(" 。，！？,.!?")
            if q:
                params["locate_query"] = q
                return params

        # Only explicit camera commands may consume a region reference.
        from .viewport_stream import detect_region_spec

        reg = detect_region_spec(t)
        if reg and re.fullmatch(r"(?:看看|看下|看|切到|转到|聚焦).{1,12}", t):
            params["focus_region"] = t
            return params

        if _VIEW_RE.fullmatch(t):
            if t == "前后对比":
                return {"show_compare": True}
        elif strict:
            return {}

        pane = "canvas" if "画布" in t or "canvas" in tl else ("spatial" if "实机" in t or "studio" in tl else "")
        cap = "current" if re.fullmatch(r"(抓拍|拍一张|截一张|capture)", t, re.IGNORECASE) else ""
        return {"pane": pane, "capture_preset": cap}

    def _is_instant_hot_command(self, text: str, verdict: dict[str, Any]) -> bool:
        # A gated owner instruction already has a transcript. Never send the
        # same opening audio through a second interpreter for another dispatch.
        return verdict.get("route") in ("dispatch", "progress", "steer_or_stop", "accept_suggestion",
                                        "capability_qa", "ui_control", "hearing_check", "direct_view")

    def _mark_key_model_limited(self, key_idx: int, model: str, reason: str = "") -> None:
        self._key_cooldowns[(key_idx, model)] = time.monotonic() + RATE_LIMIT_COOLDOWN_SEC
        self._fallback_notice = reason or f"Key #{key_idx + 1} ({model}) 触发限流，已自动切换"
        self._fallback_notice_ts = time.time()

    def _iter_live_candidates(self, preferred_model: str) -> list[tuple[int, str, str]]:
        """Yield (key_idx, api_key, model) ordered by:
        1) All non-cooled keys on preferred_model (rotating from active_key_idx)
        2) Fallback models in LIVE_MODEL_FALLBACK_ORDER across all non-cooled keys.
        """
        keys, _ = _get_all_gemini_keys_and_base(self.config_store)
        if not keys:
            return []
        now = time.monotonic()
        n = len(keys)
        start = self._active_key_idx % n
        key_order = [(start + i) % n for i in range(n)]

        models: list[str] = []
        if preferred_model in VALID_LIVE_MODELS:
            models.append(preferred_model)
        for m in LIVE_MODEL_FALLBACK_ORDER:
            if m not in models:
                models.append(m)

        ready: list[tuple[int, str, str]] = []
        cooled: list[tuple[int, str, str]] = []
        for m in models:
            if self._model_cooldowns.get(m, 0.0) > now:
                continue
            for kidx in key_order:
                until = self._key_cooldowns.get((kidx, m), 0.0)
                if until > now:
                    cooled.append((kidx, keys[kidx], m))
                else:
                    ready.append((kidx, keys[kidx], m))
        return ready if ready else cooled

    def _build_live_tools_and_prompt(self) -> tuple[list[dict[str, Any]], str]:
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
        _reg = getattr(self, "engine_registry", None) or getattr(getattr(self, "voice_adapter", None), "engine_registry", None)
        _eng = _reg.get_active() if _reg is not None else None
        _eng_label = (_eng.display_name if _eng is not None else "3D 游戏引擎")
        if _eng is not None and _eng.engine_id != "roblox":
            available = [decl for decl in fn_decls if decl["name"] in ENGINE_NEUTRAL_TOOLS or decl["name"] == "voice_noop_ignore"]
            return available, VOICE_MCP_INSTRUCTIONS + f"当前引擎为{_eng_label}，仅支持列出的工具。实机编辑暂未接入，请勿声称已修改场景。"
        system_inst = (VOICE_MCP_INSTRUCTIONS +
            "旁人闲聊时调用 voice_noop_ignore。包括预览在内的创作请求都交给后台 Agent。"
            "不自行改动，不把建模预览当作地图，不擅自写回实机。打开地图或特效编辑器分别用 tab=map 或 vfx。"
            "进度查 gamecraft_voice_poll_status。只用一句简短中文反馈，任务已提交不代表完成。")
        return fn_decls, system_inst

    def _live_proxy(self, base: str) -> str | None:
        cfg = resolve_proxy_settings(self.config_store.load().get("network"))
        if _matches_no_proxy(base, cfg.get("effectiveNoProxy") or ""):
            return None
        return cfg.get("effectiveProxy") or None

    @staticmethod
    async def _open_live_ws(url: str, api_key: str, proxy: str | None, timeout: float) -> Any:
        # websockets 13 uses the legacy header name. Only 15+ can supply a
        # per-connection proxy. Never silently bypass an explicitly set proxy.
        major = int(websockets.__version__.split(".")[0])
        options: dict[str, Any] = {}
        options["additional_headers" if major >= 14 else "extra_headers"] = {"x-goog-api-key": api_key}
        if major >= 15:
            options["proxy"] = proxy
        elif proxy:
            raise RuntimeError("WebSocket proxy requires websockets 15")
        return await websockets.connect(url, open_timeout=timeout, max_size=8 * 1024 * 1024, **options)

    def _build_gemini_live_setup(
        self,
        settings: dict[str, Any],
        *,
        api_key: str | None = None,
        model_override: str | None = None,
        use_proxy: bool | None = None,
    ) -> tuple[str, dict[str, Any], bool]:
        _, base = _get_gemini_key_and_base(self.config_store)
        model = model_override or settings["liveModel"]
        ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
        live_url = f"{ws_base}/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
        model_name = f"models/{model}"
        if use_proxy is None:
            use_proxy = bool(self._live_proxy(base))

        fn_decls, system_inst = self._build_live_tools_and_prompt()
        setup_msg: dict[str, Any] = {
            "setup": {
                "model": model_name,
                "generationConfig": {"responseModalities": ["AUDIO"]},
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
                "systemInstruction": {"parts": [{"text": system_inst + (("\n\n[跨助手交接上下文]\n" + _h) if (_h := ((getattr(self.voice_adapter, "build_handoff_packet", lambda **_: {})(for_agent="builtin").get("summaryText")) or "")) else "")}]},
                "tools": [{"functionDeclarations": fn_decls}],
            }
        }
        return live_url, setup_msg, use_proxy

    async def _connect_live_interactions_duplex(
        self,
        api_key: str,
        base: str,
        model: str,
        proxy: str | None,
    ) -> tuple[Any, str]:
        """Connect to Gemini Live Interactions API WebSocket (required for `gemini-live-duplex-1`)."""
        fn_decls, system_inst = self._build_live_tools_and_prompt()
        interactions_tools = [
            {
                "type": "function",
                "name": f["name"],
                "description": f["description"],
                "parameters": f["parameters"],
            }
            for f in fn_decls
        ]
        ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
        ws_url = f"{ws_base}/v1beta/interactions/live"
        create_ev = {
            "event_type": "interaction.create",
            "model": model,
            "store": False,
            "system_instruction": system_inst,
            "tools": interactions_tools,
            "generation_config": {
                "thinking_level": "low",
                "audio_config": {"input_stream": "audio/pcm;rate=16000"},
            },
        }
        ws_live = await self._open_live_ws(ws_url, api_key, proxy, 6.0)
        try:
            await ws_live.send(json.dumps(create_ev))
            ack = json.loads(await asyncio.wait_for(ws_live.recv(), timeout=6.0))
            if not isinstance(ack, dict) or ack.get("event_type") == "error" or ack.get("error"):
                raise RuntimeError("Live Interactions quota" if _is_rate_limit_error(ack) else "Live Interactions error")
            return ws_live, str(ack.get("interaction_id") or ack.get("id") or "")
        except (Exception, asyncio.CancelledError):
            # Ownership hasn't passed to the bridge. No interaction was established.
            await self._close_live_ws(ws_live, "bidi")
            raise

    async def _connect_with_key_rotation(
        self,
        settings: dict[str, Any],
        send_ws: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> tuple[Any, str, str, int, str] | None:
        """Try configured Gemini keys + automatic model fallback chain until one connects.
        Returns (ws_live, protocol['bidi'|'interactions'], active_model, key_idx, interaction_id) or None.
        """
        _, base = _get_all_gemini_keys_and_base(self.config_store)
        preferred = str(settings.get("liveModel") or VALID_LIVE_MODELS[0])
        candidates = self._iter_live_candidates(preferred)
        if not candidates:
            await send_ws({"type": "live_fallback", "model": "local_hybrid", "message": "暂无可用的 Live 连接，已改用本地语音。"})
            return None

        proxy = await asyncio.to_thread(self._live_proxy, base)
        tried = 0
        # Bound initial connection time across models. Do not accumulate a series of six-second waits.
        deadline = time.monotonic() + 8.0
        max_tries = max(12, len(VALID_LIVE_MODELS) * 2)
        for kidx, api_key, model in candidates:
            if self._model_cooldowns.get(model, 0.0) > time.monotonic():
                continue
            tried += 1
            remaining = deadline - time.monotonic()
            if tried > max_tries or remaining < 0.2:
                break
            ws_live = None
            try:
                if model == "gemini-live-duplex-1":
                    async with asyncio.timeout(remaining):
                        ws_live, inter_id = await self._connect_live_interactions_duplex(api_key, base, model, proxy)
                    proto = "interactions"
                else:
                    live_url, setup_msg, _ = self._build_gemini_live_setup(
                        settings, model_override=model, use_proxy=bool(proxy)
                    )
                    ws_live = await self._open_live_ws(live_url, api_key, proxy, min(4.0, remaining))
                    await ws_live.send(json.dumps(setup_msg))
                    ack = json.loads(await asyncio.wait_for(ws_live.recv(), timeout=max(0.1, min(4.0, deadline - time.monotonic()))))
                    if not isinstance(ack, dict) or "error" in ack or not isinstance(ack.get("setupComplete"), dict):
                        code = (ack.get("error") or {}).get("code") if isinstance(ack, dict) and isinstance(ack.get("error"), dict) else ""
                        raise RuntimeError(f"Live setup failed {code if isinstance(code, int) else ''}")
                    inter_id = ""
                    proto = "bidi"

                switched = (kidx != self._active_key_idx) or (model != preferred)
                self._active_key_idx = kidx
                self._active_live_model = model
                if switched:
                    msg = f"已自动切换至 Key #{kidx + 1} · {model}"
                    self._fallback_notice = msg
                    self._fallback_notice_ts = time.time()
                    try:
                        await send_ws({"type": "live_fallback", "message": msg, "model": model, "keyIndex": kidx + 1})
                    except Exception:
                        pass
                return (ws_live, proto, model, kidx, inter_id)
            except (Exception, asyncio.CancelledError) as exc:
                if ws_live is not None:
                    await self._close_live_ws(ws_live, "bidi")
                if isinstance(exc, asyncio.CancelledError):
                    raise
                low_err = str(exc).lower()
                if _is_rate_limit_error(exc):
                    self._mark_key_model_limited(kidx, model, f"Key #{kidx + 1} ({model}) 触发限流，正在自动切换…")
                elif any(tok in low_err for tok in ("404", "1008", "not found", "not supported", "invalid argument", "model_not_found")):
                    self._model_cooldowns[model] = time.monotonic() + 600.0
                else:
                    self._key_cooldowns[(kidx, model)] = time.monotonic() + 45.0
                continue

        self._fallback_notice = "云端 Live 连接未就绪，已改用本地语音。请检查模型及网络设置。"
        self._fallback_notice_ts = time.time()
        try:
            await send_ws({"type": "live_fallback", "message": self._fallback_notice, "model": "local_hybrid"})
        except Exception:
            pass
        return None

    def update_workbench_stage_frame(self, jpeg_bytes: bytes, *, editor: str = "") -> int:
        if not jpeg_bytes:
            return self._wb_stage_frame_id
        self._wb_stage_frame_jpeg = jpeg_bytes
        self._wb_stage_frame_id += 1
        self._wb_stage_frame_ts = time.monotonic()
        self._wb_stage_editor = editor or self._wb_stage_editor
        return self._wb_stage_frame_id

    async def _maybe_push_live_viewport_frame(
        self,
        ws_live: Any,
        proto: str,
        settings: dict[str, Any],
        *,
        force: bool = False,
    ) -> None:
        """Event-driven low-TPM 3D frame push: uses active Editor 3D Stage frame when in workbench/vfx/entity, else Studio viewport."""
        if not settings.get("visionFeedEnabled", True):
            return
        now = time.monotonic()
        if not force and (now - self._last_vision_push_ts < 2.0):
            return

        # Prefer active Creator Workbench 3D Stage frame when user is inside Modeling/VFX/Entity editor
        cp = getattr(self.voice_adapter, "control_plane", None)
        wb_ctx = (cp.ui_state.get("creatorWorkbench") if cp and isinstance(cp.ui_state, dict) else None) or {}
        use_wb = (
            bool(wb_ctx.get("open"))
            and str(wb_ctx.get("activeEditor") or "") in ("workbench", "vfx", "entity")
            and bool(self._wb_stage_frame_jpeg)
            and (now - self._wb_stage_frame_ts < 120.0)
        )
        if use_wb:
            fid = 1_000_000 + self._wb_stage_frame_id
            if not force and fid == self._last_vision_frame_id:
                return
            b64 = base64.b64encode(self._wb_stage_frame_jpeg).decode("ascii")
        else:
            vs = getattr(self.voice_adapter, "viewport_stream", None)
            if vs is None:
                return
            st = vs.status()
            fid = int(st.get("frameId") or 0)
            if not force and fid == self._last_vision_frame_id:
                return
            got = vs.get_latest_frame_jpeg(max_width=640)
            if not got:
                return
            b64 = base64.b64encode(got[0]).decode("ascii")
        try:
            if proto == "interactions":
                await ws_live.send(
                    json.dumps(
                        {
                            "event_type": "input.video.append",
                            "data": b64,
                            "mime_type": "image/jpeg",
                        }
                    )
                )
            else:
                await ws_live.send(
                    json.dumps(
                        {
                            "realtimeInput": {
                                "video": {"mimeType": "image/jpeg", "data": b64}
                            }
                        }
                    )
                )
            self._last_vision_push_ts = now
            self._last_vision_frame_id = fid
        except Exception:
            pass

    async def _send_live_audio_chunk(self, ws_live: Any, proto: str, chunk: bytes) -> None:
        b64 = base64.b64encode(chunk).decode("ascii")
        if proto == "interactions":
            await ws_live.send(json.dumps({"event_type": "input.audio.append", "data": b64}))
        else:
            await ws_live.send(
                json.dumps({"realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": b64}}})
            )

    async def _send_live_text_turn(self, ws_live: Any, proto: str, text: str) -> bool:
        if proto != "bidi" or not text:
            return False
        await ws_live.send(
            json.dumps(
                {
                    "clientContent": {
                        "turns": [{"role": "user", "parts": [{"text": text}]}],
                        "turnComplete": True,
                    }
                }
            )
        )
        return True

    async def _close_live_ws(self, ws_live: Any, proto: str) -> None:
        async def close() -> None:
            if proto == "interactions":
                try:
                    await asyncio.wait_for(ws_live.send(json.dumps({"event_type": "interaction.complete"})), timeout=0.4)
                except Exception:
                    pass
            try:
                await asyncio.wait_for(ws_live.close(), timeout=0.6)
            except Exception:
                # A stalled close handshake must not leave the TCP socket alive.
                transport = getattr(ws_live, "transport", None)
                if transport is not None:
                    transport.abort()

        await _finish_before_cancel(asyncio.create_task(close(), name="GAS-VoiceLiveClose"))

    async def _send_local_spoken_reply(
        self,
        utterance: str,
        verdict: dict[str, Any],
        settings: dict[str, Any],
        send_ws: Any,
        *,
        fast_lane: bool = False,
        fallback_local: bool = False,
    ) -> dict[str, Any]:
        res = await self.execute_routed_utterance(utterance, verdict)
        spoken = sanitize_spoken_summary(str(res.get("spokenSummary") or "已处理完成。"))
        self._last_ai_spoke_at = time.time()
        await send_ws(
            {
                "type": "reply",
                "fastLane": fast_lane,
                "fallbackLocal": fallback_local,
                "spokenSummary": spoken,
                "result": res,
                "verdict": verdict,
            }
        )
        if settings.get("ttsEnabled", False) and spoken:
            self._queue_tts(spoken, send_ws)
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
        return res

    @staticmethod
    def _compact_log_args(args: Any) -> dict[str, Any]:
        if not isinstance(args, dict):
            return {}
        out: dict[str, Any] = {}
        for k, v in list(args.items())[:16]:
            if isinstance(v, str) and len(v) > 160:
                out[str(k)] = v[:160] + "…"
            elif isinstance(v, (dict, list)):
                s = json.dumps(v, ensure_ascii=False)
                out[str(k)] = (s[:200] + "…") if len(s) > 200 else v
            else:
                out[str(k)] = v
        return out

    def _append_voice_log(self, entry: dict[str, Any]) -> None:
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "epoch": round(time.time(), 3), **entry}
        self._transcript_log_ring.append(rec)
        try:
            VOICE_TRANSCRIPT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with VOICE_TRANSCRIPT_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _flush_live_user_buf(self, turn: _LiveInput, model: str = "") -> None:
        txt = "".join(turn.fragments).strip()
        turn.fragments.clear()
        if txt:
            turn.original = txt
            turn.request_id = uuid.uuid4().hex
            self._append_voice_log({"role": "user", "text": txt, "model": model or self._live_turn_model})

    def _flush_live_ai_buf(self, model: str = "") -> None:
        txt = "".join(self._live_ai_turn_buf).strip()
        self._live_ai_turn_buf.clear()
        tools = list(self._live_turn_tools)
        self._live_turn_tools.clear()
        if txt:
            self._append_voice_log({"role": "assistant", "text": txt, "model": model or self._live_turn_model})
            exec_tools = {"gamecraft_voice_dispatch", "gamecraft_voice_refine_or_commit", "gamecraft_voice_steer_or_stop"}
            if not (set(tools) & exec_tools) and re.search(r"已(?:为你|为您)?(?:分派|派发|提交|启动|开始).{0,14}(?:任务|重建|制作|修改|生成|建模)", txt):
                self._append_voice_log({"role": "system", "event": "fake_dispatch_detected", "text": txt, "tools": tools})
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    pass
                else:
                    toast = {"type": "voice_toast", "text": "⚠️ 语音助手只口头说已派发但未真正调工具，请说「立刻派发执行」或用手动指令框发送"}
                    self._track(loop.create_task(self._emit_ui(toast), name="GAS-VoiceToast"))

    async def get_recent_transcript_log_async(self, limit: int = 80) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.get_recent_transcript_log, limit=limit)

    def get_recent_transcript_log(self, limit: int = 80) -> list[dict[str, Any]]:
        n = max(1, min(int(limit or 80), 400))
        if VOICE_TRANSCRIPT_LOG_PATH.is_file():
            try:
                lines = VOICE_TRANSCRIPT_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
                out = [json.loads(ln) for ln in lines if ln.strip()]
                if out:
                    return out
            except Exception:
                pass
        return list(self._transcript_log_ring)[-n:]

    async def _call_live_tool(self, turn, call_id, name, args, client_name, client_id, model):
        if call_id and call_id in turn.calls:
            return turn.calls[call_id]
        self._flush_live_user_buf(turn, model)
        original = turn.original
        action = args.get("action")
        control = name == "gamecraft_voice_steer_or_stop"
        if control and action in ("approve", "reject") and _control_action(original) != action:
            return {"ok": False, "spokenSummary": "请用户明确确认或拒绝本次操作。"}
        if name in CREATIVE_TOOLS or (control and action in ("steer", "undo")):
            if not original:
                return {"ok": False, "spokenSummary": "尚未收到用户原话，未提交任务。"}
            args = {"instruction": original, "request_id": turn.request_id}
            if control:
                args["action"] = action
            else:
                name = "gamecraft_voice_dispatch"
        elif name == "gamecraft_voice_control_ui" and original and action != "get_state":
            # Forward natural-language utterances through the unified Agent boundary
            # instead of locally switching pages via regex heuristics.
            name = "gamecraft_voice_dispatch"
            args = {"instruction": original, "request_id": turn.request_id}
        self.voice_adapter.touch_client(client_name=client_name, transport="ws", client_id=client_id, builtin=True)
        result = await self.voice_adapter.call_tool(name, args, client_name=client_name, transport="ws", client_id=client_id)
        if result.get("error"):
            result = await asyncio.to_thread(self._redact_tool_failure, result)
        result.pop("_mcpImageBase64", None)
        result.pop("_mcpImageMime", None)
        if call_id:
            turn.calls[call_id] = result
            if len(turn.calls) > 64:
                del turn.calls[next(iter(turn.calls))]
        return result

    async def _handle_live_upstream_payload(
        self,
        payload: dict[str, Any],
        *,
        ws_live: Any,
        proto: str,
        active_model: str,
        kidx: int,
        settings: dict[str, Any],
        send_ws: Any,
        client_name: str,
        client_id: str,
        turn: _LiveInput,
        refresh_hot: bool = False,
    ) -> None:
        ev_type = str(payload.get("event_type") or payload.get("type") or "")
        if ev_type == "error":
            err_msg = str(payload.get("error") or payload.get("message") or payload)
            if _is_rate_limit_error(err_msg):
                self._mark_key_model_limited(kidx, active_model, f"Key #{kidx + 1} 限流，下次发言自动切 Key")
            return
        if ev_type in ("output.audio.append", "output.audio.delta", "output.audio") and payload.get("data"):
            self._last_ai_spoke_at = time.time()
            if refresh_hot:
                self._hot_until = time.monotonic() + _hot_window_for_model(active_model)
            if self.get_settings().get("ttsEnabled", False):
                await send_ws({"type": "pcm24_audio", "mime": "audio/pcm;rate=24000", "data": payload["data"]})
            return
        if ev_type == "output.transcript.start":
            tid = str(payload.get("transcript_id") or "")
            src = str(payload.get("source") or "model").lower()
            if tid:
                if len(self._live_transcript_sources) > 64:
                    self._live_transcript_sources.clear()
                self._live_transcript_sources[tid] = src
            return
        if ev_type == "output.transcript.delta":
            txt_delta = str(payload.get("text") or payload.get("delta") or "")
            if txt_delta:
                tid = str(payload.get("transcript_id") or "")
                src = self._live_transcript_sources.get(tid, "model")
                self._live_turn_model = active_model
                if src == "user":
                    turn.fragments.append(txt_delta)
                    await send_ws(
                        {"type": "transcript", "speaker": "owner", "text": txt_delta, "decision": "execute", "liveInput": True, "append": True}
                    )
                else:
                    self._flush_live_user_buf(turn, active_model)
                    self._live_ai_turn_buf.append(txt_delta)
                    if refresh_hot:
                        self._hot_until = time.monotonic() + _hot_window_for_model(active_model)
                    await send_ws({"type": "ai_transcript", "text": txt_delta, "append": True, "model": active_model})
            return
        if ev_type == "output.transcript.end":
            tid = str(payload.get("transcript_id") or "")
            if self._live_transcript_sources.get(tid, "model") == "user":
                self._flush_live_user_buf(turn, active_model)
            else:
                self._flush_live_ai_buf(active_model)
                await send_ws({"type": "ai_transcript_done"})
            return
        if ev_type in ("output.text.delta", "output.text", "output.audio_transcript.delta", "output.audio_transcript"):
            out_txt = str(payload.get("delta") or payload.get("text") or "")
            if out_txt:
                if refresh_hot:
                    self._hot_until = time.monotonic() + _hot_window_for_model(active_model)
                await send_ws({"type": "ai_transcript", "text": out_txt, "append": True, "model": active_model})
            return
        if ev_type in ("input.audio_transcript.delta", "input.audio_transcript", "input.transcript"):
            in_txt = str(payload.get("delta") or payload.get("text") or "")
            if in_txt:
                if ev_type != "input.audio_transcript.delta":
                    turn.fragments.clear()
                turn.fragments.append(in_txt)
                await send_ws(
                    {"type": "transcript", "speaker": "owner", "text": in_txt, "decision": "execute", "liveInput": True, "append": True}
                )
            return
        if ev_type == "output.interrupted":
            await send_ws({"type": "interrupted"})
            return
        if ev_type in ("turn.complete", "output.done", "output.audio.end"):
            self._flush_live_user_buf(turn, active_model)
            self._flush_live_ai_buf(active_model)
            await send_ws({"type": "ai_transcript_done"})
            return
        if ev_type == "interaction.status_update" and payload.get("status") == "completed":
            await send_ws({"type": "ai_transcript_done"})
            return
        if ev_type == "function_call":
            if refresh_hot:
                self._hot_until = time.monotonic() + _hot_window_for_model(active_model)
            fc_id = str(payload.get("call_id") or payload.get("id") or "")
            fc_name = str(payload.get("name") or "")
            fc_args = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
            if fc_name == "voice_noop_ignore":
                await ws_live.send(json.dumps({"event_type": "function_result", "call_id": fc_id, "result": {"ignored": True}}))
                return
            res = await self._call_live_tool(turn, fc_id, fc_name, fc_args, client_name, client_id, active_model)
            if res.get("ok") or res.get("mode") == "awaiting_approval":
                self._live_turn_tools.append(fc_name)
            self._append_voice_log({
                "role": "tool", "tool": fc_name, "args": self._compact_log_args(fc_args),
                "ok": bool(res.get("ok")), "spokenSummary": str(res.get("spokenSummary") or ""),
                "error": str(res.get("error") or ""), "model": active_model,
            })
            await ws_live.send(json.dumps({"event_type": "function_result", "call_id": fc_id, "result": res}))
            await send_ws({"type": "tool_executed", "tool": fc_name, "result": res})
            await self._maybe_push_live_viewport_frame(ws_live, proto, settings, force=True)
            return

        sc = payload.get("serverContent")
        if isinstance(sc, dict):
            if sc.get("interrupted"):
                await send_ws({"type": "interrupted"})
            in_tr = sc.get("inputTranscription")
            if isinstance(in_tr, dict) and in_tr.get("text"):
                self._live_turn_model = active_model
                turn.fragments.append(str(in_tr["text"]))
                await send_ws(
                    {
                        "type": "transcript",
                        "speaker": "owner",
                        "text": str(in_tr["text"]),
                        "decision": "execute",
                        "liveInput": True,
                        "append": True,
                    }
                )
            out_tr = sc.get("outputTranscription")
            has_out_tr = False
            if isinstance(out_tr, dict) and out_tr.get("text"):
                has_out_tr = True
                self._live_turn_model = active_model
                self._flush_live_user_buf(turn, active_model)
                self._live_ai_turn_buf.append(str(out_tr["text"]))
                if refresh_hot:
                    self._hot_until = time.monotonic() + _hot_window_for_model(active_model)
                await send_ws({"type": "ai_transcript", "text": str(out_tr["text"]), "append": True, "model": active_model})
            mt = sc.get("modelTurn")
            if isinstance(mt, dict):
                for part in mt.get("parts") or []:
                    if not isinstance(part, dict):
                        continue
                    inl = part.get("inlineData")
                    if isinstance(inl, dict) and inl.get("data"):
                        self._last_ai_spoke_at = time.time()
                        if refresh_hot:
                            self._hot_until = time.monotonic() + _hot_window_for_model(active_model)
                        if self.get_settings().get("ttsEnabled", False):
                            await send_ws({"type": "pcm24_audio", "mime": inl.get("mimeType") or "audio/pcm;rate=24000", "data": inl["data"]})
                    if not has_out_tr and part.get("text") and not part.get("thought"):
                        if refresh_hot:
                            self._hot_until = time.monotonic() + _hot_window_for_model(active_model)
                        await send_ws({"type": "ai_transcript", "text": str(part["text"]), "append": True, "model": active_model})
            if sc.get("turnComplete") or sc.get("generationComplete"):
                self._flush_live_user_buf(turn, active_model)
                self._flush_live_ai_buf(active_model)
                await send_ws({"type": "ai_transcript_done"})

        tc = payload.get("toolCall")
        if isinstance(tc, dict):
            if refresh_hot:
                self._hot_until = time.monotonic() + _hot_window_for_model(active_model)
            fresps = []
            for fc in tc.get("functionCalls") or []:
                fc_id = str(fc.get("id") or "")
                fc_name = str(fc.get("name") or "")
                fc_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                if fc_name == "voice_noop_ignore":
                    fresps.append({"id": fc_id, "name": fc_name, "response": {"ignored": True}})
                    continue
                res = await self._call_live_tool(turn, fc_id, fc_name, fc_args, client_name, client_id, active_model)
                if res.get("ok") or res.get("mode") == "awaiting_approval":
                    self._live_turn_tools.append(fc_name)
                self._append_voice_log({
                    "role": "tool", "tool": fc_name, "args": self._compact_log_args(fc_args),
                    "ok": bool(res.get("ok")), "spokenSummary": str(res.get("spokenSummary") or ""),
                    "error": str(res.get("error") or ""), "model": active_model,
                })
                fresps.append({"id": fc_id, "name": fc_name, "response": res})
                await send_ws({"type": "tool_executed", "tool": fc_name, "result": res})
            if fresps:
                await ws_live.send(json.dumps({"toolResponse": {"functionResponses": fresps}}))
                await self._maybe_push_live_viewport_frame(ws_live, proto, settings, force=True)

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
        client_awake = False  # Per-socket, expires when the client returns to standby.
        listen_mode = settings.get("listenMode", "always_on")

        gws: Any = None
        gws_proto: str = "bidi"
        gws_model: str = str(settings.get("liveModel") or VALID_LIVE_MODELS[0])
        gws_key_idx: int = 0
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
                    "liveModel": gws_model or settings["liveModel"],
                    "activeKeyIndex": gws_key_idx + 1,
                }
            )
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})

        async def _close_hot_live(reason: str = "idle_timeout") -> None:
            nonlocal gws, gws_reader_task
            reader, gws_reader_task = gws_reader_task, None
            ws_live, gws = gws, None
            proto = gws_proto
            was_hot = self._gate_state == "hot_duplex"
            if was_hot:
                self._gate_state = "guarding"
                self._hot_until = 0.0
            hot_spk_buf.clear()
            try:
                await _cancel_and_wait(reader)
            finally:
                if ws_live is not None:
                    await self._close_live_ws(ws_live, proto)
            if was_hot and reason != "session_end" and gws is None:
                await _set_gate("guarding", 0.0)
                await _send({"type": "hot_window_closed", "reason": reason})

        async def _open_hot_live(opening_utterance: str = "", opening_pcm: bytes = b"") -> bool:
            nonlocal gws, gws_reader_task, gws_proto, gws_model, gws_key_idx
            if gws is not None:
                win_sec = _hot_window_for_model(gws_model)
                self._hot_until = time.monotonic() + win_sec
                await self._maybe_push_live_viewport_frame(gws, gws_proto, settings)
                if opening_pcm and gws_proto == "interactions":
                    try:
                        for off in range(0, len(opening_pcm), 3200):
                            await self._send_live_audio_chunk(gws, gws_proto, opening_pcm[off : off + 3200])
                        for _ in range(12):
                            await self._send_live_audio_chunk(gws, gws_proto, b"\x00" * 3200)
                    except Exception:
                        await _close_hot_live("send_error")
                        return False
                elif opening_utterance and gws_proto == "bidi":
                    try:
                        await self._send_live_text_turn(gws, gws_proto, opening_utterance)
                    except Exception:
                        await _close_hot_live("send_error")
                        return False
                await _set_gate("hot_duplex", win_sec)
                return True

            conn_res = await self._connect_with_key_rotation(settings, _send)
            if not conn_res:
                return False
            ws_live, proto, active_model, kidx, _inter_id = conn_res

            self._reset_live_turn()
            gws = ws_live
            gws_proto = proto
            gws_model = active_model
            gws_key_idx = kidx
            win_sec = _hot_window_for_model(active_model)
            await _set_gate("hot_duplex", win_sec)
            await _send(
                {
                    "type": "gemini_live_connected",
                    "model": active_model,
                    "protocol": proto,
                    "keyIndex": kidx + 1,
                    "fusionHot": True,
                }
            )
            await self._maybe_push_live_viewport_frame(ws_live, proto, settings, force=True)

            async def _read_gemini() -> None:
                turn = _LiveInput()
                try:
                    async for raw in ws_live:
                        txt = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                        try:
                            payload = json.loads(txt)
                        except ValueError:
                            continue
                        await self._handle_live_upstream_payload(
                            payload, turn=turn,
                            ws_live=ws_live,
                            proto=proto,
                            active_model=active_model,
                            kidx=kidx,
                            settings=settings,
                            send_ws=_send,
                            client_name="GameCraft 融合语音",
                            client_id="builtin:fusion",
                            refresh_hot=True,
                        )
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    if _is_rate_limit_error(exc):
                        self._mark_key_model_limited(kidx, active_model, f"Key #{kidx + 1} ({active_model}) 触发限流，已自动轮换")
                if gws is ws_live:
                    await _close_hot_live("upstream_closed")

            gws_reader_task = self._track(asyncio.create_task(_read_gemini(), name="GAS-FusionLiveReader"))
            if opening_pcm and proto == "interactions":
                try:
                    for off in range(0, len(opening_pcm), 3200):
                        await self._send_live_audio_chunk(ws_live, proto, opening_pcm[off : off + 3200])
                    for _ in range(12):
                        await self._send_live_audio_chunk(ws_live, proto, b"\x00" * 3200)
                except Exception:
                    await _close_hot_live("opening_send_err")
                    return False
            elif opening_utterance and proto == "bidi":
                try:
                    await self._send_live_text_turn(ws_live, proto, opening_utterance)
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

        async def _handle_guarded_utterance(
            text: str,
            speaker: str,
            sim: float,
            emotion: str,
            force_addressed: bool,
            opening_pcm: bytes = b"",
        ) -> None:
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

            if self._gate_state == "guarding" and settings.get("wakeWordEnabled", True) and not (client_awake or force_addressed):
                wm = match_wake_word(clean, settings.get("wakeWords"))
                if not wm:
                    self._last_transcript["decision"] = "ignore"
                    self._last_transcript["gateSource"] = "wake_standby"
                    await _send({"type": "transcript", **self._last_transcript, "reason": "待机守卫"})
                    await self._emit_ui({"type": "voice_live_status", "live": self.status()})
                    return
                matched_w, remainder = wm
                await _send({"type": "wake_triggered", "wakeWord": matched_w, "remainder": remainder})
                if not remainder:
                    if not await _open_hot_live(opening_utterance="", opening_pcm=b""):
                        await _set_gate("hot_duplex", _hot_window_for_model(settings.get("liveModel", "")))
                    await _send({"type": "reply", "spokenSummary": "我在听，请说…", "decision": "execute"})
                    return
                clean, force_addressed = remainder, True
            await _send({"type": "recognized", "text": clean})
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
                    "route": verdict.get("route") or "dispatch",
                    "choice": verdict.get("choice") or "none",
                    "confidence": verdict.get("confidence", 0.6),
                    "createdAt": time.time(),
                }
                self._active_suggestion = sug
                await self._emit_ui({"type": "voice_live_suggestion", "suggestion": sug})
                await self._emit_ui({"type": "voice_live_status", "live": self.status()})
                await _send({"type": "suggestion", "suggestion": sug})
                return

            if verdict.get("route") != "accept_suggestion":
                self._active_suggestion = None
                await self._emit_ui({"type": "voice_live_suggestion", "suggestion": None})

            # Fast Lane (<0.4s local execution for stop / undo / quick pick / view switch)
            if self._is_instant_hot_command(clean, verdict):
                await self._send_local_spoken_reply(clean, verdict, settings, _send, fast_lane=True)
                return

            # Full-Duplex Hot Lane -> Open Gemini 4 Live + 20s zero-lag direct audio window!
            opened = await _open_hot_live(opening_utterance=clean, opening_pcm=opening_pcm)
            if not opened:
                await self._send_local_spoken_reply(clean, verdict, settings, _send, fallback_local=True)
            elif gws_proto == "interactions" and not opening_pcm:
                # Live Interactions API rejects discrete text turns, so answer text_sim immediately via routed reply
                await self._send_local_spoken_reply(clean, verdict, settings, _send, fast_lane=True)

        async def _flush_guarded_pcm(force_addressed: bool) -> None:
            nonlocal in_speech, silence_frames, speech_frames
            raw = bytes(pcm_buf)
            pcm_buf.clear()
            in_speech = False
            silence_frames = 0
            speech_frames = 0
            if len(raw) < 4800:
                return
            if self.voice_adapter.external_voice_active():
                await _send({"type": "yielded", "reason": "external_voice_active"})
                return
            speaker, sim = await self.identify_speaker(raw)
            if speaker != "owner":
                await _send({"type": "asr_empty", "reason": "voiceprint", "error": _VOICEPRINT_MISS})
                return
            text, emotion, _ = await self.transcribe_pcm(raw)
            if text:
                await _handle_guarded_utterance(text, speaker, sim, emotion, force_addressed, opening_pcm=raw)
            else:
                await _send({"type": "asr_empty", "error": self._last_asr_error or _UNCLEAR})

        hot_pre_roll: deque[bytes] = deque(maxlen=4)
        guard_pre_roll: deque[bytes] = deque(maxlen=4)
        hot_hangover_until = 0.0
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
                            await self._maybe_push_live_viewport_frame(gws, gws_proto, settings)
                            # Background bystander check if owner voiceprint enrolled
                            if self._owner_embedding:
                                hot_spk_buf.extend(raw_bytes)
                                if len(hot_spk_buf) >= 32000:  # 1.0s of active speech
                                    probe = bytes(hot_spk_buf)
                                    hot_spk_buf.clear()
                                    spk, _ = await self.identify_speaker(probe)
                                    if spk == "owner":
                                        self._hot_until = time.monotonic() + _hot_window_for_model(gws_model)
                                    elif spk == "other":
                                        # Bystander/phone interrupted -> immediately retract gate!
                                        await _close_hot_live("bystander_voiceprint_detected")
                                        continue
                            else:
                                self._hot_until = time.monotonic() + _hot_window_for_model(gws_model)
                        now_m = time.monotonic()
                        if rms >= 0.004:
                            chunks_to_send = list(hot_pre_roll) + [raw_bytes]
                            hot_pre_roll.clear()
                            hot_hangover_until = now_m + 0.55
                        elif now_m <= hot_hangover_until:
                            chunks_to_send = [raw_bytes]
                        else:
                            hot_pre_roll.append(raw_bytes)
                            chunks_to_send = []
                        if chunks_to_send:
                            try:
                                for chunk in chunks_to_send:
                                    await self._send_live_audio_chunk(gws, gws_proto, chunk)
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

                    if await self._detect_speech(raw_bytes, rms):
                        if not in_speech:
                            in_speech = True
                            speech_frames = 0
                            silence_frames = 0
                            for pre in guard_pre_roll:
                                pcm_buf.extend(pre)
                            guard_pre_roll.clear()
                            await _send({"type": "vad", "speaking": True})
                        pcm_buf.extend(raw_bytes)
                        speech_frames += 1
                        silence_frames = 0
                        if len(pcm_buf) > 16000 * 2 * 15:
                            await _flush_guarded_pcm(force_addressed=False)
                    elif in_speech:
                        pcm_buf.extend(raw_bytes)
                        silence_frames += 1
                        if silence_frames >= 4:
                            await _send({"type": "vad", "speaking": False, "discarded": speech_frames < 2})
                            if speech_frames >= 2:
                                await _flush_guarded_pcm(force_addressed=False)
                            else:
                                pcm_buf.clear()
                                in_speech = False
                    else:
                        guard_pre_roll.append(raw_bytes)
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
                    await _cancel_and_wait(self._cancel_tts())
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
                elif mtype == "voice_awake":
                    if client_awake or self.voice_adapter.external_voice_active():
                        continue
                    client_awake = True
                    remainder = str(data.get("text") or "").strip()
                    if remainder:
                        await _handle_guarded_utterance(remainder, "owner", 1.0, "", True)
                elif mtype == "text_sim":
                    speaker = str(data.get("speaker") or "owner")
                    sim_text = str(data.get("text") or "")
                    if self._gate_state == "hot_duplex" and gws is not None:
                        if speaker == "other":
                            self._record_context("other", sim_text, "NEUTRAL")
                            await _close_hot_live("bystander_voiceprint_detected")
                            await _send({"type": "transcript", "speaker": "other", "text": sim_text, "decision": "ignore", "reason": "旁人介入已自动收闸"})
                        else:
                            await self.process_local_utterance(text=sim_text, speaker=speaker,
                                                               force_addressed=True, send_ws=_send)
                    else:
                        await _handle_guarded_utterance(
                            sim_text,
                            speaker,
                            float(data.get("similarity", 1.0 if speaker == "owner" else 0.2)),
                            str(data.get("emotion") or "NEUTRAL"),
                            bool(data.get("forceAddressed", False)),
                        )
        finally:
            try:
                await _cancel_and_wait(hot_guard_task)
            finally:
                await _close_hot_live("session_end")

    async def _run_local_hybrid_bridge(self, websocket: Any, settings: dict[str, Any]) -> None:
        """Receives 16kHz Int16 PCM frames or simulated text turns, runs VAD -> Voiceprint -> ASR -> Decision-2 -> TTS."""
        pcm_buf = bytearray()
        in_speech = False
        silence_frames = 0
        speech_frames = 0
        ptt_active = False
        client_awake = False  # Per-socket, expires when the client returns to standby.
        listen_mode = settings.get("listenMode", "always_on")

        async def _send(msg: dict[str, Any]) -> None:
            await websocket.send_json(msg)

        pre_roll: deque[bytes] = deque(maxlen=4)

        async def _flush_utterance(force_addressed: bool) -> None:
            nonlocal pcm_buf, in_speech, silence_frames, speech_frames
            raw = bytes(pcm_buf)
            pcm_buf.clear()
            in_speech = False
            silence_frames = 0
            speech_frames = 0
            if len(raw) < 4800:  # 150 ms at 16 kHz
                return
            if self.voice_adapter.external_voice_active():
                await _send({"type": "yielded", "reason": "external_voice_active"})
                return

            speaker, sim = await self.identify_speaker(raw)
            if speaker != "owner":
                await _send({"type": "asr_empty", "reason": "voiceprint", "error": _VOICEPRINT_MISS})
                return
            text, emotion, asr_backend = await self.transcribe_pcm(raw)
            if not text:
                await _send({"type": "asr_empty", "error": self._last_asr_error or _UNCLEAR})
                return
            await _send({"type": "recognized", "text": text})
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

                # Same quiet-speech detector and pre-roll as fusion mode.
                if await self._detect_speech(raw_bytes, rms):
                    if not in_speech:
                        for chunk in pre_roll:
                            pcm_buf.extend(chunk)
                        pre_roll.clear()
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
                    if silence_frames >= 4:
                        await _send({"type": "vad", "speaking": False, "discarded": speech_frames < 2})
                        if speech_frames >= 2:
                            await _flush_utterance(force_addressed=False)
                        else:
                            pcm_buf.clear()
                            in_speech = False
                else:
                    pre_roll.append(raw_bytes)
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
                await _cancel_and_wait(self._cancel_tts())
            elif mtype == "ptt_start":
                listen_mode = "push_to_talk"
                ptt_active = True
                pcm_buf.clear()
            elif mtype == "ptt_end":
                ptt_active = False
                await _flush_utterance(force_addressed=True)
            elif mtype == "set_listen_mode":
                listen_mode = str(data.get("listenMode") or "always_on")
            elif mtype == "voice_awake":
                if client_awake or self.voice_adapter.external_voice_active():
                    continue
                client_awake = True
                if data.get("text"):
                    await self.process_local_utterance(text=str(data["text"]), force_addressed=True, send_ws=_send)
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
        """Full-duplex cloud bridge to Gemini Live (`BidiGenerateContent` & `Live Interactions API`)
        with automatic multi-key rotation, model fallback, and on-demand 3D viewport vision push.
        """
        async def _send(msg: dict[str, Any]) -> None:
            await websocket.send_json(msg)

        conn_res = await self._connect_with_key_rotation(settings, _send)
        if not conn_res:
            self._gate_state = "guarding"
            await self._run_local_hybrid_bridge(websocket, settings)
            return

        gws, proto, active_model, kidx, _inter_id = conn_res
        self._reset_live_turn()
        self._gate_state = "hot_duplex"
        tasks: list[asyncio.Task[Any]] = []
        try:
            await websocket.send_json(
                {
                    "type": "gemini_live_connected",
                    "model": active_model,
                    "protocol": proto,
                    "keyIndex": kidx + 1,
                }
            )
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})
            frame_requested = asyncio.Event()

            async def _push_frames() -> None:
                await self._maybe_push_live_viewport_frame(gws, proto, settings, force=True)
                while True:
                    await frame_requested.wait()
                    frame_requested.clear()
                    await self._maybe_push_live_viewport_frame(gws, proto, settings)

            async def _client_to_gemini() -> None:
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    raw_bytes = msg.get("bytes")
                    if raw_bytes:
                        if self.voice_adapter.external_voice_active():
                            continue
                        if _rms_energy(raw_bytes) >= 0.015:
                            frame_requested.set()
                        await self._send_live_audio_chunk(gws, proto, raw_bytes)
                    elif msg.get("text"):
                        try:
                            data = json.loads(msg["text"])
                        except ValueError:
                            continue
                        if data.get("type") in ("voice_awake", "text_sim") and data.get("text"):
                            if self.voice_adapter.external_voice_active():
                                continue
                            await self.process_local_utterance(
                                text=str(data["text"]), speaker=str(data.get("speaker") or "owner"),
                                force_addressed=True, send_ws=_send,
                            )
                        elif data.get("type") == "barge_in":
                            await _cancel_and_wait(self._cancel_tts())
                        elif data.get("type") == "ping":
                            await websocket.send_json({"type": "pong"})

            async def _gemini_to_client() -> None:
                turn = _LiveInput()
                async for raw in gws:
                    txt = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                    try:
                        payload = json.loads(txt)
                    except ValueError:
                        continue
                    await self._handle_live_upstream_payload(
                        payload, turn=turn,
                        ws_live=gws,
                        proto=proto,
                        active_model=active_model,
                        kidx=kidx,
                        settings=settings,
                        send_ws=websocket.send_json,
                        client_name="Gemini Live 内置",
                        client_id="builtin:gemini_live",
                        refresh_hot=False,
                    )

            tasks.append(asyncio.create_task(_client_to_gemini(), name="GAS-VoiceUplink"))
            tasks.append(asyncio.create_task(_gemini_to_client(), name="GAS-VoiceDownlink"))
            tasks.append(asyncio.create_task(_push_frames(), name="GAS-VoiceViewport"))
            done, _ = await asyncio.wait(tasks[:2], return_when=asyncio.FIRST_COMPLETED)
            for d in done:
                if d.cancelled():
                    continue
                exc = d.exception()
                if exc and not isinstance(exc, asyncio.CancelledError):
                    if _is_rate_limit_error(exc):
                        self._mark_key_model_limited(kidx, active_model, f"Key #{kidx + 1} ({active_model}) 限流，已自动切 Key")
                    raise exc
        finally:
            try:
                await _cancel_and_wait(*tasks)
            finally:
                await self._close_live_ws(gws, proto)
