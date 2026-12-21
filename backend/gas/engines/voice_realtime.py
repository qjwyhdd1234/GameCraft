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
from collections import deque
import io
import json
import math
import os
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
from .proxy import create_async_http_client, resolve_proxy_settings
from .voice_adapter import ENGINE_NEUTRAL_TOOLS, VOICE_MCP_INSTRUCTIONS, VOICE_MCP_TOOL_SPECS, VoiceAdapterEngine
from .voice_intent_engine import sanitize_spoken_summary
from .voice_navigation import CONTENT_REQUEST, VOICE_MUTATING_WORKBENCH_ACTIONS, match_navigation
from .forest import denser, wants_forest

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
    nt = _norm_wake_text(raw)
    matched_preset = ""
    if nt:
        for pid, words in WAKE_WORD_PRESETS.items():
            if match_wake_word(raw, words):
                matched_preset = pid
                break
    is_confirm = bool(nt and (nt in _ONB_CONFIRM or any(k in nt for k in ("同意","确认","确定","授权","就这个","没错","没问题"))))
    is_retry = bool(nt and (nt in _ONB_RETRY or any(k in nt for k in ("不对","重来","换一个","错了"))))
    is_next = bool(nt and (nt in _ONB_NEXT or any(k in nt for k in ("下一步","跳过","继续","进入工作台"))))
    wake_matched = False
    if expected_name and raw:
        # Accept either variant, including the bilingual labels sent by older clients.
        variants = [v.strip().lower() for v in expected_name.split(" / ")]
        expected = next((words for pid, words in WAKE_WORD_PRESETS.items()
                         if any(v == pid or v in {w.lower() for w in words} for v in variants)), [expected_name])
        wake_matched = bool(match_wake_word(raw, expected))
    extracted, reject_reason = ("", "")
    if phase == "pick_name" and raw and not matched_preset and not is_confirm and not is_retry and not is_next:
        extracted, reject_reason = extract_custom_wake_word(raw)
    return {"transcript": raw, "matchedPreset": matched_preset, "extractedWakeWord": extracted, "rejectReason": reject_reason, "isConfirm": is_confirm, "isRetry": is_retry, "isNext": is_next, "wakeMatched": wake_matched}

VALID_ENGINES = ("fusion_auto", "local_hybrid", "gemini_live")
VALID_LISTEN_MODES = ("always_on", "push_to_talk")
WAKE_WORD_PRESETS: dict[str, list[str]] = {
    "jarvi": ["贾维", "嘿贾维", "你好贾维", "Jarvi", "Hey Jarvi", "Hi Jarvi"],
    "steve": ["史蒂夫", "嘿史蒂夫", "你好史蒂夫", "Steve", "Hey Steve", "Hi Steve"],
    "gamecraft": ["GameCraft", "嘿GameCraft", "Hey GameCraft", "Hi GameCraft", "Game Craft"],
}
DEFAULT_WAKE_PRESET = "jarvi"
DEFAULT_WAKE_WORDS = list(WAKE_WORD_PRESETS[DEFAULT_WAKE_PRESET])
_WAKE_HOMOPHONE_MAP: dict[str, tuple[str, ...]] = {
    "贾维": ("佳维", "家维", "嘉维", "加维", "甲维", "假维", "贾威", "贾伟", "贾卫", "贾唯", "贾微", "贾为"),
    "jarvi": ("jarvy", "jarvee", "jarvie", "javi", "jarvis"),
    "史蒂夫": ("斯蒂夫", "史提夫", "施蒂夫", "史地夫", "世蒂夫", "师蒂夫", "史蒂芙", "斯蒂芙", "是蒂夫", "石蒂夫", "司蒂夫", "时蒂夫", "史迪夫", "斯迪夫", "史弟夫", "斯提夫", "斯地夫", "狮蒂夫"),
    "steve": ("steev", "steeve", "stiv", "stev", "steef", "stieve", "steave"),
}
_SLEEP_EXACT_WORDS = set(["停", "停下", "停一下", "停止", "停吧", "停下来", "快停", "快停下", "先停", "先停下", "先停一下", "别说了", "别讲了", "别做了", "别弄了", "别动了", "先别说了", "可以停了", "打住", "住手", "住口", "暂停", "暂停一下", "取消", "算了", "闭嘴", "闭麦", "关麦", "好了", "好了好了", "行了", "行了行了", "可以了", "够了", "退出", "退出吧", "退出了", "先退出", "退出语音", "退出对话", "退出监听", "退出聆听", "退出助手", "退出语音助手", "帮我退出", "关闭语音助手", "关掉语音助手", "结束", "结束了", "结束吧", "先结束", "先退下", "先待机", "回待机吧", "进入待机", "进入休眠", "退下", "退下吧", "下去吧", "拜拜", "再见", "休息", "休息吧", "先休息", "先这样", "先这样吧", "就这样", "就这样吧", "不用了", "不需要了", "没事了", "没别的事了", "回去吧", "待机", "回待机", "休眠", "关闭语音", "关掉语音", "停止聆听", "停止监听", "结束对话", "结束语音", "晚安", "stop", "stopit", "stopnow", "stoplistening", "halt", "pause", "cancel", "abort", "quit", "exit", "shutup", "quiet", "silence", "enough", "thatsenough", "alldone", "done", "nevermind", "nvm", "dismiss", "standby", "sleep", "gotosleep", "rest", "bye", "byebye", "goodbye", "seeya", "goodnight"])
_SLEEP_SUFFIXES = tuple(["停下", "停一下", "停止", "停吧", "停下来", "别说了", "别讲了", "别做了", "打住", "住手", "暂停", "取消", "算了", "闭嘴", "闭麦", "关麦", "退出", "退出吧", "退出了", "退出语音", "退出对话", "退出监听", "退出聆听", "退出助手", "结束语音", "进入待机", "进入休眠", "退下", "拜拜", "再见", "休息吧", "先这样", "关闭语音", "关掉语音", "停止聆听", "停止监听", "结束对话", "不用了", "没事了", "回去吧", "回待机", "休眠", "stop", "stopnow", "stoplistening", "cancel", "pause", "sleep", "standby", "dismiss", "bye", "goodbye", "nevermind"])

def _norm_wake_text(text: str) -> str:
    return re.sub(r"[\s,，。！？!?、;；:：'“”‘’\-_.~～\"]+", "", (text or "").strip().lower())

def match_wake_word(text: str, wake_words: list[str] | None = None) -> tuple[str, str] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    words = [str(w).strip() for w in (wake_words or DEFAULT_WAKE_WORDS) if str(w).strip()] or list(DEFAULT_WAKE_WORDS)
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
        if re.fullmatch(r"(?:嘿|黑|你好|hey)?(?:甲ia鱼|[甲贾驾][鱼余于]|驾驭|[jx]iayuu?)", _norm_wake_text(raw)):
            return ("甲鱼" if "甲鱼" in words else "贾维", "")
    if "贾维" in words:
        if re.fullmatch(r"(?:嘿|黑|你好|hey)?(?:jiawei|xiawei)", _norm_wake_text(raw)):
            return ("贾维", "")
        if re.fullmatch(r"(?:嘿|黑|你好|hey)(?:假为|甲为|佳为|嘉为|家为)", _norm_wake_text(raw)):
            return ("贾维", "")
        alias = re.match(r"^(?:嘿|黑|你好)?[\s,，]*(?:假为|甲为|佳为|嘉为|家为|甲鱼|贾鱼|驾驭)[\s,，。!！]*(?=请|帮我|打开|关闭|切换|看看|展开|进入|调出|把界面|能听|你能听)", raw)
        if alias:
            return ("贾维", raw[alias.end():].strip())
    cands: list[tuple[str, str]] = []
    seen_nw: set[str] = set()
    def _add(nw: str, orig: str) -> None:
        if nw and nw not in seen_nw:
            seen_nw.add(nw)
            cands.append((nw, orig))
    for w in words:
        nw = _norm_wake_text(w)
        _add(nw, w)
        for base, homos in _WAKE_HOMOPHONE_MAP.items():
            if base in nw:
                for h in homos:
                    _add(nw.replace(base, h), w)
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
DEFAULT_TTS_VOICE = "zh-CN-XiaoxiaoNeural"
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
_STOP_RE = re.compile(r"(停一下|别改了|先停|急停|全部停止|stop now|cancel that|abort)", re.IGNORECASE)
_UNDO_RE = re.compile(r"(撤回|撤销|复原|还原|改回去|恢复原样|undo|revert)", re.IGNORECASE)
_APPROVE_RE = re.compile(r"(确认执行|放行|允许执行|可以开始|确认修改|approve|confirm execute)", re.IGNORECASE)
_REJECT_RE = re.compile(r"(算了|取消吧|拒绝|别执行|不要改|reject|cancel execution)", re.IGNORECASE)
_PROGRESS_RE = re.compile(r"(?:你|现在|目前|刚才的|这个|那个|森林|地图|任务|生成|工作|的|请问|帮我|看一下)*(?:在做吗|做得怎么样了?|进度(?:如何|怎么样|到哪了)?|做到哪(?:里|一步)?了|做好了?吗|做完了?吗|还在做吗|有没有在做|生成好了?吗)[呢啊？?。!！]*")
_SHORT_PICK = re.compile(r"(?:方案\s*)?([abc])[。！!]*", re.I)
_EXPLICIT_PICK = re.compile(r"(?:我|那我|我们)?(?:就)?(?:选|选择|用|采用)(?:了)?\s*(?:方案)?\s*(?:[abc]|第[一二三][个套])(?:吧|了)?[。！!]*", re.I)
_CHOICE_A_RE = re.compile(r"((?:预览|确认|选|preview)\s*a(?![a-z])|方案\s*a|第一个|第一套|切\s*a|option\s*a|first one)", re.IGNORECASE)
_CHOICE_B_RE = re.compile(r"((?:预览|确认|选|preview)\s*b(?![a-z])|方案\s*b|第二个|第二套|切\s*b|option\s*b|second one)", re.IGNORECASE)
_CHOICE_C_RE = re.compile(r"((?:预览|确认|选|preview)\s*c(?![a-z])|方案\s*c|第三个|第三套|切\s*c|option\s*c|third one)", re.IGNORECASE)
_PREVIEW_RE = re.compile(r"(试看|看看效果|预览|切一下|切换看看|preview|try)", re.IGNORECASE)
_CANCEL_PREVIEW_RE = re.compile(r"取消(预览|方案)?|放弃预览|cancel preview", re.I)
_OBJECT_IDEA_RE = re.compile(r"(?:盏|台灯|路灯|吊灯|壁灯|lamp).*?(?:方案|方向|看看|选项)", re.I)
_COMMIT_RE = re.compile(r"(确认(?:方案|提交|落地|[ABC])?|就选|拍板|确认做|开始做|用这个|采用|commit|build it|go with)", re.IGNORECASE)
_TUNE_RE = re.compile(
    r"(雾淡|雾浓|亮一点|更亮|暗一点|更暗|暖一点|更暖|冷一点|更冷|晚.*小时|早.*小时|放大|缩小|贴地|鲜艳|泛光|brighter|darker|warmer|cooler|fog)",
    re.IGNORECASE,
)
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

def _match_local_ui_control(text: str) -> tuple[str, dict[str, Any]] | None:
    t = (text or "").strip()
    if not t:
        return None
    hit = match_navigation(t)
    if hit:
        h_action, h_payload = hit
        if (
            h_action == "ui.workbench_action"
            and str((h_payload or {}).get("action") or "").strip() in VOICE_MUTATING_WORKBENCH_ACTIONS
        ):
            return None
        return hit
    if CONTENT_REQUEST.search(t) and not re.search(r"(?:软件界面|界面|主题|深色模式|暗色模式|浅色模式)", t):
        return None
    if re.search(r"(别|不要|不用|不许|不能|不想|先不|不需要|并非).{0,5}(打开|关|切|改|进入|展开|显示|收起)", t):
        return None
    if re.search(r"(打开|开启|恢复).{0,4}(语音播报|播报|朗读|语音回复|声音)|^(开声|读出来|说话吧)$", t):
        return ("voice.set_tts", {"enabled": True})
    if re.search(r"(关闭|关掉|停止).{0,4}(语音播报|播报|朗读|语音回复|声音)|^(静音|仅文字|只看文字|闭嘴|别说话|别读了)$", t):
        return ("voice.set_tts", {"enabled": False})
    if re.search(r"(关闭|关掉|暂停|停止).{0,4}(语音|麦克风|监听|听写)|^(闭麦|先休息|暂停语音)$", t):
        return ("voice.stop", {})
    if re.search(r"(浅色|亮色|白色|白天|日间|light\s*mode)", t, re.I) and re.search(r"(界面|主题|模式|背景|颜色|调成|切|换|变|light)", t, re.I):
        return ("ui.set_theme", {"theme": "light"})
    if re.search(r"(深色|暗色|黑色|夜间|黑夜|dark\s*mode)", t, re.I) and re.search(r"(界面|主题|模式|背景|颜色|调成|切|换|变|dark)", t, re.I):
        return ("ui.set_theme", {"theme": "dark"})
    if re.search(r"(跟随系统|系统主题|system\s*theme)", t, re.I):
        return ("ui.set_theme", {"theme": "system"})
    if re.search(r"(打开|开启|进入|看下|看看).{0,4}(设置|偏好|配置)", t):
        return ("ui.toggle_panel", {"panel": "settings", "open": True})
    if re.search(r"(关闭|关掉|退出).{0,4}(设置|偏好|配置)", t):
        return ("ui.toggle_panel", {"panel": "settings", "open": False})
    if re.search(r"(打开|开启|进入|看下|看看).{0,4}(进化控制台|自进化|进化面板)", t):
        return ("ui.toggle_panel", {"panel": "evolution", "open": True})
    if re.search(r"(关闭|关掉|退出).{0,4}(进化控制台|自进化|进化面板)", t):
        return ("ui.toggle_panel", {"panel": "evolution", "open": False})
    if re.search(r"(打开|展开|显示).{0,4}(侧边栏|历史列表|会话列表)", t):
        return ("ui.toggle_panel", {"panel": "sidebar", "open": True})
    if re.search(r"(关闭|关掉|收起|隐藏).{0,4}(侧边栏|历史列表|会话列表)", t):
        return ("ui.toggle_panel", {"panel": "sidebar", "open": False})
    if re.search(r"(收起|折叠|隐藏|关掉).{0,4}(右侧|右边|右栏|工作台)", t):
        return ("ui.set_layout", {"rightPaneCollapsed": True})
    if re.search(r"(展开|打开|显示).{0,4}(右侧|右边|右栏|工作台)", t):
        return ("ui.set_layout", {"rightPaneCollapsed": False})
    if re.search(r"(打开|切到|切换).{0,4}(网页伴侣|Gemini\s*网页)", t, re.I):
        return ("ui.set_left_view", {"mode": "gemini_web"})
    if re.search(r"(关闭|关掉|退出).{0,4}(网页伴侣|Gemini\s*网页)|(回到|切回).{0,4}(统一对话|主对话)", t, re.I):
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
    """Trim quiet edges and apply bounded gain. Count 20 ms of voiced audio per block."""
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
    return (x * (32768 * gain)).clip(-32768, 32767).astype("<i2").tobytes(), len(voiced) * 20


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
        self._asr_lock = threading.Lock()
        self._sherpa_asr: Any = None
        self._sherpa_spk: Any = None
        self._sherpa_vad: Any = None
        self._tts_epoch: int = 0
        self._tts_task: asyncio.Task | None = None
        self._download_state: dict[str, Any] = {
            "downloading": False,
            "stage": "",
            "progress": 0,
            "error": "",
        }
        self._download_task: asyncio.Task[Any] | None = None

        # Multi-Account Key Pool & Auto-Fallback state (Free-tier anti-rate-limit!)
        self._active_key_idx: int = 0
        self._active_live_model: str = ""
        self._key_cooldowns: dict[tuple[int, str], float] = {}
        self._model_cooldowns: dict[str, float] = {}
        self._asr_model_cooldowns: dict[str, float] = {}
        self._last_asr_error: str = ""
        self._decision_gate_disabled_until: float = 0.0
        self._fallback_notice: str = ""
        self._fallback_notice_ts: float = 0.0
        self._last_vision_push_ts: float = 0.0
        self._last_vision_frame_id: int = 0
        self._wb_stage_frame_jpeg: bytes = b""
        self._wb_stage_frame_id: int = 0
        self._wb_stage_frame_ts: float = 0.0
        self._wb_stage_editor: str = ""
        self._live_transcript_sources: dict[str, str] = {}
        self._transcript_log_ring: deque[dict[str, Any]] = deque(maxlen=200)
        self._live_user_turn_buf: list[str] = []
        self._live_ai_turn_buf: list[str] = []
        self._live_turn_model: str = ""
        self._live_turn_tools: list[str] = []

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
        return {
            "engine": engine,
            "listenMode": listen_mode,
            "liveModel": live_model,
            "ttsVoice": str(c.get("ttsVoice") or DEFAULT_TTS_VOICE),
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
            async with create_async_http_client(network_cfg=net_cfg, timeout=15.0) as client:
                for asr_model in asr_models:
                    r = await client.post(
                        f"{base}/v1beta/models/{asr_model}:generateContent",
                        params={"key": key},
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
                    self._last_asr_error = f"云端语音识别 {asr_model} HTTP {r.status_code}: {r.text[:120]}"
        except Exception as exc:
            self._last_asr_error = f"云端语音识别异常: {type(exc).__name__} {str(exc)[:100]}".strip()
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
        if _PROGRESS_RE.fullmatch(text):
            return {"decision": "execute", "confidence": 1.0, "route": "progress", "choice": "none", "source": "local_scene"}
        if wants_forest(text) or denser(text):
            return {"decision": "execute", "confidence": 1.0, **self._heuristic_route(text), "source": "local_scene"}
        if _SHORT_PICK.fullmatch(text) or _EXPLICIT_PICK.fullmatch(text) or _COMMIT_RE.search(text) or _PREVIEW_RE.search(text):
            active = self.voice_adapter.status().get("activeProposal")
            if isinstance(active, dict) and active.get("brainMode") == "forest" and active.get("status") in ("open", "previewing"):
                return {"decision": "execute", "confidence": 1.0, **self._heuristic_route(text), "source": "local_scene"}
        if _hearing_check(text):
            return {"decision": "execute", "confidence": 1.0, "route": "hearing_check",
                    "choice": "none", "source": "local_audio_check"}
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
        if not _BYSTANDER_HINT_RE.search(text) and not re.search(r"(不要|先不|别|不想|不用|不能|是否|能否|[?？])", text):
            if _OBJECT_IDEA_RE.search(text) or re.fullmatch(r"(?:预览\s*[ABC]|取消预览|再[亮暗暖冷]一点|更[亮暗暖冷]一点|确认提交|撤销(?:刚才的修改)?|停止)[。！! ]*", text, re.I):
                parsed = self._heuristic_route(text)
                if parsed["route"] in ("refine_proposal", "explore_intent", "steer_or_stop"):
                    return {"decision": "execute", "confidence": 0.98, **parsed, "source": "local_scene"}

        if force_addressed:
            route = self._heuristic_route(text)
            return {
                "decision": "execute",
                "confidence": 0.98,
                "route": route["route"],
                "choice": route["choice"],
                "source": "ptt_direct",
            }

        if not _BYSTANDER_HINT_RE.search(text):
            if _match_local_ui_control(text):
                return {"decision": "execute", "confidence": 0.97, "route": "ui_control", "choice": "none", "source": "local_fast_ui"}
            nav_hit = match_navigation(text)
            if (
                nav_hit
                and nav_hit[0] == "ui.workbench_action"
                and str((nav_hit[1] or {}).get("action") or "").strip() in VOICE_MUTATING_WORKBENCH_ACTIONS
            ):
                return {"decision": "execute", "confidence": 0.97, "route": "dispatch", "choice": "none", "source": "local_fast_dispatch"}
            if _CAPABILITY_RE.search(text):
                return {"decision": "execute", "confidence": 0.95, "route": "capability_qa", "choice": "none", "source": "local_fast_qa"}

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
                                "Clearly addressing GameCraft / MyCraft AI: giving a command, edit, choice (A/B/C), "
                                "stop/undo, answering GameCraft AI's question, or asking the assistant a direct question "
                                "(such as what it can do, how to use it, project status, or help)."
                            ),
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
                async with create_async_http_client(network_cfg=net_cfg, timeout=2.2) as client:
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
                        rt = ans.get("route") or {}
                        ck = ans.get("choice_key") or {}
                        probs = g.get("probabilities") or {}
                        p_exec = float(probs.get("execute") or 0.0)
                        p_sugg = float(probs.get("suggest") or 0.0)
                        p_ign = float(probs.get("ignore") or 0.0)
                        if p_ign >= 0.55 and not (_CAPABILITY_RE.search(text) and p_ign < 0.78):
                            decision = "ignore"
                            conf = p_ign
                        elif p_exec >= 0.62 or (_CAPABILITY_RE.search(text) and p_exec >= 0.35):
                            decision = "execute"
                            conf = max(p_exec, 0.75) if _CAPABILITY_RE.search(text) else p_exec
                        elif p_sugg + p_exec >= 0.48:
                            decision = "suggest"
                            conf = max(p_sugg, p_exec)
                        else:
                            decision = "ignore"
                            conf = p_ign
                        route_choice = "capability_qa" if _CAPABILITY_RE.search(text) else str(rt.get("choice") or "explore_intent")
                        return {
                            "decision": decision,
                            "confidence": round(conf, 3),
                            "probabilities": probs,
                            "route": route_choice,
                            "choice": str(ck.get("choice") or "none"),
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
        if _PROGRESS_RE.fullmatch(text):
            return {"route": "progress", "choice": "none"}
        if wants_forest(text):
            return {"route": "explore_intent", "choice": "none"}
        if denser(text):
            return {"route": "dispatch", "choice": "none"}
        if match := _SHORT_PICK.fullmatch(text):
            active = self.voice_adapter.status().get("activeProposal") or {}
            if active.get("brainMode") == "forest":
                return {"route": "refine_proposal", "choice": match[1].upper()}
        text = re.sub(r"选择了?|选了|采用了?|用(?:了)?方案|^(?:我)?用了?(?=\s*[abcABC])", "选", text)
        choice = "none"
        if _CHOICE_A_RE.search(text):
            choice = "A"
        elif _CHOICE_B_RE.search(text):
            choice = "B"
        elif _CHOICE_C_RE.search(text):
            choice = "C"

        if _OBJECT_IDEA_RE.search(text) and not _STOP_RE.search(text):
            return {"route": "explore_intent", "choice": "none"}
        if _APPROVE_RE.search(text) and choice == "none" and self.voice_adapter.status().get("pendingApprovals"):
            return {"route": "steer_or_stop", "choice": "none"}
        if _CANCEL_PREVIEW_RE.search(text) or _COMMIT_RE.search(text) or re.search(r"(再|更)(亮|暗|暖|冷)", text):
            active = self.voice_adapter.status().get("activeProposal")
            if isinstance(active, dict) and (active.get("scope") == "object" or active.get("brainMode") == "forest") and active.get("status") in ("open", "ready", "previewing"):
                return {"route": "refine_proposal", "choice": choice}
        if _STOP_RE.search(text) or _UNDO_RE.search(text) or _APPROVE_RE.search(text) or _REJECT_RE.search(text):
            return {"route": "steer_or_stop", "choice": choice}
        if _match_local_ui_control(text):
            return {"route": "ui_control", "choice": choice}
        if _CAPABILITY_RE.search(text):
            return {"route": "capability_qa", "choice": choice}
        if choice != "none" and (_EXPLICIT_PICK.fullmatch(text) or self.voice_adapter.status().get("activeProposal")):
            return {"route": "refine_proposal", "choice": choice}
        if _VIEW_RE.search(text):
            return {"route": "direct_view", "choice": choice}
        if _TUNE_RE.search(text) and not re.search(r"(方案|几个方向|梦幻|宫崎骏|童话|好玩|互动)", text):
            return {"route": "tune_live", "choice": choice}
        if re.search(r"(感觉|好像|想要|不够|太干|太闷|冷清|宫崎骏|梦幻|童话|好玩|互动|什么方向|不知道)", text):
            return {"route": "explore_intent", "choice": choice}
        return {"route": "dispatch", "choice": choice}

    async def _maybe_handle_stop_instead_of_sleep(self, text: str, send_ws: Any) -> bool:
        """If an explicit stop/cancel phrase arrives while jobs or approvals are active, stop them instead of sleeping."""
        raw = str(text or "").strip()
        norm = _norm_wake_text(raw)
        is_stop_phrase = bool(_STOP_RE.search(raw)) or norm in {
            "停", "停下", "停止", "停一下", "快停", "快停下", "先停", "先停下", "先停一下",
            "别做了", "别弄了", "取消", "算了", "stop", "stopnow", "cancel", "abort",
        }
        if not is_stop_phrase:
            return False
        st = self.voice_adapter.status()
        has_active_jobs = bool(st.get("activeJobs"))
        has_pending = bool(st.get("pendingApprovals"))
        if not has_active_jobs and not has_pending:
            return False
        action = "stop" if has_active_jobs else "reject"
        res = await self.voice_adapter.call_tool(
            "gamecraft_voice_steer_or_stop",
            {"action": action},
            client_name="GameCraft 内置语音",
            transport="ws",
            client_id="builtin:island",
        )
        await send_ws({
            "type": "reply",
            "spokenSummary": str(res.get("spokenSummary") or "已停止当前任务。"),
            "result": res,
        })
        return True

    # ------------------------------------------------------------------
    # Execute Routed Intent -> VoiceAdapter 9 Primitives
    # ------------------------------------------------------------------
    async def execute_routed_utterance(
        self,
        utterance: str,
        gate_verdict: dict[str, Any],
    ) -> dict[str, Any]:
        if _hearing_check(utterance):
            return {"ok": True, "mode": "sync", "spokenSummary": "能听到，你说的话我收到了。"}
        route = str(gate_verdict.get("route") or "explore_intent")
        choice = str(gate_verdict.get("choice") or "none")
        text = utterance.strip()

        if (_EXPLICIT_PICK.fullmatch(text) or _SHORT_PICK.fullmatch(text)) and not self.voice_adapter.status().get("activeProposal"):
            return {"ok": False, "mode": "sync", "spokenSummary": "当前会话没有可选方案，请先提出创作需求。"}
        if route == "progress" or _PROGRESS_RE.fullmatch(text):
            return await self.voice_adapter._tool_poll_status({})
        if re.search(r"(不要|别|先不|不用|不许|不想).{0,6}(选|种|生成|创建|执行|放行|采用|确认|撤销|提交|切换|打开|关掉|改|删|添加|写|调|做)", text):
            return {"ok": True, "mode": "sync", "spokenSummary": "没有执行这条操作。"}
        if route == "accept_suggestion" and self._active_suggestion:
            sug = self._active_suggestion
            self._active_suggestion = None
            await self._emit_ui({"type": "voice_live_suggestion", "suggestion": None})
            return await self.execute_routed_utterance(
                str(sug.get("utterance") or text),
                {"route": sug.get("route") or "explore_intent", "choice": sug.get("choice") or "none"},
            )

        if route == "capability_qa" or _CAPABILITY_RE.search(text):
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": (
                    "我是 GameCraft 语音助手，负责打开界面、切换视角和查询进度。建模、写代码和修改场景由后台 Agent 执行。"
                ),
            }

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
            # A bare letter only selects a card. An explicit choice or confirmation submits it.
            if _CANCEL_PREVIEW_RE.search(text):
                mode = "cancel"
            elif (_COMMIT_RE.search(text) or _EXPLICIT_PICK.fullmatch(text)) and not re.search(r"别|不要|不确认|不采用|先不|[?？]", text):
                mode = "commit"
            else:
                mode = "preview" if _PREVIEW_RE.search(text) or choice != "none" else "refine"
            want_imgs = bool(re.search(r"(画图|效果图|出图|概念图|看看图)", text))
            return await self.voice_adapter.call_tool(
                "gamecraft_voice_refine_or_commit",
                {
                    "choice": "" if choice == "none" else choice,
                    "tweaks": "" if _EXPLICIT_PICK.fullmatch(text) else text,
                    "mode": mode,
                    "want_images": want_imgs,
                    "user_confirmed": mode == "commit",
                },
                client_name="GameCraft 内置语音",
                transport="ws",
                client_id="builtin:island",
            )

        compound = re.match(r"^(?:请|先|帮我|给我)*(?:打开|进入|切到|切换到)(?:(?:建模|模型|地图|特效|角色)编辑器|(?:实体)?角色配置器)[，,。\s]*(?:然后|并且|并|再)?(.+)$", text)
        if compound and not match_navigation(text):
            return await self.voice_adapter.call_tool("gamecraft_voice_dispatch", {"instruction": text},
                                                      client_name="GameCraft 内置语音", transport="ws", client_id="builtin:island")
        ws_sys_hit = self._match_local_workspace_or_system(text)
        if ws_sys_hit and ws_sys_hit[1].get("action") in ("switch_project", "switch_session", "model_status", "updater_status", "updater_check"):
            t_name, t_params = ws_sys_hit
            return await self.voice_adapter.call_tool(t_name, t_params, client_name="GameCraft 内置语音", transport="ws", client_id="builtin:island")

        ui_hit = _match_local_ui_control(text)
        if (route == "ui_control" or ui_hit) and ui_hit:
            ui_action, ui_payload = ui_hit
            if ui_action == "voice.stop":
                return {"ok": True, "mode": "sync", "voiceStop": True, "spokenSummary": "已停止收音。"}
            if ui_action == "voice.set_tts":
                en = bool(ui_payload.get("enabled"))
                await self.update_settings({"ttsEnabled": en})
                return {"ok": True, "mode": "sync", "spokenSummary": "已打开语音播报。" if en else "已切回仅文字静音模式。"}
            if (
                ui_action == "ui.workbench_action"
                and str(ui_payload.get("action") or "").strip() in VOICE_MUTATING_WORKBENCH_ACTIONS
            ):
                return await self.voice_adapter.call_tool(
                    "gamecraft_voice_dispatch",
                    {"instruction": text},
                    client_name="GameCraft 内置语音",
                    transport="ws",
                    client_id="builtin:island",
                )
            return await self.voice_adapter.call_tool("gamecraft_voice_control_ui", {"action": ui_action, "payload": ui_payload}, client_name="GameCraft 内置语音", transport="ws", client_id="builtin:island")

        if CONTENT_REQUEST.search(text) or route in ("tune_live", "explore_intent"):
            return await self.voice_adapter.call_tool(
                "gamecraft_voice_dispatch",
                {"instruction": text},
                client_name="GameCraft 内置语音",
                transport="ws",
                client_id="builtin:island",
            )

        if route == "direct_view":
            dv_params = self._parse_director_voice_command(text)
            return await self.voice_adapter.call_tool(
                "gamecraft_voice_direct_view",
                dv_params,
                client_name="GameCraft 内置语音",
                transport="ws",
                client_id="builtin:island",
            )

        # Even if ambient gate routed a locate/region utterance to explore/dispatch, intercept pure director moves
        director_hit = self._parse_director_voice_command(text, strict=True)
        if director_hit:
            return await self.voice_adapter.call_tool(
                "gamecraft_voice_direct_view",
                director_hit,
                client_name="GameCraft 内置语音",
                transport="ws",
                client_id="builtin:island",
            )

        return await self.voice_adapter.call_tool(
            "gamecraft_voice_dispatch",
            {"instruction": text},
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
            {"route": sug.get("route") or "explore_intent", "choice": sug.get("choice") or "none"},
        )
        self._last_ai_spoke_at = time.time()
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})
        return {"ok": True, "result": res, "spokenSummary": res.get("spokenSummary", "")}

    # ------------------------------------------------------------------
    # Edge-TTS Neural Voice Synthesis (Zero-Cost, <300ms, CN+EN Bilingual)
    # ------------------------------------------------------------------
    def _cancel_tts(self) -> None:
        self._tts_epoch += 1
        if self._tts_task and not self._tts_task.done():
            self._tts_task.cancel()
        self._tts_task = None

    def _queue_tts(self, spoken: str, send_ws: Any) -> None:
        # Keep receiving microphone and interruption events during synthesis.
        self._cancel_tts()
        epoch = self._tts_epoch

        async def speak() -> None:
            try:
                audio = await self.synthesize_edge_tts_b64(spoken)
                if audio and epoch == self._tts_epoch and not self.voice_adapter.external_voice_active():
                    await send_ws({"type": "tts_audio", "mime": "audio/mpeg", "data": audio, "text": spoken})
            except Exception:
                # The reply is already visible. The client may have disconnected.
                return

        self._tts_task = asyncio.create_task(speak())

    async def synthesize_edge_tts_b64(self, text: str) -> str:
        clean = sanitize_spoken_summary(text, max_chars=120)
        if not clean:
            return ""
        voice = str(self.get_settings().get("ttsVoice") or DEFAULT_TTS_VOICE)
        proxy_cfg = resolve_proxy_settings(self.config_store.load().get("network"))
        proxy_url = proxy_cfg.get("effectiveProxy") or None
        tts_ep = self._tts_epoch
        try:
            import edge_tts

            comm = edge_tts.Communicate(clean, voice, proxy=proxy_url)
            buf = bytearray()
            async for chunk in comm.stream():
                if self._tts_epoch != tts_ep:
                    return ""
                if chunk.get("type") == "audio" and chunk.get("data"):
                    buf.extend(chunk["data"])
            return base64.b64encode(bytes(buf)).decode("ascii") if (buf and self._tts_epoch == tts_ep) else ""
        except Exception:
            return ""

    # ------------------------------------------------------------------
    # WebSocket Live Session Runner (`fusion_auto` | `local_hybrid` | `gemini_live`)
    # ------------------------------------------------------------------
    async def probe_wake_pcm(self, pcm16: bytes) -> dict[str, Any]:
        if not pcm16 or len(pcm16) < 4800:
            return {"ok": True, "text": "", "woke": False, "wakeWord": "", "remainder": ""}
        settings = self.get_settings()
        allow_fb = bool(settings.get("wakeCloudFallback", False))
        text, _, backend = await self.transcribe_pcm(pcm16, allow_cloud_fallback=allow_fb)
        clean = (text or "").strip()
        wm = match_wake_word(clean, settings.get("wakeWords")) if clean else None
        if wm and wm[1] and settings.get("engine") != "gemini_live" and getattr(self, "_owner_embedding", None):
            speaker, _ = await self.identify_speaker(pcm16)
            if speaker != "owner":
                return {"ok": False, "woke": False, "error": _VOICEPRINT_MISS}
        if not clean and self._last_asr_error:
            return {"ok": False, "woke": False, "error": self._last_asr_error, "asrBackend": backend}
        return {"ok": True, "text": clean, "woke": bool(wm), "wakeWord": wm[0] if wm else "", "remainder": wm[1] if wm else "", "asrBackend": backend, "cloudFallback": allow_fb}

    async def onboarding_listen_pcm(self, pcm16: bytes, *, phase: str = "pick_name", expected_name: str = "") -> dict[str, Any]:
        if not pcm16 or len(pcm16) < 4800:
            return {"ok": True, **parse_onboarding_intent("", phase=phase, expected_name=expected_name)}
        allow_fb = bool(self.get_settings().get("onboardingCloudFallback", False))
        text, _, backend = await self.transcribe_pcm(pcm16, allow_cloud_fallback=allow_fb)
        if not text and self._last_asr_error:
            return {"ok": False, "error": self._last_asr_error}
        return {"ok": True, "asrBackend": backend, "cloudFallback": allow_fb, **parse_onboarding_intent(text or "", phase=phase, expected_name=expected_name)}

    async def handle_live_websocket(self, websocket: Any) -> None:
        await websocket.accept()
        self._active_sessions += 1
        self._listening = True
        settings = self.get_settings()
        engine = settings["engine"]
        self._active_live_model = ""
        self._gate_state = "connecting" if engine == "gemini_live" and settings["hasGeminiKey"] else "guarding"
        self._hot_until = 0.0
        await self._emit_ui({"type": "voice_live_status", "live": self.status()})

        try:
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
                await websocket.send_json({"type": "error", "message": str(exc)[:220]})
            except Exception:
                pass
        finally:
            self._active_sessions = max(0, self._active_sessions - 1)
            if self._active_sessions == 0:
                self._cancel_tts()
                self._listening = False
                self._speaking = False
                self._gate_state = "idle"
                self._hot_until = 0.0
            await self._emit_ui({"type": "voice_live_status", "live": self.status()})

    @staticmethod
    def _match_local_workspace_or_system(text: str) -> tuple[str, dict[str, Any]] | None:
        t = (text or "").strip()
        if not t:
            return None
        if re.search(r"(检查更新|有没有新版本|检测更新|软件更新|查一下更新)", t):
            return ("gamecraft_voice_system", {"action": "updater_check"})
        if re.search(r"(开始更新|下载更新|应用更新|升级软件)", t):
            return ("gamecraft_voice_system", {"action": "updater_apply"})
        if re.search(r"(重启更新|重启完成更新)", t):
            return ("gamecraft_voice_system", {"action": "updater_restart"})
        if re.search(r"(最快节点|最快的节点|自动切节点|测速并切换)", t):
            return ("gamecraft_voice_system", {"action": "proxy_fastest"})
        if re.search(r"(代理测速|节点测速|测一下延迟|测速节点)", t):
            return ("gamecraft_voice_system", {"action": "proxy_test_delay"})
        m_node = re.search(r"(?:切换|切到|换到|改用)\s*(?:代理)?节点(?:到|为)?\s*([^\s，。,.!?！？]{1,30})", t)
        if m_node:
            return ("gamecraft_voice_system", {"action": "proxy_select", "node": m_node.group(1).strip()})
        if re.search(r"(代理状态|当前节点|看看代理|代理节点列表)", t):
            return ("gamecraft_voice_system", {"action": "proxy_nodes" if "列表" in t else "proxy_status"})
        if re.search(r"(脚本质检|检查脚本|静态检查|selene)", t, re.I):
            return ("gamecraft_voice_workspace", {"action": "qa_scripts"})
        if re.search(r"(模型预检|检查模型|3d\s*质检|模型质检)", t, re.I):
            return ("gamecraft_voice_workspace", {"action": "qa_model"})
        if re.search(r"(安全压测|防外挂|安全检查|安全质检)", t):
            return ("gamecraft_voice_workspace", {"action": "qa_security"})
        if re.search(r"(ui\s*质检|检查\s*ui|多屏质检|屏幕适配检查)", t, re.I):
            return ("gamecraft_voice_workspace", {"action": "qa_ui"})
        if re.search(r"(回档|恢复检查点|恢复存档|回到上一个检查点)", t):
            return ("gamecraft_voice_workspace", {"action": "restore_checkpoint"})
        if re.search(r"(保存检查点|创建检查点|打个存档|保存存档点)", t):
            return ("gamecraft_voice_workspace", {"action": "create_checkpoint"})
        if re.search(r"(查看检查点|检查点列表|有哪些存档)", t):
            return ("gamecraft_voice_workspace", {"action": "list_checkpoints"})
        m_proj = re.search(r"(?:切换|打开|换到)\s*项目(?:到|为)?\s*([^\s，。,.!?！？]{1,40})", t)
        if m_proj:
            return ("gamecraft_voice_workspace", {"action": "switch_project", "query": m_proj.group(1).strip()})
        if re.search(r"(项目列表|有哪些项目)", t):
            return ("gamecraft_voice_workspace", {"action": "list_projects"})
        if re.search(r"(新建会话|开个新对话|创建新会话)", t):
            return ("gamecraft_voice_workspace", {"action": "create_session"})
        m_sess = re.search(r"(?:切换|回到)\s*会话(?:到|为)?\s*([^\s，。,.!?！？]{1,40})", t)
        if m_sess:
            return ("gamecraft_voice_workspace", {"action": "switch_session", "query": m_sess.group(1).strip()})
        if re.search(r"(会话列表|有哪些会话)", t):
            return ("gamecraft_voice_workspace", {"action": "list_sessions"})
        if re.search(r"(取消全部|停止全部|清空).{0,4}(worker|后台任务)", t, re.I):
            return ("gamecraft_voice_workspace", {"action": "cancel_all_workers"})
        if re.search(r"(查看|列出|看看).{0,4}(worker|后台任务)", t, re.I):
            return ("gamecraft_voice_workspace", {"action": "list_workers"})
        if re.search(r"(规则列表|查看规则|有哪些规则)", t):
            return ("gamecraft_voice_workspace", {"action": "list_rules"})
        if re.search(r"(查看知识库|知识库状态)", t):
            return ("gamecraft_voice_workspace", {"action": "get_knowledge"})
        if re.search(r"(当前模型|什么模型|当前引擎)", t):
            return ("gamecraft_voice_system", {"action": "model_status"})
        if re.search(r"(开启|打开|启动).{0,4}(mcp|外网)?隧道", t, re.I):
            return ("gamecraft_voice_system", {"action": "mcp_start_tunnel"})
        if re.search(r"(关闭|停止).{0,4}(mcp|外网)?隧道", t, re.I):
            return ("gamecraft_voice_system", {"action": "mcp_stop_tunnel"})
        if re.search(r"(mcp状态|隧道状态)", t, re.I):
            return ("gamecraft_voice_system", {"action": "mcp_status"})
        return None

    def _parse_director_voice_command(self, text: str, *, strict: bool = False) -> dict[str, Any]:
        t_bm = (text or "").strip()
        if re.search(r"(保存|存下|记住).{0,12}机位", t_bm):
            ms = re.search(r"([1-6])\s*号", t_bm)
            ml = re.search(r"(?:叫|命名为|为)\s*([^\s，。,.!?！？]{1,20})", t_bm)
            return {"bookmark_action": "save", **({"bookmark_slot": int(ms.group(1))} if ms else {}), **({"bookmark_label": ml.group(1)} if ml else {})}
        if re.search(r"(切到|切换|回到|飞到|看).{0,6}机位", t_bm) or re.search(r"([1-6])\s*号机位", t_bm):
            ms = re.search(r"([1-6])\s*号", t_bm)
            ml = re.search(r"(?:切到|回到|飞到)\s*([^\s，。,.!?！？0-9]{1,20})机位", t_bm)
            return {"bookmark_action": "goto", **({"bookmark_slot": int(ms.group(1))} if ms else {}), **({"bookmark_label": ml.group(1)} if ml else {})}
        if re.search(r"(有哪些机位|机位列表|查看机位)", t_bm):
            return {"bookmark_action": "list"}
        """Parse director-grade camera, live-stream, zen-mode, map-locate & anatomical-region voice commands."""
        t = (text or "").strip()
        tl = t.lower()
        params: dict[str, Any] = {}

        if re.search(r"(打开|开启|切到|看).*(实时画面|实时流|实时实机|实机流)", t):
            params["live_stream"] = True
            params["pane"] = "spatial"
            return params
        if re.search(r"(关闭|关掉|退出).*(实时画面|实时流|实时实机)", t):
            params["live_stream"] = False
            return params
        if re.search(r"(进|开启|打开|切到)?(禅模式|纯画布|全屏看画面|全屏实机)", t):
            params["zen_mode"] = True
            params["live_stream"] = True
            params["pane"] = "spatial"
            return params
        if re.search(r"(退出|关闭|取消)(禅模式|全屏|纯画布)", t):
            params["zen_mode"] = False
            return params
        if re.search(r"(360|绕着看|转一圈|展台模式|环绕展示|慢慢转)", t):
            params["turntable"] = True
            return params
        if re.search(r"(停下旋转|别转了|停止环绕|定格机位)", t):
            params["turntable"] = False
            return params

        # Numbered disambiguation pick ("1号" / "2号" / "3号")
        m_cand = re.match(r"^(?:选|看|切到|飞到)?\s*([123])\s*号?$", t)
        if m_cand:
            params["candidate_index"] = int(m_cand.group(1))
            return params

        # Voice-driven fluorescent contour selection (0-token local MobileSAM!)
        if re.search(r"(清除选区|取消选区|去掉轮廓|取消高亮|清除轮廓)", t):
            params["segment_action"] = "clear"
            return params
        if re.search(r"(扩大选区|扩大一圈|选区大一点|选大一点|再扩一点)", t):
            params["segment_action"] = "expand"
            return params
        if re.search(r"(缩小选区|收紧一圈|选区小一点|收紧一点|选小一点)", t):
            params["segment_action"] = "shrink"
            return params
        m_merge = re.search(r"(?:把)?([123])\s*(?:号)?\s*(?:和|与|跟|\+)\s*([123])\s*(?:号)?\s*(?:合并|一起选|合起来)", t)
        if m_merge:
            params["segment_action"] = "merge"
            params["merge_indices"] = [int(m_merge.group(1)), int(m_merge.group(2))]
            return params
        if re.search(r"(合并选区|加上这个|一起选中)", t):
            params["segment_action"] = "merge"
            return params
        m_excl = re.search(r"(?:避开|去掉|排除|不要)\s*([123])\s*号", t)
        if m_excl:
            params["segment_action"] = "exclude"
            params["candidate_index"] = int(m_excl.group(1))
            return params
        if re.search(r"(避开旁边|剔除选区|排除这个)", t):
            params["segment_action"] = "exclude"
            return params
        m_seg_num = re.search(r"(?:把)?([123])\s*号?\s*(?:圈出来|轮廓选出来|高亮出来|锁定轮廓)", t)
        if m_seg_num:
            params["segment_action"] = "select"
            params["candidate_index"] = int(m_seg_num.group(1))
            return params
        m_seg_obj = re.search(r"(?:把|帮我)?(?:圈出|圈一下|轮廓选中|高亮轮廓|锁定轮廓)\s*(.*)", t)
        if m_seg_obj:
            params["segment_action"] = "select"
            q_seg = m_seg_obj.group(1).strip(" 。，！？,.!?")
            if q_seg and q_seg not in ("这个", "它", "这里", "当前", "当前物体"):
                params["locate_query"] = q_seg
            return params

        # Spatial coreference: "回到刚才那个 / 切回上一个"
        if re.search(r"(回到刚才|看刚才那个|切回上一个|上一个目标|刚才那个)", t) and len(t) <= 16:
            params["focus_previous"] = True
            return params

        # Orbit / Zoom / Presets
        if re.search(r"(往右转|向右转|镜头右转|右转一点)", t):
            params.update({"camera_action": "orbit", "yaw_deg": 32.0})
            return params
        if re.search(r"(往左转|向左转|镜头左转|左转一点)", t):
            params.update({"camera_action": "orbit", "yaw_deg": -32.0})
            return params
        if re.search(r"(拉近|凑近|放大看|近一点|推近)", t):
            params.update({"camera_action": "zoom", "delta": 10.0})
            return params
        if re.search(r"(拉远|退后|远一点|看全景)", t):
            params.update({"camera_action": "zoom", "delta": -14.0})
            return params
        if re.search(r"(俯视|顶视|从上看)", t):
            params["camera_preset"] = "top_down"
            return params
        if re.search(r"(看全图|整体氛围|鸟瞰|全局视角)", t):
            params["camera_preset"] = "overview_45"
            return params
        if re.search(r"(第一人称|玩家视角|走进去看)", t):
            params["camera_preset"] = "first_person"
            return params
        if re.search(r"(聚焦选中|居中看|对准选中)", t):
            params["camera_action"] = "focus_selected"
            return params

        # Large-map semantic fly-to ("帮我找到酒馆里的吧台" / "把镜头移到喷泉" / "飞到城堡")
        m_loc = re.search(r"(?:帮我)?(?:找到|找一下|定位到|把镜头移到|镜头移到|移到|飞到|看看那个|对准)\s*(.+)", t)
        if m_loc:
            q = m_loc.group(1).strip(" 。，！？,.!?")
            if q:
                params["locate_query"] = q
                return params

        # Anatomical / structural sub-region auto-focus ("开始制作腿部细节" / "看头部" / "切到背面")
        from .viewport_stream import detect_region_spec

        reg = detect_region_spec(t)
        if reg and re.search(r"(制作|精修|细节|看看|看下|看|切到|移到|转到|聚焦|调整|画|做)", t):
            params["focus_region"] = t
            return params

        if strict:
            return {}

        pane = "canvas" if "画布" in t or "canvas" in tl else ("spatial" if "实机" in t or "studio" in tl else "")
        cap = "current" if re.search(r"(抓拍|拍一张|截一张|capture)", t, re.IGNORECASE) else ""
        return {"pane": pane, "capture_preset": cap}

    def _is_instant_hot_command(self, text: str, verdict: dict[str, Any]) -> bool:
        """Ultra-short deterministic commands (<0.4s local execution, zero cloud Live round-trip!)."""
        route = str(verdict.get("route") or "")
        choice = str(verdict.get("choice") or "none")
        if route == "progress" or denser(text) or CONTENT_REQUEST.search(text):
            return True
        if route == "steer_or_stop" and (_STOP_RE.search(text) or _UNDO_RE.search(text) or _APPROVE_RE.search(text) or _REJECT_RE.search(text)):
            return True
        if self._parse_director_voice_command(text, strict=True):
            return True
        if route == "direct_view" and len(text) <= 22:
            return True
        if route == "refine_proposal" and choice != "none" and len(text) <= 18 and not _COMMIT_RE.search(text):
            return True
        if route in ("capability_qa", "ui_control", "hearing_check"):
            return True
        if route in ("refine_proposal", "explore_intent") and verdict.get("source") == "local_scene":
            return True
        if route == "accept_suggestion":
            return True
        return False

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
            "旁人闲聊时调用 voice_noop_ignore。画面里的树、树冠、当前模型、角色属性和特效都交给后台 Agent。"
            "不自行改动，不把建模预览当作地图，不擅自写回实机。打开地图或特效编辑器分别用 tab=map 或 vfx。"
            "进度查 gamecraft_voice_poll_status。只用一句简短中文反馈，任务已提交不代表完成。")
        return fn_decls, system_inst

    def _build_gemini_live_setup(
        self,
        settings: dict[str, Any],
        *,
        api_key: str | None = None,
        model_override: str | None = None,
    ) -> tuple[str, dict[str, Any], bool]:
        default_key, base = _get_gemini_key_and_base(self.config_store)
        key = api_key or default_key
        model = model_override or settings["liveModel"]
        ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
        live_url = f"{ws_base}/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key={key}"
        model_name = f"models/{model}"

        proxy_cfg = resolve_proxy_settings(self.config_store.load().get("network"))
        eff_proxy = proxy_cfg.get("effectiveProxy") or ""
        if eff_proxy:
            os.environ["HTTPS_PROXY"] = eff_proxy
            os.environ["HTTP_PROXY"] = eff_proxy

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
        return live_url, setup_msg, bool(eff_proxy)

    async def _connect_live_interactions_duplex(
        self,
        api_key: str,
        base: str,
        model: str,
        use_proxy: bool,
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
        ws_url = f"{ws_base}/v1beta/interactions/live?key={api_key}"
        ws_live = await websockets.connect(
            ws_url,
            proxy=use_proxy,
            open_timeout=6,
            max_size=8 * 1024 * 1024,
        )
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
        await ws_live.send(json.dumps(create_ev))
        raw_ack = await asyncio.wait_for(ws_live.recv(), timeout=6.0)
        ack_txt = raw_ack.decode("utf-8", errors="replace") if isinstance(raw_ack, (bytes, bytearray)) else str(raw_ack)
        ack = json.loads(ack_txt)
        if ack.get("event_type") == "error" or ack.get("error"):
            try:
                await ws_live.close()
            except Exception:
                pass
            raise RuntimeError(f"Live Interactions error: {json.dumps(ack, ensure_ascii=False)[:240]}")
        interaction_id = str(ack.get("interaction_id") or ack.get("id") or "")
        return ws_live, interaction_id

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

        proxy_cfg = resolve_proxy_settings(self.config_store.load().get("network"))
        eff_proxy = proxy_cfg.get("effectiveProxy") or ""
        if eff_proxy:
            os.environ["HTTPS_PROXY"] = eff_proxy
            os.environ["HTTP_PROXY"] = eff_proxy
        use_proxy = bool(eff_proxy)

        last_err = ""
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
                    ws_live, inter_id = await asyncio.wait_for(
                        self._connect_live_interactions_duplex(api_key, base, model, use_proxy), remaining
                    )
                    proto = "interactions"
                else:
                    live_url, setup_msg, _ = self._build_gemini_live_setup(
                        settings, api_key=api_key, model_override=model
                    )
                    ws_live = await websockets.connect(
                        live_url,
                        proxy=use_proxy,
                        open_timeout=min(4.0, remaining),
                        max_size=8 * 1024 * 1024,
                    )
                    await ws_live.send(json.dumps(setup_msg))
                    ack = json.loads(await asyncio.wait_for(ws_live.recv(), timeout=max(0.1, min(4.0, deadline - time.monotonic()))))
                    if not isinstance(ack, dict) or "error" in ack or not isinstance(ack.get("setupComplete"), dict):
                        code = (ack.get("error") or {}).get("code") if isinstance(ack, dict) and isinstance(ack.get("error"), dict) else ""
                        raise RuntimeError(f"Live setup failed {code}")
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
                last_err = str(exc)
                low_err = last_err.lower()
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
        try:
            if proto == "interactions":
                await asyncio.wait_for(ws_live.send(json.dumps({"event_type": "interaction.complete"})), timeout=0.4)
        except Exception:
            pass
        try:
            await asyncio.wait_for(ws_live.close(), timeout=0.6)
        except Exception:
            pass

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

    def _flush_live_user_buf(self, model: str = "") -> None:
        txt = "".join(self._live_user_turn_buf).strip()
        self._live_user_turn_buf.clear()
        if txt:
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
                    asyncio.create_task(self._emit_ui({"type": "voice_toast", "text": "⚠️ 语音助手只口头说已派发但未真正调工具，请说「立刻派发执行」或用手动指令框发送"}))
                except Exception:
                    pass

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
                    self._live_user_turn_buf.append(txt_delta)
                    await send_ws(
                        {"type": "transcript", "speaker": "owner", "text": txt_delta, "decision": "execute", "liveInput": True, "append": True}
                    )
                else:
                    self._flush_live_user_buf(active_model)
                    self._live_ai_turn_buf.append(txt_delta)
                    if refresh_hot:
                        self._hot_until = time.monotonic() + _hot_window_for_model(active_model)
                    await send_ws({"type": "ai_transcript", "text": txt_delta, "append": True, "model": active_model})
            return
        if ev_type == "output.transcript.end":
            tid = str(payload.get("transcript_id") or "")
            if self._live_transcript_sources.get(tid, "model") == "user":
                self._flush_live_user_buf(active_model)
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
                await send_ws(
                    {"type": "transcript", "speaker": "owner", "text": in_txt, "decision": "execute", "liveInput": True, "append": True}
                )
            return
        if ev_type == "output.interrupted":
            await send_ws({"type": "interrupted"})
            return
        if ev_type in ("turn.complete", "output.done", "output.audio.end"):
            self._flush_live_user_buf(active_model)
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
            self.voice_adapter.touch_client(client_name=client_name, transport="ws", client_id=client_id, builtin=True)
            res = await self.voice_adapter.call_tool(fc_name, fc_args, client_name=client_name, transport="ws", client_id=client_id)
            res.pop("_mcpImageBase64", None)
            res.pop("_mcpImageMime", None)
            self._flush_live_user_buf(active_model)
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
                self._live_user_turn_buf.append(str(in_tr["text"]))
                _accum_user = "".join(self._live_user_turn_buf).strip()
                _slp = match_sleep_word(_accum_user) or match_sleep_word(str(in_tr.get("text") or ""))
                if _slp:
                    self._flush_live_user_buf(active_model)
                    if await self._maybe_handle_stop_instead_of_sleep(_accum_user or str(in_tr.get("text") or ""), send_ws):
                        return
                    self._append_voice_log({"role": "system", "event": "sleep_triggered", "phrase": _slp, "model": active_model})
                    await send_ws({"type": "sleep_triggered", "reason": "voice_sleep_word", "phrase": _slp})
                    try:
                        await ws_live.close()
                    except Exception:
                        pass
                    return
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
                self._flush_live_user_buf(active_model)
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
                self._flush_live_user_buf(active_model)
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
                self.voice_adapter.touch_client(client_name=client_name, transport="ws", client_id=client_id, builtin=True)
                res = await self.voice_adapter.call_tool(fc_name, fc_args, client_name=client_name, transport="ws", client_id=client_id)
                res.pop("_mcpImageBase64", None)
                res.pop("_mcpImageMime", None)
                self._flush_live_user_buf(active_model)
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
            nonlocal gws, gws_reader_task, gws_proto
            t = gws_reader_task
            gws_reader_task = None
            if t and not t.done():
                t.cancel()
            ws_live = gws
            proto_closing = gws_proto
            gws = None
            hot_spk_buf.clear()
            if self._gate_state == "hot_duplex":
                await _set_gate("guarding", 0.0)
                await _send({"type": "hot_window_closed", "reason": reason})
            if ws_live is not None:
                asyncio.create_task(self._close_live_ws(ws_live, proto_closing), name="GAS-FusionLiveClose")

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
                try:
                    async for raw in ws_live:
                        txt = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                        try:
                            payload = json.loads(txt)
                        except ValueError:
                            continue
                        await self._handle_live_upstream_payload(
                            payload,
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
                    pass
                except Exception as exc:
                    if _is_rate_limit_error(exc):
                        self._mark_key_model_limited(kidx, active_model, f"Key #{kidx + 1} ({active_model}) 触发限流，已自动轮换")
                    await _close_hot_live("upstream_closed")

            gws_reader_task = asyncio.create_task(_read_gemini(), name="GAS-FusionLiveReader")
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
            elif (client_awake or self._gate_state == "hot_duplex") and settings.get("wakeWordEnabled", True):
                slp = match_sleep_word(clean)
                if slp:
                    if await self._maybe_handle_stop_instead_of_sleep(clean, _send):
                        return
                    await _send({"type": "sleep_triggered", "reason": "voice_sleep_word", "phrase": slp})
                    await _close_hot_live("voice_sleep_word")
                    return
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

                    if self._is_speech_chunk(raw_bytes, rms):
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
                    self._cancel_tts()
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
                            await _send({"type": "transcript", "speaker": "owner", "text": sim_text, "decision": "execute", "gateSource": "hot_text_sim"})
                            if gws_proto == "interactions":
                                verdict = await self.evaluate_ambient_gate(sim_text, force_addressed=True)
                                await self._send_local_spoken_reply(sim_text, verdict, settings, _send, fast_lane=True)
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
            if speaker == "owner" and settings.get("wakeWordEnabled", True) and match_sleep_word(text) and not _match_local_ui_control(text):
                if await self._maybe_handle_stop_instead_of_sleep(text, _send):
                    return
                await _send({"type": "sleep_triggered", "reason": "voice_sleep_word"})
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
                if self._is_speech_chunk(raw_bytes, rms):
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
                self._cancel_tts()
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
        self._gate_state = "hot_duplex"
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
            asyncio.create_task(self._maybe_push_live_viewport_frame(gws, proto, settings, force=True))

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
                            asyncio.create_task(self._maybe_push_live_viewport_frame(gws, proto, settings))
                        await self._send_live_audio_chunk(gws, proto, raw_bytes)
                    elif msg.get("text"):
                        try:
                            data = json.loads(msg["text"])
                        except ValueError:
                            continue
                        if data.get("type") in ("voice_awake", "text_sim") and data.get("text"):
                            if self.voice_adapter.external_voice_active():
                                continue
                            if (_match_local_ui_control(str(data["text"])) or _hearing_check(str(data["text"]))
                                    or wants_forest(str(data["text"])) or _PROGRESS_RE.fullmatch(str(data["text"]))):
                                await self.process_local_utterance(text=str(data["text"]), force_addressed=True, send_ws=_send)
                                continue
                            sim_text = str(data["text"])
                            await self._maybe_push_live_viewport_frame(gws, proto, settings, force=True)
                            await websocket.send_json(
                                {"type": "transcript", "speaker": "owner", "text": sim_text, "decision": "execute", "gateSource": "live_text_sim"}
                            )
                            if proto == "bidi":
                                await self._send_live_text_turn(gws, proto, sim_text)
                            else:
                                verdict = await self.evaluate_ambient_gate(sim_text, force_addressed=True)
                                await self._send_local_spoken_reply(sim_text, verdict, settings, websocket.send_json, fast_lane=True)
                        elif data.get("type") == "barge_in":
                            self._cancel_tts()
                        elif data.get("type") == "ping":
                            await websocket.send_json({"type": "pong"})

            async def _gemini_to_client() -> None:
                async for raw in gws:
                    txt = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                    try:
                        payload = json.loads(txt)
                    except ValueError:
                        continue
                    await self._handle_live_upstream_payload(
                        payload,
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

            t1 = asyncio.create_task(_client_to_gemini())
            t2 = asyncio.create_task(_gemini_to_client())
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for d in done:
                if d.cancelled():
                    continue
                exc = d.exception()
                if exc and not isinstance(exc, asyncio.CancelledError):
                    if _is_rate_limit_error(exc):
                        self._mark_key_model_limited(kidx, active_model, f"Key #{kidx + 1} ({active_model}) 限流，已自动切 Key")
                    raise exc
        finally:
            await self._close_live_ws(gws, proto)
