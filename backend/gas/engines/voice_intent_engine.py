"""Fuzzy-Intent Co-Pilot & Tiered Divergence Engine for GameCraft Voice Control.

Turns vague spoken impressions ("不够梦幻", "东湾太冷清想加点好玩的互动", "把那座塔改顺眼点")
into concrete, visual, previewable, and committable game-development choices:
  1. Atmosphere / Lighting / Mood -> <100ms zero-quota live Roblox Studio preset synthesizer
     (3 distinct mood options with swatch palettes & exact Lighting/Atmosphere/Bloom/CC patches)
  2. Gameplay / Visual Asset / Layout -> hybrid fast-LLM + offline domain-aware template diverger
     (also accepts external `custom_options` passthrough from smart voice agents)
  3. On-demand concept art thumbnail generation (only when `want_images=True` or user clicks)
  4. Spoken tweak parser (natural relative deltas like "雾淡一半", "暖一点", "晚两小时")
  5. `CompiledGameSpec` compiler bridging selected option + tweaks into GameCraft's 8-domain workflow
"""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import re
import time
from typing import Any, Awaitable, Callable
import uuid

from .forest import options as forest_options, wants_forest
from ..agent.domain_workflows import DOMAIN_BY_ID, classify_workflow_domain
from ..agent.feature_builder import decompose_feature_steps
from ..config import SNAPSHOTS_DIR, ConfigStore
from .cc_switch import discover_cc_switch_providers
from .concept_art import (
    _call_gemini_native_image,
    _call_openai_native_image,
    _pick_image_gen_channel,
)
from .proxy import create_async_http_client

# ---------------------------------------------------------------------------
# Classification regexes
# ---------------------------------------------------------------------------
_ATMO_RE = re.compile(
    r"(光影|灯光|光照|光线|氛围|气氛|天空|天气|雾|起雾|朦胧|通透|色调|配色|滤镜|色温|亮度|太暗|太亮|太干|太闷|发灰|发白|梦幻|童话|宫崎骏|唯美|治愈|清新|温暖|暖一点|冷一点|黄昏|日落|日出|清晨|黎明|正午|夜晚|夜景|星空|月光|蓝调|赛博|霓虹|恐怖|阴森|史诗|戏剧|lighting|atmosphere|fog|mood|sky|sunset|dawn|night|dreamy|cozy|cyberpunk|bright|dark|warm|cool)",
    re.IGNORECASE,
)
_GAMEPLAY_RE = re.compile(
    r"(好玩|互动|玩法|机制|有趣|无聊|冷清|空荡|小游戏|彩蛋|探索|收集|机关|解谜|弹跳|跑酷|任务|奖励|商店|npc|对话|战斗|技能|掉落|交互|趣味|gameplay|mechanic|interactive|fun|quest|puzzle|minigame|npc|collect)",
    re.IGNORECASE,
)
_ASSET_RE = re.compile(
    r"(模型|建模|建筑|房子|风车|塔|桥|灯笼|树|植被|花|蘑菇|雕塑|道具|武器|角色|怪物|外观|造型|风格|细节|材质|贴图|model|building|windmill|tower|bridge|tree|prop|asset|character|creature|style)",
    re.IGNORECASE,
)
_LAYOUT_RE = re.compile(
    r"(布局|摆放|规划|地形|山坡|草地|池塘|河流|小溪|道路|花田|广场|村口|区域|分区|板块|空地|太挤|太空|layout|terrain|pond|path|zone|placement|meadow|garden)",
    re.IGNORECASE,
)
_TARGET_AMBIGUOUS_RE = re.compile(
    r"(那个|那座|那栋|那棵|这块|那片|左边|右边|前面|后面|中间|上面|下面|旁边的|that one|left one|right one|the tower|the house|the tree)",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Spoken summary cleaner (never read file paths, markdown, or JSON aloud)
# ---------------------------------------------------------------------------
_MD_FENCE_RE = re.compile(r"```[\s\S]*?```")
_MD_INLINE_RE = re.compile(r"`([^`]+)`")
_PATH_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s（(]))(?:[A-Za-z]:\\[^\s，。！？,）)]+|/(?:[A-Za-z0-9_.-]+/){2,}[A-Za-z0-9_.-]+)"
)
_MD_SYMBOLS_RE = re.compile(r"[*_#~>|]+")
_WS_RE = re.compile(r"\s+")


def sanitize_spoken_summary(text: str, max_chars: int = 86) -> str:
    """Force clean, natural spoken phrasing without markdown, paths, or code noise."""
    s = str(text or "").strip()
    if not s:
        return "已完成处理。"
    s = _MD_FENCE_RE.sub("", s)
    s = _MD_INLINE_RE.sub(r"\1", s)
    s = _PATH_RE.sub("对应文件", s)
    s = _MD_SYMBOLS_RE.sub("", s)
    s = _WS_RE.sub(" ", s).strip()
    if len(s) > max_chars:
        cut = s[:max_chars]
        for sep in ("。", "！", "？", "；", "，", ".", "!", "?"):
            idx = cut.rfind(sep)
            if idx >= max_chars // 2:
                return cut[: idx + 1]
        return cut.rstrip("，,、 ") + "。"
    return s


# ---------------------------------------------------------------------------
# Intent scope & mood diagnosis
# ---------------------------------------------------------------------------
def classify_voice_intent(utterance: str, explicit_scope: str = "auto") -> dict[str, Any]:
    text = (utterance or "").strip()
    scope = (explicit_scope or "auto").strip().lower()
    if scope not in ("auto", "atmosphere", "gameplay", "visual_asset", "layout"):
        scope = "auto"

    has_atmo = bool(_ATMO_RE.search(text))
    has_gameplay = bool(_GAMEPLAY_RE.search(text))
    has_asset = bool(_ASSET_RE.search(text))
    has_layout = bool(_LAYOUT_RE.search(text))
    ambiguous_target = bool(_TARGET_AMBIGUOUS_RE.search(text))

    # A model-supplied mood hint must not discard explicit construction.
    if wants_forest(text):
        scope, has_layout = "layout", True
    elif scope == "atmosphere" and (has_layout or has_asset) and re.search(r"生成|建造|搭建|摆放|布置|新建|种植|创建|放置", text):
        scope = "layout" if has_layout else "visual_asset"
    if scope == "auto":
        # Pure atmosphere/mood takes the <100ms live Studio preset fast-path
        if has_atmo and not (has_gameplay or has_asset or has_layout):
            scope = "atmosphere"
        elif has_gameplay:
            scope = "gameplay"
        elif has_asset:
            scope = "visual_asset"
        elif has_layout:
            scope = "layout"
        elif has_atmo:
            scope = "atmosphere"
        else:
            scope = "gameplay"

    domain_info = classify_workflow_domain(text)
    domain_id = str(domain_info.get("domainId") or "map_level")
    if scope == "atmosphere" or wants_forest(text):
        domain_id = "map_level"
    elif scope == "gameplay" and domain_id == "auto":
        domain_id = "gameplay_system"

    return {
        "scope": scope,
        "domainId": domain_id,
        "domainLabel": (DOMAIN_BY_ID.get(domain_id) or {}).get("label", "场景与玩法"),
        "hasAtmosphere": has_atmo,
        "hasGameplay": has_gameplay,
        "hasAsset": has_asset,
        "hasLayout": has_layout,
        "ambiguousTarget": ambiguous_target,
    }


# ---------------------------------------------------------------------------
# Zero-Latency Studio Atmosphere / Mood Preset Synthesizer (<100ms)
# ---------------------------------------------------------------------------
_MOOD_BANKS: dict[str, list[dict[str, Any]]] = {
    "dreamy": [
        {
            "key": "A",
            "title": "晨雾宫崎骏通透",
            "tagline": "柔和清透晨光 + 浅青薄雾 + 轻盈柔光，像动画电影开场",
            "swatches": ["#8fd3fe", "#d8f3dc", "#fff3b0"],
            "deltas": ["07:15 柔和晨光", "轻柔薄雾", "清爽饱和"],
            "lightingPatch": {
                "clockTime": 7.25,
                "brightness": 1.85,
                "exposure": 0.08,
                "ambient": "#7c94b0",
                "outdoorAmbient": "#9eb8cf",
                "atmoDensity": 0.30,
                "atmoOffset": 0.22,
                "atmoHaze": 1.9,
                "atmoGlare": 0.22,
                "atmoColor": "#c9e8ff",
                "bloomIntensity": 0.24,
                "bloomThreshold": 0.92,
                "ccSaturation": 0.14,
                "ccContrast": 0.04,
                "ccBrightness": 0.03,
            },
        },
        {
            "key": "B",
            "title": "暖金牧场黄昏",
            "tagline": "低角度蜂蜜夕阳 + 暖橘大气散射，层次与温馨感最强",
            "swatches": ["#ff9f68", "#ffd166", "#8d6a9f"],
            "deltas": ["17:20 黄金夕阳", "暖金空气感", "柔焦高光"],
            "lightingPatch": {
                "clockTime": 17.35,
                "brightness": 1.68,
                "exposure": 0.04,
                "ambient": "#8c727c",
                "outdoorAmbient": "#d8a480",
                "atmoDensity": 0.35,
                "atmoOffset": 0.18,
                "atmoHaze": 2.4,
                "atmoGlare": 0.34,
                "atmoColor": "#ffd2a6",
                "bloomIntensity": 0.28,
                "bloomThreshold": 0.88,
                "ccSaturation": 0.18,
                "ccContrast": 0.06,
                "ccBrightness": 0.02,
            },
        },
        {
            "key": "C",
            "title": "萤火梦境蓝调",
            "tagline": "暮色紫蓝天光 + 梦幻光晕，适合发光植物与童话夜游",
            "swatches": ["#3a506b", "#6fffe9", "#b892ff"],
            "deltas": ["19:35 魔幻蓝调", "梦幻泛光", "发光点缀感"],
            "lightingPatch": {
                "clockTime": 19.6,
                "brightness": 0.95,
                "exposure": 0.05,
                "ambient": "#4b5582",
                "outdoorAmbient": "#6372a6",
                "atmoDensity": 0.38,
                "atmoOffset": 0.15,
                "atmoHaze": 2.5,
                "atmoGlare": 0.12,
                "atmoColor": "#7f96d9",
                "bloomIntensity": 0.42,
                "bloomThreshold": 0.78,
                "ccSaturation": 0.16,
                "ccContrast": 0.08,
                "ccBrightness": 0.0,
            },
        },
    ],
    "cyber": [
        {
            "key": "A",
            "title": "霓虹雨夜青紫",
            "tagline": "高对比暗夜基底 + 青紫雾气 + 强烈辉光，赛博街区质感",
            "swatches": ["#12142b", "#00f5d4", "#ff2a85"],
            "deltas": ["22:15 深夜霓虹", "青紫雾效", "强辉光"],
            "lightingPatch": {
                "clockTime": 22.25,
                "brightness": 0.72,
                "exposure": 0.02,
                "ambient": "#2b2852",
                "outdoorAmbient": "#3d3f75",
                "atmoDensity": 0.44,
                "atmoHaze": 3.0,
                "atmoGlare": 0.08,
                "atmoColor": "#4558a8",
                "bloomIntensity": 0.62,
                "bloomThreshold": 0.72,
                "ccSaturation": 0.24,
                "ccContrast": 0.14,
                "ccBrightness": -0.02,
            },
        },
        {
            "key": "B",
            "title": "琥珀废土雾霾",
            "tagline": "银翼杀手式琥珀橙雾 + 沉稳阴影，电影压迫感拉满",
            "swatches": ["#3d2618", "#e07a32", "#f6bd60"],
            "deltas": ["17:50 琥珀浓雾", "低对比电影感", "厚重空气"],
            "lightingPatch": {
                "clockTime": 17.85,
                "brightness": 1.25,
                "exposure": -0.05,
                "ambient": "#5e4334",
                "outdoorAmbient": "#b5764a",
                "atmoDensity": 0.50,
                "atmoHaze": 3.4,
                "atmoGlare": 0.28,
                "atmoColor": "#d98b54",
                "bloomIntensity": 0.34,
                "bloomThreshold": 0.85,
                "ccSaturation": 0.10,
                "ccContrast": 0.12,
                "ccBrightness": -0.03,
            },
        },
        {
            "key": "C",
            "title": "冷冽极光科技蓝",
            "tagline": "干脆清冷蓝白环境光 + 锐利阴影，突出金属与几何线条",
            "swatches": ["#0f2537", "#38bdf8", "#e0f2fe"],
            "deltas": ["20:40 极光冷蓝", "清冽低雾", "金属锐利"],
            "lightingPatch": {
                "clockTime": 20.65,
                "brightness": 1.05,
                "exposure": 0.06,
                "ambient": "#35516b",
                "outdoorAmbient": "#5482a8",
                "atmoDensity": 0.32,
                "atmoHaze": 2.0,
                "atmoGlare": 0.10,
                "atmoColor": "#7bc7f7",
                "bloomIntensity": 0.40,
                "bloomThreshold": 0.82,
                "ccSaturation": 0.08,
                "ccContrast": 0.12,
                "ccBrightness": 0.02,
            },
        },
    ],
    "bright_fresh": [
        {
            "key": "A",
            "title": "晴空海岛通透",
            "tagline": "高可见度清澈蓝天 + 干脆明暗对比，色彩最干净讨喜",
            "swatches": ["#38bdf8", "#86efac", "#fef08a"],
            "deltas": ["10:30 清爽上午", "低雾高通透", "明快色彩"],
            "lightingPatch": {
                "clockTime": 10.5,
                "brightness": 2.15,
                "exposure": 0.02,
                "ambient": "#7289a6",
                "outdoorAmbient": "#95b2cf",
                "atmoDensity": 0.22,
                "atmoHaze": 1.1,
                "atmoGlare": 0.12,
                "atmoColor": "#b8e4ff",
                "bloomIntensity": 0.14,
                "bloomThreshold": 0.96,
                "ccSaturation": 0.12,
                "ccContrast": 0.05,
                "ccBrightness": 0.02,
            },
        },
        {
            "key": "B",
            "title": "午后森林微风",
            "tagline": "微暖下午三点斜射光 + 柔和阴影，树影与层次最舒服",
            "swatches": ["#74c69d", "#b7e4c7", "#ffe599"],
            "deltas": ["15:15 暖意午后", "温柔树影", "自然护眼"],
            "lightingPatch": {
                "clockTime": 15.25,
                "brightness": 1.92,
                "exposure": 0.0,
                "ambient": "#74847a",
                "outdoorAmbient": "#a9bfa8",
                "atmoDensity": 0.27,
                "atmoHaze": 1.6,
                "atmoGlare": 0.18,
                "atmoColor": "#d8f0dc",
                "bloomIntensity": 0.18,
                "bloomThreshold": 0.94,
                "ccSaturation": 0.10,
                "ccContrast": 0.03,
                "ccBrightness": 0.01,
            },
        },
        {
            "key": "C",
            "title": "落日海风暖调",
            "tagline": "清透不发闷的傍晚霞光，画面更有记忆点与情绪张力",
            "swatches": ["#fb7185", "#fdba74", "#93c5fd"],
            "deltas": ["17:40 清透晚霞", "层次拉满", "情绪温暖"],
            "lightingPatch": {
                "clockTime": 17.65,
                "brightness": 1.55,
                "exposure": 0.05,
                "ambient": "#856c80",
                "outdoorAmbient": "#cf9888",
                "atmoDensity": 0.31,
                "atmoHaze": 2.0,
                "atmoGlare": 0.26,
                "atmoColor": "#ffc8b8",
                "bloomIntensity": 0.24,
                "bloomThreshold": 0.90,
                "ccSaturation": 0.16,
                "ccContrast": 0.06,
                "ccBrightness": 0.02,
            },
        },
    ],
    "mystery_night": [
        {
            "key": "A",
            "title": "月光幽谷微雾",
            "tagline": "银蓝月色 + 低空轻雾，看得清轮廓又自带神秘氛围",
            "swatches": ["#1e293b", "#64748b", "#bae6fd"],
            "deltas": ["21:45 银蓝月色", "可见轮廓", "轻盈冷雾"],
            "lightingPatch": {
                "clockTime": 21.75,
                "brightness": 0.85,
                "exposure": 0.08,
                "ambient": "#3b4a69",
                "outdoorAmbient": "#546b91",
                "atmoDensity": 0.40,
                "atmoHaze": 2.4,
                "atmoGlare": 0.05,
                "atmoColor": "#6e8bb8",
                "bloomIntensity": 0.26,
                "bloomThreshold": 0.86,
                "ccSaturation": -0.05,
                "ccContrast": 0.10,
                "ccBrightness": 0.0,
            },
        },
        {
            "key": "B",
            "title": "星夜篝火暖夜",
            "tagline": "深蓝天穹 + 温和阴影不死黑，灯笼和火光格外亮眼",
            "swatches": ["#1d2d50", "#4b6584", "#f6c270"],
            "deltas": ["22:30 星夜底色", "保留暗部细节", "衬托暖光"],
            "lightingPatch": {
                "clockTime": 22.5,
                "brightness": 0.72,
                "exposure": 0.12,
                "ambient": "#424666",
                "outdoorAmbient": "#575c82",
                "atmoDensity": 0.36,
                "atmoHaze": 2.0,
                "atmoGlare": 0.04,
                "atmoColor": "#53608c",
                "bloomIntensity": 0.35,
                "bloomThreshold": 0.80,
                "ccSaturation": 0.08,
                "ccContrast": 0.08,
                "ccBrightness": 0.01,
            },
        },
        {
            "key": "C",
            "title": "深林秘境迷雾",
            "tagline": "厚重冷绿晨暮迷雾 + 戏剧对比，适合探险与悬疑关卡",
            "swatches": ["#14282b", "#2d6a6a", "#a3d9c9"],
            "deltas": ["05:35 秘境浓雾", "冷绿神秘", "高层次感"],
            "lightingPatch": {
                "clockTime": 5.6,
                "brightness": 0.92,
                "exposure": -0.02,
                "ambient": "#344f52",
                "outdoorAmbient": "#4d7375",
                "atmoDensity": 0.48,
                "atmoHaze": 3.2,
                "atmoGlare": 0.10,
                "atmoColor": "#6da39f",
                "bloomIntensity": 0.22,
                "bloomThreshold": 0.88,
                "ccSaturation": -0.10,
                "ccContrast": 0.14,
                "ccBrightness": -0.02,
            },
        },
    ],
}


def _select_mood_bank(utterance: str) -> str:
    low = (utterance or "").lower()
    if any(w in low for w in ("赛博", "霓虹", "科幻", "cyber", "neon", "futur")):
        return "cyber"
    if any(w in low for w in ("夜", "晚", "星", "月", "恐怖", "悬疑", "阴森", "神秘", "暗", "night", "dark", "horror", "mystery")):
        return "mystery_night"
    if any(w in low for w in ("通透", "亮", "晴", "清新", "海岛", "夏日", "明快", "太暗", "太闷", "bright", "sunny", "fresh", "clear")):
        if any(w in low for w in ("梦幻", "童话", "宫崎骏", "唯美", "dreamy", "ghibli", "fairy")):
            return "dreamy"
        return "bright_fresh"
    return "dreamy"


def synthesize_atmosphere_options(
    utterance: str,
    current_lighting: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """<100ms zero-quota generator for 3 tailored live-previewable Roblox Studio mood presets."""
    bank_key = _select_mood_bank(utterance)
    raw_opts = _MOOD_BANKS[bank_key]
    out: list[dict[str, Any]] = []
    for item in raw_opts:
        patch = dict(item["lightingPatch"])
        # If user explicitly asked for lighter fog / warmer / brighter in the same breath, pre-apply subtly
        patch = apply_spoken_lighting_tweaks(patch, utterance, subtle=True)
        out.append(
            {
                "key": item["key"],
                "title": item["title"],
                "tagline": item["tagline"],
                "category": "atmosphere",
                "swatches": list(item["swatches"]),
                "deltas": list(item["deltas"]),
                "canLivePreview": True,
                "lightingPatch": patch,
                "highlights": list(item["deltas"]),
                "specSummary": f"采用「{item['title']}」实机光影氛围方案（{item['tagline']}）",
                "imageUrl": "",
                "estimatedSec": 1,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Natural Spoken Lighting & Tuning Tweaks Parser
# ---------------------------------------------------------------------------
def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def _shift_hex_warmth(hex_color: str, delta: float) -> str:
    """Shift hex color warmer (+delta) or cooler (-delta) in RGB space."""
    s = str(hex_color or "#8899aa").strip().lstrip("#")
    if len(s) != 6:
        return "#8899aa"
    try:
        r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    except ValueError:
        return "#8899aa"
    step = int(round(delta * 22))
    r = max(0, min(255, r + step))
    g = max(0, min(255, g + int(step * 0.25)))
    b = max(0, min(255, b - step))
    return f"#{r:02x}{g:02x}{b:02x}"


def apply_spoken_lighting_tweaks(
    base_patch: dict[str, Any],
    tweaks: str,
    *,
    subtle: bool = False,
) -> dict[str, Any]:
    """Apply natural Chinese/English spoken adjustments onto a lighting dict."""
    t = (tweaks or "").strip()
    if not t:
        return dict(base_patch)
    out = dict(base_patch)
    scale = 0.6 if subtle else 1.0

    # Fog / haze density
    if re.search(r"(雾淡一半|雾减半|少一半雾|half fog)", t, re.IGNORECASE):
        out["atmoDensity"] = round(_clamp(float(out.get("atmoDensity", 0.32)) * 0.5, 0.05, 0.9), 3)
        out["atmoHaze"] = round(_clamp(float(out.get("atmoHaze", 2.0)) * 0.55, 0.2, 8.0), 2)
    elif re.search(r"(雾淡|少点雾|去雾|清透|清晰|不要雾|less fog|clearer)", t, re.IGNORECASE):
        out["atmoDensity"] = round(_clamp(float(out.get("atmoDensity", 0.32)) * (1.0 - 0.32 * scale), 0.05, 0.9), 3)
        out["atmoHaze"] = round(_clamp(float(out.get("atmoHaze", 2.0)) * (1.0 - 0.30 * scale), 0.2, 8.0), 2)
    elif re.search(r"(雾浓|多点雾|朦胧|重雾|more fog|mistier)", t, re.IGNORECASE):
        out["atmoDensity"] = round(_clamp(float(out.get("atmoDensity", 0.32)) + 0.12 * scale, 0.05, 0.85), 3)
        out["atmoHaze"] = round(_clamp(float(out.get("atmoHaze", 2.0)) + 0.8 * scale, 0.2, 8.0), 2)

    # Brightness / exposure
    if re.search(r"(亮一点|更亮|提亮|太暗|brighter|lighter)", t, re.IGNORECASE):
        out["brightness"] = round(_clamp(float(out.get("brightness", 1.6)) + 0.35 * scale, 0.2, 5.0), 2)
        out["exposure"] = round(_clamp(float(out.get("exposure", 0.0)) + 0.14 * scale, -2.0, 2.0), 2)
    elif re.search(r"(暗一点|更暗|压暗|太亮|刺眼|darker|dimmer)", t, re.IGNORECASE):
        out["brightness"] = round(_clamp(float(out.get("brightness", 1.6)) - 0.35 * scale, 0.2, 5.0), 2)
        out["exposure"] = round(_clamp(float(out.get("exposure", 0.0)) - 0.14 * scale, -2.0, 2.0), 2)

    # Warmth / coolness
    if re.search(r"(暖一点|更暖|偏暖|金一点|黄一点|warmer|golden)", t, re.IGNORECASE):
        out["outdoorAmbient"] = _shift_hex_warmth(str(out.get("outdoorAmbient", "#9eb8cf")), 1.0 * scale)
        out["atmoColor"] = _shift_hex_warmth(str(out.get("atmoColor", "#c9e8ff")), 1.2 * scale)
    elif re.search(r"(冷一点|更冷|偏冷|蓝一点|清冷|cooler|bluer)", t, re.IGNORECASE):
        out["outdoorAmbient"] = _shift_hex_warmth(str(out.get("outdoorAmbient", "#9eb8cf")), -1.0 * scale)
        out["atmoColor"] = _shift_hex_warmth(str(out.get("atmoColor", "#c9e8ff")), -1.2 * scale)

    # Saturation / vividness
    if re.search(r"(鲜艳|浓郁|饱和高|色彩重|more vivid|saturated)", t, re.IGNORECASE):
        out["ccSaturation"] = round(_clamp(float(out.get("ccSaturation", 0.1)) + 0.14 * scale, -0.8, 0.8), 2)
    elif re.search(r"(素雅|淡雅|饱和低|别太艳|desaturate|softer color)", t, re.IGNORECASE):
        out["ccSaturation"] = round(_clamp(float(out.get("ccSaturation", 0.1)) - 0.14 * scale, -0.8, 0.8), 2)

    # Bloom
    if re.search(r"(泛光少|别太发光|柔光淡|less bloom)", t, re.IGNORECASE):
        out["bloomIntensity"] = round(_clamp(float(out.get("bloomIntensity", 0.22)) * 0.55, 0.0, 2.0), 2)
    elif re.search(r"(泛光多|更梦幻发光|more bloom|glow)", t, re.IGNORECASE):
        out["bloomIntensity"] = round(_clamp(float(out.get("bloomIntensity", 0.22)) + 0.18 * scale, 0.0, 2.0), 2)

    # Relative time-of-day shifts: "晚两小时" / "早一小时" / "later"
    m_later = re.search(r"(?:晚|推后|往后)\s*(\d+(?:\.\d+)?|半|一|两|二|三)\s*(?:个)?小时", t)
    m_earlier = re.search(r"(?:早|提前|往前)\s*(\d+(?:\.\d+)?|半|一|两|二|三)\s*(?:个)?小时", t)
    cn_num = {"半": 0.5, "一": 1.0, "两": 2.0, "二": 2.0, "三": 3.0}
    if m_later:
        hrs = cn_num.get(m_later.group(1), float(m_later.group(1)))
        out["clockTime"] = round((float(out.get("clockTime", 14.0)) + hrs) % 24.0, 2)
    elif m_earlier:
        hrs = cn_num.get(m_earlier.group(1), float(m_earlier.group(1)))
        out["clockTime"] = round((float(out.get("clockTime", 14.0)) - hrs) % 24.0, 2)

    return out


# ---------------------------------------------------------------------------
# Hybrid Creative Option Generator (Gameplay / Visual Asset / Layout)
# ---------------------------------------------------------------------------
def _fallback_creative_options(
    utterance: str,
    scope: str,
    domain_id: str,
    context_hint: str = "",
) -> list[dict[str, Any]]:
    """Instant domain-aware 3-option fallback grounded in user's utterance."""
    short_goal = re.sub(r"^(帮我|给我|我想|感觉|觉得|想要|能不能|可以)", "", (utterance or "").strip())
    short_goal = short_goal[:24] or "当前区域优化"

    if scope == "gameplay":
        return [
            {
                "key": "A",
                "title": "轻快物理互动循环",
                "tagline": "踩踏/触碰即反馈的发光弹跳机关，进图 3 秒就能上手玩爽",
                "category": "gameplay",
                "swatches": ["#34d399", "#60a5fa", "#fef08a"],
                "highlights": ["即时弹跳+音效粒子", "热调弹性与冷却参数", "服务端权威防作弊"],
                "specSummary": f"围绕「{short_goal}」打造即时物理互动机关（触碰弹跳/连锁反馈+粒子音效+可热调 Config）",
                "canLivePreview": False,
                "imageUrl": "",
                "estimatedSec": 35,
            },
            {
                "key": "B",
                "title": "探索收集与场景变化",
                "tagline": "收集光点/萤火虫逐步点亮周边建筑与隐藏彩蛋，留存感强",
                "category": "gameplay",
                "swatches": ["#a78bfa", "#38bdf8", "#fde047"],
                "highlights": ["收集进度驱动环境变亮", "带引导微光与轻 HUD", "支持重复刷新挑战"],
                "specSummary": f"围绕「{short_goal}」打造区域探索收集玩法（收集光点点亮地标+微光引导+可热调刷新频率）",
                "canLivePreview": False,
                "imageUrl": "",
                "estimatedSec": 45,
            },
            {
                "key": "C",
                "title": "多人协作机关解锁",
                "tagline": "推风车/踩石板触发隐藏桥梁或宝箱，适合朋友一起互动",
                "category": "gameplay",
                "swatches": ["#fb923c", "#f472b6", "#facc15"],
                "highlights": ["单人可玩多人加速", "机关动画与镜头提示", "奖励掉落可热调"],
                "specSummary": f"围绕「{short_goal}」打造协作触发机关（转动/踩踏解锁隐藏通道与奖励+动画反馈）",
                "canLivePreview": False,
                "imageUrl": "",
                "estimatedSec": 55,
            },
        ]

    if scope == "visual_asset":
        return [
            {
                "key": "A",
                "title": "手绘童话剪影风",
                "tagline": "圆润倒角 + 柔和低饱和哑光 PBR，温暖耐看且不抢主视点",
                "category": "visual_asset",
                "swatches": ["#f59e0b", "#86efac", "#93c5fd"],
                "highlights": ["大块面清晰剪影", "哑光温暖材质对比", "四视图封闭网格"],
                "specSummary": f"按「手绘童话剪影风」制作/重塑「{short_goal}」（柔和倒角、哑光 PBR、严格贴地封闭体）",
                "canLivePreview": False,
                "imageUrl": "",
                "estimatedSec": 50,
            },
            {
                "key": "B",
                "title": "精致奇幻地标风",
                "tagline": "强化高低层次与发光细节（灯笼/晶体/风帆），一眼成视觉焦点",
                "category": "visual_asset",
                "swatches": ["#818cf8", "#34d399", "#fde68a"],
                "highlights": ["强烈主次轮廓", "昼夜自发光点缀", "细节结构层次丰富"],
                "specSummary": f"按「精致奇幻地标风」制作/强化「{short_goal}」（清晰高低结构+微光点缀+多视角对齐）",
                "canLivePreview": False,
                "imageUrl": "",
                "estimatedSec": 65,
            },
            {
                "key": "C",
                "title": "写实轻复古匠艺风",
                "tagline": "真实木石结构与轻微做旧质感，兼顾性能与大作高级感",
                "category": "visual_asset",
                "swatches": ["#92400e", "#94a3b8", "#d6d3d1"],
                "highlights": ["合理建筑受力结构", "木石金属分材质", "低面高质感"],
                "specSummary": f"按「写实轻复古匠艺风」制作/优化「{short_goal}」（真实木石结构+细微做旧 PBR）",
                "canLivePreview": False,
                "imageUrl": "",
                "estimatedSec": 60,
            },
        ]

    # Layout / scene composition fallback
    return [
        {
            "key": "A",
            "title": "视觉焦点 + 留白动线",
            "tagline": "放一座核心地标配石板主路，四周留呼吸草坪，画面最干净",
            "category": "layout",
            "swatches": ["#4ade80", "#fde047", "#38bdf8"],
            "highlights": ["清晰出生点首屏视廊", "5 点精准贴地", "主次分明不拥挤"],
            "specSummary": f"按「核心地标+开阔动线」重构「{short_goal}」区域布局（主视廊留白+贴地三级植被）",
            "canLivePreview": False,
            "imageUrl": "",
            "estimatedSec": 45,
        },
        {
            "key": "B",
            "title": "高低台地 + 水景层次",
            "tagline": "引入小溪/浅池与高低石阶，前后景纵深感瞬间拉开",
            "category": "layout",
            "swatches": ["#22d3ee", "#34d399", "#a8a29e"],
            "highlights": ["多层次地形起伏", "水岸与桥梁串联", "拍照视角极佳"],
            "specSummary": f"按「高低台地+浅溪水景」升级「{short_goal}」布局（强化起伏落差+水岸生态簇）",
            "canLivePreview": False,
            "imageUrl": "",
            "estimatedSec": 55,
        },
        {
            "key": "C",
            "title": "热闹市集生活感",
            "tagline": "沿路布置木摊、灯串、花丛与休憩长椅，立刻消除冷清感",
            "category": "layout",
            "swatches": ["#fb923c", "#facc15", "#f472b6"],
            "highlights": ["密集暖灯氛围", "可穿梭互动小景", "人情味拉满"],
            "specSummary": f"按「热闹生活小景」充实「{short_goal}」（沿路摊位/暖光灯串/花丛长椅全贴地摆放）",
            "canLivePreview": False,
            "imageUrl": "",
            "estimatedSec": 50,
        },
    ]


async def _try_fast_llm_options(
    cfg_store: ConfigStore,
    utterance: str,
    scope: str,
    domain_id: str,
    project_name: str,
    context_summary: str,
    avoid_titles: list[str] | None = None,
) -> list[dict[str, Any]] | None:
    """Best-effort <4s lightweight JSON call to the user's configured direct API provider."""
    cfg = cfg_store.load()
    providers = cfg.get("providers") or {}
    net_cfg = cfg.get("network") or {}

    # Pick first configured direct HTTP API provider (prefer Gemini Flash-Lite / Flash from engine.geminiApiKeys)
    eng = cfg.get("engine") or {}
    eng_gem_keys = [k.strip() for k in (eng.get("geminiApiKeys") or []) if isinstance(k, str) and k.strip()]
    gem = providers.get("gemini") or {}
    oai = providers.get("openai") or {}
    gem_key = eng_gem_keys[0] if eng_gem_keys else str(gem.get("apiKey") or "").strip()
    if eng_gem_keys and not gem.get("baseUrl"):
        gem = {**gem, "baseUrl": str(eng.get("geminiBaseUrl") or "https://generativelanguage.googleapis.com"), "fastModel": "gemini-3.5-flash-lite"}
    oai_key = str(eng.get("openaiApiKey") or oai.get("apiKey") or "").strip()

    if not gem_key and not oai_key:
        # Check cc_switch discovered channels
        for ch in discover_cc_switch_providers():
            if ch.get("apiKey") and ch.get("protocol") in ("gemini", "openai", "openai_compat"):
                if ch["protocol"] == "gemini":
                    gem_key = str(ch["apiKey"])
                    gem = {"baseUrl": ch.get("baseUrl") or "", "model": "gemini-2.5-flash"}
                    break
                else:
                    oai_key = str(ch["apiKey"])
                    oai = {"baseUrl": ch.get("baseUrl") or "", "model": ch.get("model") or "gpt-4o-mini"}
                    break

    if not gem_key and not oai_key:
        return None

    avoid_line = f"\n严禁重复或雷同以下旧方案：{'、'.join(avoid_titles[-12:])}。必须给全新维度！" if avoid_titles else ""
    sys_prompt = (
        "你是 GameCraft 高创意游戏美术与关卡策划总监。请把脑洞彻底打开，给出风格、造型、材质、氛围跨度极大且互不雷同的方案！"
        "严格输出 JSON（不要 markdown 代码块），包含键 options（长度 4 到 5，key 依次为 A、B、C、D、E）。"
        "每个 option 必须在视觉剪影、文化/时代灵感、材质质感或奇幻机制上彻底拉开差距，拒绝千篇一律的套话。"
        "每个 option 含：key, title(<=10字), tagline(<=28字自然口语), highlights(3个<=10字要点数组), "
        "swatches(3个#rrggbb色值), specSummary(<=90字可执行游戏开发规格), estimatedSec(15到90整数)。"
    )
    user_prompt = (
        f"项目：{project_name}\n意图类型：{scope}（工种：{domain_id}）\n"
        f"当前上下文：{context_summary[:420]}\n用户原话：{utterance[:260]}{avoid_line}"
    )

    try:
        async with create_async_http_client(network_cfg=net_cfg, timeout=12.0) as client:
            raw_text = ""
            if gem_key:
                base = str(gem.get("baseUrl") or "https://generativelanguage.googleapis.com").rstrip("/")
                pref = str(gem.get("fastModel") or "gemini-3.5-flash-lite").strip()
                cand_models = []
                for _m in (pref, "gemini-3.5-flash-lite", "gemini-3-flash-preview", "gemini-2.5-flash"):
                    if _m and _m not in cand_models:
                        cand_models.append(_m)
                for model in cand_models:
                    url = f"{base}/v1beta/models/{model}:generateContent"
                    resp = await client.post(
                        url,
                        params={"key": gem_key},
                        json={
                            "contents": [{"role": "user", "parts": [{"text": f"{sys_prompt}\n\n{user_prompt}"}]}],
                            "generationConfig": {"temperature": 0.95, "responseMimeType": "application/json"},
                        },
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        parts = (((data.get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
                        raw_text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and not p.get("thought"))
                        if raw_text:
                            break
            elif oai_key:
                base = str(oai.get("baseUrl") or "https://api.openai.com/v1").rstrip("/")
                if not base.endswith("/v1"):
                    base = f"{base}/v1"
                model = str(oai.get("fastModel") or oai.get("model") or "gpt-4o-mini")
                resp = await client.post(
                    f"{base}/chat/completions",
                    headers={"Authorization": f"Bearer {oai_key}"},
                    json={
                        "model": model,
                        "temperature": 0.95,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                    },
                )
                if resp.status_code == 200:
                    data = resp.json()
                    raw_text = str((((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or "")

            if not raw_text:
                return None
            clean = raw_text.strip()
            if clean.startswith("```"):
                clean = re.sub(r"^```[a-zA-Z]*\n?", "", clean)
                clean = re.sub(r"\n?```$", "", clean)
            parsed = json.loads(clean)
            opts_raw = parsed.get("options") if isinstance(parsed, dict) else None
            if not isinstance(opts_raw, list) or len(opts_raw) < 2:
                return None
            keys = ["A", "B", "C", "D", "E"]
            out: list[dict[str, Any]] = []
            for idx, item in enumerate(opts_raw[:5]):
                if not isinstance(item, dict) or not str(item.get("title") or "").strip():
                    continue
                swatches = [s for s in (item.get("swatches") or []) if isinstance(s, str) and s.startswith("#")][:3]
                if len(swatches) < 3:
                    swatches = ["#38bdf8", "#818cf8", "#34d399"]
                highlights = [str(h)[:16] for h in (item.get("highlights") or []) if str(h).strip()][:3]
                out.append(
                    {
                        "key": keys[idx],
                        "title": str(item["title"]).strip()[:18],
                        "tagline": str(item.get("tagline") or "").strip()[:48],
                        "category": scope,
                        "swatches": swatches,
                        "highlights": highlights or ["贴合当前场景", "可实时热调", "一键回滚保障"],
                        "specSummary": str(item.get("specSummary") or item.get("tagline") or item["title"]).strip()[:160],
                        "canLivePreview": False,
                        "imageUrl": "",
                        "estimatedSec": max(10, min(120, int(item.get("estimatedSec") or 40))),
                    }
                )
            return out if len(out) >= 2 else None
    except Exception:
        return None


def normalize_external_options(raw_options: list[Any], scope: str) -> list[dict[str, Any]]:
    """Normalize options supplied directly by a smart external voice agent (passthrough mode)."""
    keys = ["A", "B", "C", "D"]
    default_swatches = [
        ["#38bdf8", "#818cf8", "#34d399"],
        ["#fb923c", "#facc15", "#f472b6"],
        ["#a78bfa", "#22d3ee", "#fde047"],
        ["#4ade80", "#60a5fa", "#c084fc"],
    ]
    out: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_options[:4]):
        key = keys[idx]
        if isinstance(raw, str) and raw.strip():
            out.append(
                {
                    "key": key,
                    "title": raw.strip()[:20],
                    "tagline": raw.strip()[:56],
                    "category": scope,
                    "swatches": default_swatches[idx % len(default_swatches)],
                    "highlights": ["外部语音方案"],
                    "specSummary": raw.strip()[:180],
                    "canLivePreview": False,
                    "imageUrl": "",
                    "estimatedSec": 40,
                }
            )
            continue
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or raw.get("label") or f"方案 {key}").strip()[:22]
        tagline = str(raw.get("tagline") or raw.get("description") or title).strip()[:64]
        lpatch = raw.get("lightingPatch") if scope == "atmosphere" and isinstance(raw.get("lightingPatch"), dict) else None
        swatches = [s for s in (raw.get("swatches") or []) if isinstance(s, str) and s.startswith("#")][:3]
        if len(swatches) < 3:
            swatches = default_swatches[idx % len(default_swatches)]
        highlights = [str(h).strip()[:18] for h in (raw.get("highlights") or raw.get("deltas") or []) if str(h).strip()][:3]
        out.append(
            {
                "key": str(raw.get("key") or key).strip().upper()[:2] or key,
                "title": title,
                "tagline": tagline,
                "category": str(raw.get("category") or ("atmosphere" if lpatch else scope)),
                "swatches": swatches,
                "highlights": highlights or ([tagline[:16]] if tagline else []),
                "deltas": highlights,
                "canLivePreview": bool(lpatch),
                "lightingPatch": lpatch,
                "specSummary": str(raw.get("specSummary") or f"{title}：{tagline}").strip()[:200],
                "imageUrl": str(raw.get("imageUrl") or ""),
                "estimatedSec": max(1, min(120, int(raw.get("estimatedSec") or (1 if lpatch else 40)))),
            }
        )
    return out


async def build_voice_proposal(
    *,
    cfg_store: ConfigStore,
    utterance: str,
    scope: str = "auto",
    project_name: str = "Roblox 项目",
    context_summary: str = "",
    current_lighting: dict[str, Any] | None = None,
    custom_options: list[Any] | None = None,
    source_client: str = "voice",
    avoid_titles: list[str] | None = None,
    in_modeling_editor: bool = False,
) -> dict[str, Any]:
    """Create a complete VoiceProposal deck (supports both external passthrough and hybrid GameCraft brain)."""
    diag = classify_voice_intent(utterance, explicit_scope=scope)
    eff_scope = diag["scope"]
    brain_mode = "gamecraft_hybrid"

    if wants_forest(utterance) and not in_modeling_editor:
        options, brain_mode = forest_options(), "forest"
    elif custom_options and isinstance(custom_options, list):
        options = normalize_external_options(custom_options, eff_scope)
        brain_mode = "external_passthrough"
    elif eff_scope == "atmosphere":
        options = synthesize_atmosphere_options(utterance, current_lighting=current_lighting)
        brain_mode = "deterministic_lighting"
    else:
        llm_opts = await _try_fast_llm_options(
            cfg_store=cfg_store,
            utterance=utterance,
            scope=eff_scope,
            domain_id=diag["domainId"],
            project_name=project_name,
            context_summary=context_summary,
            avoid_titles=avoid_titles,
        )
        if llm_opts:
            options = llm_opts
            brain_mode = "fast_llm_grounded"
        else:
            options = _fallback_creative_options(utterance, eff_scope, diag["domainId"], context_summary)
            brain_mode = "domain_template"

    if not options:
        options = _fallback_creative_options(utterance, eff_scope, diag["domainId"], context_summary)

    proposal_id = f"vp_{uuid.uuid4().hex[:8]}"
    now = int(time.time())

    # Concise spoken summary (<= 75 chars)
    labels_spoken = "、".join(f"{o['key']} {o['title']}" for o in options[:5])
    if brain_mode == "forest":
        spoken = f"地图中心 80 × 80 格，{labels_spoken}。选择后会实际种树，可整批撤销。"
    elif eff_scope == "atmosphere":
        spoken = sanitize_spoken_summary(
            f"配了三套实机光影并铺在画布底部：{labels_spoken}。告诉我字母就能立刻切到实机试看。"
        )
    else:
        spoken = sanitize_spoken_summary(
            f"整理了 {len(options)} 个不同方向铺在画布底部：{labels_spoken}。你可以直接选字母，或者说换一批。"
        )

    return {
        "id": proposal_id,
        "utterance": utterance,
        "scope": eff_scope,
        "domainId": diag["domainId"],
        "domainLabel": diag["domainLabel"],
        "brainMode": brain_mode,
        "sourceClient": source_client,
        "status": "open",  # open | previewing | generating_images | committed | dismissed
        "selectedKey": "",
        "previewingKey": "",
        "tweaks": "",
        "imagesGenerating": False,
        "options": options,
        "baselineLighting": current_lighting if isinstance(current_lighting, dict) else None,
        "beforeFrameUrl": "",
        "afterFrameUrl": "",
        "spokenSummary": spoken,
        "createdAt": now,
        "updatedAt": now,
    }


# ---------------------------------------------------------------------------
# On-Demand Concept Thumbnail Generator (Quota-Safe, Opt-In Only)
# ---------------------------------------------------------------------------
async def generate_proposal_option_images(
    *,
    cfg_store: ConfigStore,
    proposal: dict[str, Any],
    on_update: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Generate 1 compact concept thumbnail per option only when explicitly requested."""
    cfg = cfg_store.load()
    net_cfg = cfg.get("network") or {}
    channel = _pick_image_gen_channel(cfg)
    if not channel:
        return {"ok": False, "error": "当前未配置支持生图的 Gemini/OpenAI 渠道，可直接依据方案卡文字拍板。"}

    proposal["imagesGenerating"] = True
    proposal["updatedAt"] = int(time.time())
    if on_update:
        await on_update(proposal)

    out_dir = SNAPSHOTS_DIR / "voice_proposals"
    out_dir.mkdir(parents=True, exist_ok=True)
    generated = 0

    async def _gen_one(opt: dict[str, Any]) -> None:
        nonlocal generated
        prompt = (
            f"Stylized 3D Roblox game environment / prop concept art thumbnail, clean readable silhouette, "
            f"vibrant coherent lighting, no text, no watermark. "
            f"Direction: {opt.get('title')} - {opt.get('tagline')}. Context: {proposal.get('utterance', '')[:120]}"
        )
        try:
            raw_bytes: bytes | None = None
            if channel.get("kind") == "gemini":
                res = await _call_gemini_native_image(
                    api_key=channel["apiKey"],
                    base_url=channel["baseUrl"],
                    model=channel["model"],
                    prompt=prompt,
                    ref_images=[],
                    net_cfg=net_cfg,
                )
                raw_bytes = res[0] if isinstance(res, tuple) else res
            elif channel.get("kind") == "openai":
                res = await _call_openai_native_image(
                    api_key=channel["apiKey"],
                    base_url=channel["baseUrl"],
                    model=channel["model"],
                    prompt=prompt,
                    net_cfg=net_cfg,
                )
                raw_bytes = res[0] if isinstance(res, tuple) else res
            if raw_bytes:
                fname = f"{proposal['id']}_{opt['key'].lower()}_{uuid.uuid4().hex[:5]}.png"
                fpath = out_dir / fname
                fpath.write_bytes(raw_bytes)
                opt["imageUrl"] = f"/api/voice-agent/media/{fname}"
                generated += 1
                proposal["updatedAt"] = int(time.time())
                if on_update:
                    await on_update(proposal)
        except Exception:
            pass

    try:
        await asyncio.gather(*[_gen_one(o) for o in (proposal.get("options") or [])[:3]])
    finally:
        proposal["imagesGenerating"] = False
        proposal["updatedAt"] = int(time.time())
        if on_update:
            await on_update(proposal)

    return {"ok": generated > 0, "generated": generated}


# ---------------------------------------------------------------------------
# CompiledGameSpec Builder (Option + Tweaks -> Executable Spec)
# ---------------------------------------------------------------------------
def compile_proposal_to_spec(
    proposal: dict[str, Any],
    choice_key: str,
    tweaks: str = "",
) -> dict[str, Any]:
    """Compile a confirmed proposal option + spoken tweaks into an actionable GameCraft spec."""
    options = proposal.get("options") or []
    key_up = (choice_key or proposal.get("selectedKey") or proposal.get("previewingKey") or "A").strip().upper()
    chosen = next((o for o in options if str(o.get("key") or "").upper() == key_up), options[0] if options else None)
    if not chosen:
        chosen = {"key": "A", "title": "默认方案", "specSummary": proposal.get("utterance") or "执行开发优化"}

    merged_tweaks = "；".join(p for p in [str(proposal.get("tweaks") or "").strip(), (tweaks or "").strip()] if p)
    base_spec = str(chosen.get("specSummary") or chosen.get("tagline") or chosen.get("title"))
    instruction_lines = [
        f"【语音共驾已拍板方案 {chosen.get('key', 'A')} · {chosen.get('title', '')}】",
        f"原始想法：{proposal.get('utterance', '')}",
        f"选定方向：{base_spec}",
    ]
    if merged_tweaks:
        instruction_lines.append(f"附加微调要求：{merged_tweaks}")
    if chosen.get("lightingPatch"):
        patched = apply_spoken_lighting_tweaks(dict(chosen["lightingPatch"]), merged_tweaks)
        instruction_lines.append(f"目标实机光影参数：{json.dumps(patched, ensure_ascii=False)}")
    instruction_lines.append("请严格按对应工种规范落地，保留可热调参数并完成实机验收。")

    full_instruction = "\n".join(instruction_lines)
    steps = decompose_feature_steps(f"{chosen.get('title', '')}：{base_spec}")
    return {
        "proposalId": proposal.get("id", ""),
        "choiceKey": chosen.get("key", "A"),
        "choiceTitle": chosen.get("title", ""),
        "domainId": proposal.get("domainId") or "auto",
        "instruction": full_instruction,
        "tweaks": merged_tweaks,
        "lightingPatch": apply_spoken_lighting_tweaks(dict(chosen["lightingPatch"]), merged_tweaks)
        if chosen.get("lightingPatch")
        else None,
        "steps": steps,
        "spokenSummary": sanitize_spoken_summary(
            f"已拍板方案 {chosen.get('key', 'A')}「{chosen.get('title', '')}」，准备开始落地制作。"
        ),
    }
