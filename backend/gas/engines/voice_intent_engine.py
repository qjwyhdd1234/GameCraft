"""Voice request classification and validation of backend Agent proposals."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from typing import Any, Awaitable, Callable
import uuid

from .forest import wants_forest
from ..agent.domain_workflows import build_model_decides_context
from ..config import SNAPSHOTS_DIR, ConfigStore
from .concept_art import (
    _call_gemini_native_image,
    _call_openai_native_image,
    _pick_image_gen_channel,
)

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
def classify_voice_intent(
    utterance: str,
    explicit_scope: str = "auto",
    *,
    legacy_keyword_routing: bool = False,
) -> dict[str, Any]:
    """Return a voice diagnostic without routing the live Agent by default.

    The lexical implementation remains available for old reports and migration
    fixtures only when ``legacy_keyword_routing=True``.  The production voice
    path forwards the original utterance to the backend model.
    """
    text = (utterance or "").strip()
    scope = (explicit_scope or "auto").strip().lower()
    if scope not in ("auto", "atmosphere", "gameplay", "visual_asset", "layout"):
        scope = "auto"

    if not legacy_keyword_routing:
        return {
            "scope": scope if scope != "auto" else "model_decides",
            "domainId": "model_decides",
            "domainLabel": "模型自主选择能力",
            "routingMode": "model_decides",
            "modelDecides": True,
            "keywordRouting": False,
            "hasAtmosphere": False,
            "hasGameplay": False,
            "hasAsset": False,
            "hasLayout": False,
            "ambiguousTarget": False,
        }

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

    return {
        "scope": scope,
        "domainId": "model_decides",
        "domainLabel": "模型自主选择能力",
        "routingMode": "model_decides",
        "modelDecides": True,
        "keywordRouting": False,
        "hasAtmosphere": has_atmo,
        "hasGameplay": has_gameplay,
        "hasAsset": has_asset,
        "hasLayout": has_layout,
        "ambiguousTarget": ambiguous_target,
    }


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
# Creative directions come from the configured editor Agent, including their palettes.
# Only fields understood by the corresponding execution path cross this boundary.
_LIGHT_RANGES = {
    "clockTime": (0, 24), "brightness": (0, 10), "exposure": (-3, 3),
    "atmoDensity": (0, 1), "atmoOffset": (0, 1), "atmoHaze": (0, 10), "atmoGlare": (0, 10),
    "bloomIntensity": (0, 4), "bloomThreshold": (0.1, 4),
    "ccSaturation": (-1, 1), "ccContrast": (-1, 1), "ccBrightness": (-1, 1),
}
_OBJECT_RANGES = {"lightBrightness": (0, 15), "lightRange": (0, 60)}
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def _check_light_patch(patch, *, local):
    ranges = _OBJECT_RANGES if local else _LIGHT_RANGES
    colors = ("lightColor",) if local else ("ambient", "outdoorAmbient", "atmoColor")
    if not isinstance(patch, dict) or not patch:
        raise ValueError("缺少光照参数。")
    for key, value in patch.items():
        if key in colors and isinstance(value, str) and _HEX.fullmatch(value):
            continue
        if key == ("lightEnabled" if local else "globalShadows") and type(value) is bool:
            continue
        if key in ranges and type(value) in (int, float) and math.isfinite(value):
            if ranges[key][0] <= value <= ranges[key][1]:
                continue
        raise ValueError("光照参数无效。")
    return patch


async def plan_options(planner, *, utterance, kind, context="", current=None, avoid_titles=None, infer_kind=True):
    from ..agent.editor_tasks import _response
    detail = ""
    if kind == "forest":
        detail = ("每项另含 treeCount（1 到 60 的整数）、spacing（3 到 24 的间距）、glowing（是否发光，布尔值）。"
                  "种植区域为中心 80×80 格，数量和间距应可实现。不要改变用户指定的树种或颜色。")
    elif kind == "object":
        detail = ("每项必须附 objectPatch，仅允许 lightColor（#RRGGBB）、lightEnabled（布尔值）及数值字段和范围"
                  + str(_OBJECT_RANGES))
    elif kind == "atmosphere":
        detail = ("每项附 lightingPatch，按需使用 ambient、outdoorAmbient、atmoColor（#RRGGBB）、"
                  "globalShadows（布尔值）及数值字段和范围" + str(_LIGHT_RANGES))
    prompt = ('请根据用户原话独立设计三个不同方案，严格输出 JSON {"options":[...]}，按 A、B、C 顺序。'
              '每项包括 title（不同的简短标题）、tagline（简短描述）、swatches（3 个 #RRGGBB 颜色）、'
              'specSummary（具体制作要求），可选 steps（只有你已经决定拆解时才提供，每项至少有 title）。禁止套用现成方案或包含代码。' + detail + '\n'
              + json.dumps({"task":"propose", "instruction":utterance, "kind":kind, "context":context,
                            "current":current, "avoidTitles":avoid_titles or []}, ensure_ascii=False, allow_nan=False))
    raw = _response(await planner(prompt)).get("options")
    if not isinstance(raw, list) or len(raw) != 3:
        raise ValueError("未生成三个可选方案。")
    # In the AI-native path the model chooses the proposal family through its
    # structured response.  The host only validates the returned shape.  This
    # is deliberately based on response fields, never on user-word matching.
    inferred_kind = kind if kind in ("forest", "object", "atmosphere") else "generic"
    raw_is_forest = all(
        isinstance(item, dict) and all(item.get(k) is not None for k in ("treeCount", "spacing", "glowing"))
        for item in raw
    )
    if raw_is_forest and (inferred_kind in ("atmosphere", "model_decides") or infer_kind):
        # Structured model output is stronger evidence than an automatic scope
        # hint.  The host still validates all bounds below.
        inferred_kind = "forest"
    elif infer_kind and inferred_kind == "generic":
        if all(isinstance(item, dict) and all(item.get(k) is not None for k in ("treeCount", "spacing", "glowing")) for item in raw):
            inferred_kind = "forest"
        elif all(isinstance(item, dict) and isinstance(item.get("lightingPatch"), dict) for item in raw):
            inferred_kind = "atmosphere"
        elif all(isinstance(item, dict) and isinstance(item.get("objectPatch"), dict) for item in raw):
            inferred_kind = "object"

    options = []
    titles = set()
    for key, item in zip("ABC", raw):
        if not isinstance(item, dict) or item.get("key", key) != key:
            raise ValueError("方案编号不匹配。")
        opt = {"key":key, "category":"layout" if inferred_kind == "forest" else inferred_kind, "canLivePreview":False}
        for field, limit in (("title", 40), ("tagline", 140), ("specSummary", 600)):
            value = item.get(field)
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
                raise ValueError("方案描述不完整。")
            opt[field] = value.strip()
        if opt["title"] in titles:
            raise ValueError("方案重复。")
        titles.add(opt["title"])
        swatches = item.get("swatches")
        if not isinstance(swatches, list) or len(swatches) != 3 or not all(
                isinstance(s, str) and _HEX.fullmatch(s) for s in swatches):
            raise ValueError("配色无效。")
        opt["swatches"] = swatches
        opt["highlights"] = [opt["tagline"]]
        raw_steps = item.get("steps")
        if raw_steps is not None:
            if not isinstance(raw_steps, list):
                raise ValueError("模型步骤格式无效。")
            model_steps: list[dict[str, Any]] = []
            for idx, step in enumerate(raw_steps[:12], start=1):
                if not isinstance(step, dict):
                    raise ValueError("模型步骤格式无效。")
                title = str(step.get("title") or "").strip()
                if not title:
                    raise ValueError("模型步骤缺少标题。")
                model_steps.append({
                    "id": str(step.get("id") or f"model-step-{idx}").strip()[:80],
                    "title": title[:120],
                    "status": str(step.get("status") or "pending").strip(),
                    **({"note": str(step["note"])[:400]} if step.get("note") else {}),
                    **({"verifyKind": str(step["verifyKind"])[:32]} if step.get("verifyKind") else {}),
                })
            opt["steps"] = model_steps
        if inferred_kind == "forest":
            n, spacing, glow = (item.get(k) for k in ("treeCount", "spacing", "glowing"))
            if (type(n) is not int or not 1 <= n <= 60 or type(spacing) not in (int, float)
                    or not 3 <= spacing <= 24 or type(glow) is not bool):
                raise ValueError("种植参数不完整。")
            opt.update(treeCount=n, spacing=spacing, glowing=glow,
                       deltas=[f"最多 {n} 棵", f"间距至少 {spacing} 格", "中心 80 × 80 格"])
        elif inferred_kind in ("object", "atmosphere"):
            field = "objectPatch" if inferred_kind == "object" else "lightingPatch"
            opt[field] = _check_light_patch(item.get(field), local=inferred_kind == "object")
            opt["canLivePreview"] = True
        options.append(opt)
    return options


async def build_voice_proposal(
    *, planner: Callable[[str], Awaitable[str]], utterance: str, scope: str = "auto",
    context_summary: str = "", current_lighting: dict[str, Any] | None = None,
    source_client: str = "voice", avoid_titles: list[str] | None = None,
) -> dict[str, Any]:
    # Do not call the legacy lexical diagnostic in the production proposal
    # path.  The planner receives the original utterance and decides the
    # proposal family from its own understanding.
    diag = {"domainLabel": "模型自主选择能力"}
    # An explicit scope is retained as a user hint.  Automatic scope selection
    # is intentionally neutral and never drives the proposal family.
    requested_scope = str(scope or "auto").strip().lower()
    eff_scope = requested_scope if requested_scope != "auto" else "model_decides"
    # The voice layer may present a proposal, but it must not turn a word match
    # into a creative mode.  The planner receives the original utterance and a
    # neutral capability context and decides whether the result is a forest,
    # asset, lighting, gameplay, or a composed request.
    model_ctx = build_model_decides_context(user_hint=scope if scope and scope != "auto" else "")
    brain_mode = "model_decides"
    # An explicit user scope remains a validation hint for the proposal card.
    # Automatic scope keeps the generic model-owned response path.
    planning_kind = requested_scope if requested_scope in ("forest", "object", "atmosphere") else "model_decides"
    infer_kind = requested_scope == "auto" or requested_scope in ("atmosphere", "forest", "object")
    options = await plan_options(planner, utterance=utterance, kind=planning_kind,
                                 context=json.dumps({"modelContext": model_ctx, "userContext": context_summary}, ensure_ascii=False),
                                 current=current_lighting,
                                 avoid_titles=avoid_titles,
                                 infer_kind=infer_kind)

    proposal_id = f"vp_{uuid.uuid4().hex[:8]}"
    now = int(time.time())

    # Concise spoken summary (<= 75 chars)
    labels_spoken = "、".join(f"{o['key']} {o['title']}" for o in options[:5])
    # ``brainMode`` is kept as a legacy presentation field.  The routing
    # contract is carried separately and remains model-owned.
    selected_kind = str((options[0] if options else {}).get("category") or "generic")
    if selected_kind == "layout":
        brain_mode = "forest"
    elif selected_kind in ("object", "atmosphere"):
        brain_mode = selected_kind
    spoken = sanitize_spoken_summary(
        f"模型根据你的原话整理了 {len(options)} 个可选方向：{labels_spoken}。你可以直接选字母，或者继续补充要求。"
    )

    return {
        "id": proposal_id,
        "utterance": utterance,
        "scope": eff_scope,
        "domainId": "model_decides",
        "domainLabel": diag["domainLabel"],
        "routingMode": "model_decides",
        "modelDecides": True,
        "keywordRouting": False,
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
    key_up = (choice_key or proposal.get("selectedKey") or proposal.get("previewingKey") or "").strip().upper()
    chosen = next((o for o in options if key_up and str(o.get("key") or "").upper() == key_up), None)
    if not chosen:
        raise ValueError("未选中有效方案。")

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
    instruction_lines.append("使用后台模型原创制作。仅在用户明确要求时写入实机或启动测试。")

    full_instruction = "\n".join(instruction_lines)
    # The proposal model owns decomposition. Preserve model-authored steps when
    # present and leave the list empty when it did not provide them. The host
    # must not infer a fixed map/model/gameplay pipeline from the wording.
    raw_steps = chosen.get("steps")
    steps = [dict(item) for item in raw_steps if isinstance(item, dict)] if isinstance(raw_steps, list) else []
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
        "planningMode": "model_decides",
        "spokenSummary": sanitize_spoken_summary(
            f"已拍板方案 {chosen.get('key', 'A')}「{chosen.get('title', '')}」，准备开始落地制作。"
        ),
    }
