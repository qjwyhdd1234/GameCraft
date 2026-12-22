"""Deterministic Intent Resolution Engine (轻意图决策与低代价纠偏层).

Design principles:
- Allow creative uncertainty while keeping engineering execution deterministic.
- Never interrogate the user with a questionnaire for open-ended creative prompts:
  state a concise first-pass assumption, execute a reversible preview, and support
  one-click / natural-language undo and refinement.
- Strictly gate hard constraint conflicts (explicit "不要动X", M4 mustPreserve,
  locked objects), high-risk operations (Studio writeback, bulk clear/delete),
  and unresolved deictic target references ("把那边改宽" with no active selection).
- Zero extra LLM round-trips on the hot path.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Negative / preservation constraint extraction patterns
_FORBID_ZH_RE = re.compile(
    r"(?:不要|别|勿|请勿|切勿|不能|千万别|千万不要|禁止|严禁|不准|不允许)"
    r"(?:去)?(修改|删除|移除|破坏|替换|覆盖|影响|销毁|动|改|删|碰|变)"
    r"(?:到|掉|了)?\s*([^，。！？；,;!?\n]{1,24})"
)
_FORBID_BA_ZH_RE = re.compile(
    r"(?:不要|别|勿|请勿|切勿|不能|千万别|千万不要|禁止|严禁|不准|不允许)"
    r"(?:去)?(?:把|将)\s*([^，。！？；,;!?\n]{1,20}?)\s*"
    r"(修改|删除|移除|破坏|替换|覆盖|影响|销毁|改|动|删|碰|变)(?:了|掉|到)?(?=[，。！？；,;!?\n\s]|$)"
)
_LOCK_ZH_RE = re.compile(
    r"(?:锁定|锁住|锁死|固定住?)\s*([^，。！？；,;!?\n]{1,24})"
)
_FORBID_BLOCK_ZH_RE = re.compile(
    r"(?:(?:不要|别|勿|请勿|切勿|不能|千万别|千万不要|禁止|严禁|不准|不允许)(?:去)?(?:挡住|挡着|遮挡|遮住|堵住|占用|盖住|压住|侵入)|"
    r"(?:避开|绕开|让开))"
    r"\s*([^，。！？；,;!?\n]{1,24})"
)
_PRESERVE_ZH_RE = re.compile(
    r"(?:保留|保持|维持|不动)"
    r"(?:原有|原来|当前|现在|原本)?(?:的)?\s*([^，。！？；,;!?\n]{1,24})"
)
_UNCHANGED_ZH_RE = re.compile(
    r"(?:^|[，。！？；,;!?、\s])([^，。！？；,;!?、\s]{1,16}?)(?:保持不变|维持不变|保持原样|维持原样|不要变|别变|不变)(?=[，。！？；,;!?\n]|$)"
)
_ONLY_MODIFY_ZH_RE = re.compile(
    r"(?:只|仅|仅仅)(?:改|修改|调整|调|动|变动|更新|编辑)\s*([^，。！？；,;!?\n]{1,24})"
)
_FORBID_EN_RE = re.compile(
    r"\b(?:don't|do not|never)\s+(touch|change|modify|delete|remove|overwrite|alter|block|move)\s+"
    r"(?:(?:the|a|an)\s+)?([a-zA-Z0-9_\u4e00-\u9fff\- ]{1,28})",
    re.IGNORECASE,
)
_PRESERVE_EN_RE = re.compile(
    r"\b(?:keep|preserve|leave|lock)\s+"
    r"(?:(?:the|a|an)\s+)?([a-zA-Z0-9_\u4e00-\u9fff\- ]{1,28})",
    re.IGNORECASE,
)
_ONLY_MODIFY_EN_RE = re.compile(
    r"\bonly\s+(?:change|modify|edit|adjust|update|paint|recolor|scale|move)\s+"
    r"(?:(?:the|a|an)\s+)?([a-zA-Z0-9_\u4e00-\u9fff\- ]{1,28})",
    re.IGNORECASE,
)

# Trailing Chinese filler / clause boundary cleanup
_TRAILING_PARTICLES_RE = re.compile(
    r"(?:不变|原样|不要变|就行|即可|就好|吧|啊|呀|呢|啦|了|的|和|与|但是|但|不过|然后|并且|而且)+$"
)
_LEADING_PARTICLES_RE = re.compile(
    r"^(?:但是|但|不过|同时|并且|而且|而|把|将|这[个棵座间条辆只盏块栋]?|那[个棵座间条辆只盏块栋]?|原有|原来|当前|现在|的)+"
)
_LEADING_EN_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)
_TRAILING_EN_CLAUSE_RE = re.compile(r"\s+(?:and|but|then|or|only|unchanged|intact|as\s+is)\b.*$", re.IGNORECASE)
_ONLY_PROP_SUFFIX_RE = re.compile(
    r"(?:的)?(?:颜色|色彩|大小|尺寸|高度|宽度|长度|位置|角度|旋转|透明度|形状|材质|发射率|数值|值|属性|\s+(?:color|size|pos|position|rot|rotation|opacity|rate|scale))$",
    re.IGNORECASE,
)
_ONLY_VALUE_CLAUSE_RE = re.compile(r"(?:改成|改为|调成|调为|调到|变成|变为|设为|为|成|到|\s+(?:to|into|as)\b).*$", re.IGNORECASE)

# Negated high-risk clauses (e.g. "先不要写回实机，只看预览", "别清空场景，先给我看看")
_NEGATED_HIGH_RISK_RE = re.compile(
    r"(?:先不要|不要|别|暂不|先不|无需|不用|切勿|请勿)(?:去)?"
    r"(?:应用到实机|写回实机|替换回实机|确认应用|发布到实机|同步到实机|覆盖实机|"
    r"(?:应用到|写回|同步到|发布到|覆盖)\s*studio|"
    r"清空(?:整个)?(?:场景|地图|舞台|工作台|项目|工程|全部|所有)|"
    r"全部删除|删除所有|删掉所有|全部清空|清空全部|删除|删掉|"
    r"apply\s+to\s+studio|write\s*back\s+to\s+studio|clear\s+all|delete\s+all|wipe\s+scene)",
    re.IGNORECASE,
)
_PREVIEW_ONLY_RE = re.compile(
    r"(?:只看预览|仅看预览|先看预览|先预览|只做预览|先给我看看|先看看效果|先看看|preview\s+only)",
    re.IGNORECASE,
)

# High-risk engineering patterns
_STUDIO_WRITEBACK_RE = re.compile(
    r"(?:应用到实机|写回实机|替换回实机|确认应用|发布到实机|同步到实机|覆盖实机|"
    r"(?:应用到|写回|同步到|发布到|覆盖)\s*studio|"
    r"apply\s+to\s+studio|write\s*back\s+to\s+studio)",
    re.IGNORECASE,
)
_BULK_DESTRUCTIVE_RE = re.compile(
    r"(?:清空全部|全部删除|删除所有|删掉所有|全清空|全清掉|全删掉|全删了|全清了|"
    r"清空(?:一下|下)?(?:整个)?(?:场景|地图|舞台|工作台|项目|工程)|"
    r"(?:场景|地图|舞台|工作台|项目|工程)[^，。！？；,;!?\n]{0,8}(?:全清|全删|清空|清掉|删光|抹掉|推平|铲平|摧毁|重置)|"
    r"重置(?:一下|下)?整个(?:场景|地图|舞台|工作台|项目|工程)?|"
    r"(?:销毁|摧毁|抹掉|抹除|推平|铲平|清除|清掉|清空|删光|删掉|删除)(?:一下|下)?(?:整个|所有|全部)(?:场景|地图|舞台|工作台|项目|工程|建筑|东西|模型|物件|对象)?|"
    r"(?:删除|删掉|移除|销毁|摧毁|清除|清掉|抹掉|推平|铲平)[^，。！？；,;!?\n]{0,12}(?:所有|全部)|"
    r"(?:把|将)?[^，。！？；,;!?\n]{0,16}(?:全部|所有|统统|全都|全|都)(?:删掉|删除|清空|移除|清掉|清了|删了|删光|抹掉|换掉|替换|重建|推平|销毁|摧毁)|"
    r"(?:clear|delete|remove|wipe|reset|destroy|erase)\s+(?:all|everything|(?:the\s+)?(?:whole|entire)\s+(?:scene|map|stage|world|project|workspace))|"
    r"wipe\s+scene)",
    re.IGNORECASE,
)

# Mutating verbs for constraint-conflict checking
_MUTATE_VERB_RE = re.compile(
    r"(?:删|删除|删掉|移除|清空|拆|拆掉|拆了|改|修改|改成|替换|覆盖|重做|重生成|"
    r"移动|挪|挪走|换掉|去掉|抹掉|推平|铲平|调整|调大|调小|调高|调低|调亮|调暗|"
    r"放大|缩小|变大|变小|变高|变低|变亮|变暗|改大|改小|改高|改低|改亮|改暗|"
    r"旋转|拉高|拉宽|拉长|缩短|加宽|加高|改宽|改窄|改色|涂|"
    r"delete|remove|clear|replace|modify|change|move|destroy|overwrite|resize|scale|rotate|recolor|"
    r"mirror|duplicate|make|brighten|darken|widen|shorten|lengthen|enlarge|shrink|flip)",
    re.IGNORECASE,
)

# Deictic pronouns indicating an external target reference
_DEICTIC_RE = re.compile(
    r"(?:那边|那儿|那里|这边|这儿|这里|那个|这个|它们|它|这几个|那几个|"
    r"\bthat\s+one\b|\bthis\s+one\b|\bover\s+there\b|\bit\b|\bthis\b|\bthat\b|\bpart\b|\bselected\b|\bcurrent\b)",
    re.IGNORECASE,
)

# Concrete object/scene nouns that resolve a target even when a deictic word is present
_CONCRETE_TARGET_RE = re.compile(
    r"(?:树|红枫|橡树|松树|樱花|灯|路灯|灯罩|房子|屋|建筑|墙|门|窗|桥|路|小路|河|小溪|湖|"
    r"山|地形|草|花|蘑菇|石头|岩石|木箱|箱子|车|船|塔|城堡|森林|村庄|小镇|角色|怪物|人物|"
    r"特效|雾|光|月光|晨光|雨|火|粒子|天空|材质|模型|节点|树冠|树干|方块|木屋|"
    r"\btree\b|\bhouse\b|\blamp\b|\broad\b|\briver\b|\bbridge\b|\brock\b|\bwall\b|\bdoor\b|\bforest\b|\bvfx\b)",
    re.IGNORECASE,
)

# Open-ended creative generation / mood / aesthetic adjustment indicators
_CREATIVE_OPEN_RE = re.compile(
    r"(?:帮我做|做一个|建一个|生成一个|打造|营造|设计一个|想要|来个|弄个|"
    r"风格|氛围|感觉|意境|气质|色调|画风|魔法|童话|神秘|温暖|阴森|梦幻|赛博|古风|废土|写实|卡通|"
    r"森林|小镇|村庄|城堡|夜景|雨夜|晨光|月光|废墟|秘境|更温暖|更神秘|更有氛围|更梦幻|像童话|"
    r"make\s+a|create\s+a|build\s+a|magical|cozy|moody|fairy\s*tale|atmosphere|vibe)",
    re.IGNORECASE,
)


def _clean_target(raw: str, *, is_only_modify: bool = False) -> str:
    text = str(raw or "").strip()
    if is_only_modify:
        text = re.split(r"[，。！？；,;!?\n]|(?:但是|不过|然后|并且|而且)", text, maxsplit=1)[0]
        text = _ONLY_VALUE_CLAUSE_RE.sub("", text).strip()
        text = _ONLY_PROP_SUFFIX_RE.sub("", text).strip()
    else:
        text = re.split(r"[，。！？；,;!?\n]|(?:但是|不过|然后|并且|而且|只改|只调|只动|仅改|仅修改)", text, maxsplit=1)[0]
    text = _LEADING_EN_ARTICLE_RE.sub("", text).strip()
    text = _LEADING_PARTICLES_RE.sub("", text).strip()
    text = _TRAILING_EN_CLAUSE_RE.sub("", text).strip()
    if text not in {"别的", "其他的", "其它的"}:
        text = _TRAILING_PARTICLES_RE.sub("", text).strip()
    return text


def _is_delete_verb(verb: str) -> bool:
    v = (verb or "").lower()
    return v in {"删", "删除", "移除", "销毁", "delete", "remove"}


def extract_constraints(text: str) -> list[dict[str, str]]:
    """Extract explicit negative / preservation / only-modify constraints from an utterance."""
    raw = str(text or "").strip()
    if not raw:
        return []

    found: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(target_raw: str, kind: str, matched: str, *, is_only_modify: bool = False) -> None:
        cleaned = _clean_target(target_raw, is_only_modify=is_only_modify)
        if not cleaned or len(cleaned) < 1:
            return
        # Skip purely generic pronouns / articles
        if cleaned.lower() in {"它", "这个", "那个", "这边", "那边", "原样", "不变", "实机", "场景", "地图", "it", "this", "that", "the", "a", "an"}:
            return
        key = f"{kind}:{cleaned.lower()}"
        if key in seen:
            return
        seen.add(key)
        found.append({"target": cleaned, "kind": kind, "raw": matched.strip()})

    for m in _FORBID_ZH_RE.finditer(raw):
        kind = "forbid_delete" if _is_delete_verb(m.group(1)) else "forbid_modify"
        _add(m.group(2), kind, m.group(0))
    for m in _FORBID_BA_ZH_RE.finditer(raw):
        kind = "forbid_delete" if _is_delete_verb(m.group(2)) else "forbid_modify"
        _add(m.group(1), kind, m.group(0))
    for m in _LOCK_ZH_RE.finditer(raw):
        _add(m.group(1), "preserve", m.group(0))
    for m in _FORBID_BLOCK_ZH_RE.finditer(raw):
        _add(m.group(1), "forbid_block", m.group(0))
    for m in _PRESERVE_ZH_RE.finditer(raw):
        _add(m.group(1), "preserve", m.group(0))
    for m in _UNCHANGED_ZH_RE.finditer(raw):
        _add(m.group(1), "preserve", m.group(0))
    for m in _ONLY_MODIFY_ZH_RE.finditer(raw):
        _add(m.group(1), "only_modify", m.group(0), is_only_modify=True)
    for m in _FORBID_EN_RE.finditer(raw):
        kind = "forbid_delete" if _is_delete_verb(m.group(1)) else "forbid_modify"
        _add(m.group(2), kind, m.group(0))
    for m in _PRESERVE_EN_RE.finditer(raw):
        _add(m.group(1), "preserve", m.group(0))
    for m in _ONLY_MODIFY_EN_RE.finditer(raw):
        _add(m.group(1), "only_modify", m.group(0), is_only_modify=True)

    return found


def _strip_constraint_clauses(text: str) -> str:
    """Remove self-declared negative/preservation clauses so they do not self-conflict."""
    stripped = _FORBID_ZH_RE.sub(" ", text)
    stripped = _FORBID_BA_ZH_RE.sub(" ", stripped)
    stripped = _LOCK_ZH_RE.sub(" ", stripped)
    stripped = _FORBID_BLOCK_ZH_RE.sub(" ", stripped)
    # Strip the complete suffix form first so “树干保持不变” cannot leave a dangling “树干”.
    stripped = _UNCHANGED_ZH_RE.sub(" ", stripped)
    stripped = _PRESERVE_ZH_RE.sub(" ", stripped)
    stripped = _FORBID_EN_RE.sub(" ", stripped)
    stripped = _PRESERVE_EN_RE.sub(" ", stripped)
    return stripped


def check_constraint_conflicts(
    text: str,
    *,
    must_preserve: list[str] | None = None,
    locked_objects: list[str] | None = None,
    explicit_constraints: list[str] | None = None,
) -> list[dict[str, str]]:
    """Detect whether mutating verbs in `text` target any protected or locked item."""
    raw = str(text or "").strip()
    if not raw:
        return []

    action_text = _strip_constraint_clauses(raw)
    if not _MUTATE_VERB_RE.search(action_text):
        return []

    action_lower = action_text.lower()
    conflicts: list[dict[str, str]] = []
    seen: set[str] = set()

    def _scan(items: list[str] | None, source: str) -> None:
        if not items:
            return
        for item in items:
            name = str(item or "").strip()
            if not name:
                continue
            # Require at least 2 chars for ASCII words to avoid noisy single-letter hits
            if name.isascii() and len(name) < 2:
                continue
            key = name.lower()
            if key in seen:
                continue
            if key in action_lower:
                seen.add(key)
                conflicts.append(
                    {
                        "target": name,
                        "source": source,
                        "reason": f"操作涉及受保护对象「{name}」（来源：{source}）",
                    }
                )

    _scan(must_preserve, "mustPreserve")
    _scan(locked_objects, "lockedObject")
    _scan(explicit_constraints, "explicitConstraint")
    return conflicts


def _extract_selected_part_name(ctx: dict[str, Any]) -> str:
    if ctx.get("open") is False:
        return ""
    raw_sel = ctx.get("selectedPart")
    if raw_sel is None:
        raw_sel = ctx.get("selected_part")
    if isinstance(raw_sel, dict):
        return str(raw_sel.get("name") or raw_sel.get("partName") or raw_sel.get("id") or "").strip()
    return str(raw_sel or "").strip()


def resolve_intent(
    text: str,
    *,
    workbench_ctx: dict[str, Any] | None = None,
    has_pick: bool = False,
    focused_part_paths: list[str] | None = None,
    must_preserve: list[str] | None = None,
    locked_objects: list[str] | None = None,
    explicit_constraints: list[str] | None = None,
    is_local_ui_action: bool = False,
) -> dict[str, Any]:
    """Classify an utterance and choose an execution strategy with zero LLM calls."""
    raw = str(text or "").strip()
    ctx = workbench_ctx if isinstance(workbench_ctx, dict) else {}

    extracted = extract_constraints(raw)
    combined_explicit = list(explicit_constraints or [])
    for c in extracted:
        if c.get("kind") == "only_modify":
            continue
        t = c.get("target")
        if t and t not in {"别的", "其他", "其它", "其余"} and t not in combined_explicit:
            combined_explicit.append(t)

    conflicts = check_constraint_conflicts(
        raw,
        must_preserve=must_preserve,
        locked_objects=locked_objects,
        explicit_constraints=combined_explicit,
    )

    wb_open = ctx.get("open") is not False
    selected_part = _extract_selected_part_name(ctx)
    stage_parts = ctx.get("stageParts")
    if selected_part and isinstance(stage_parts, list) and len(stage_parts) > 0:
        stage_names = {
            str(p.get("name") or "").strip() if isinstance(p, dict) else str(p or "").strip()
            for p in stage_parts
        }
        if selected_part not in stage_names:
            selected_part = ""
    active_editor = str(ctx.get("activeEditor") or ctx.get("active_editor") or "").strip() if wb_open else ""
    has_target = bool(
        has_pick
        or (focused_part_paths and len(focused_part_paths) > 0)
        or selected_part
    )

    has_negated_high_risk = bool(_NEGATED_HIGH_RISK_RE.search(raw))
    effective_for_risk = _NEGATED_HIGH_RISK_RE.sub(" ", raw)
    is_studio_writeback = bool(_STUDIO_WRITEBACK_RE.search(effective_for_risk))
    is_bulk_destructive = bool(_BULK_DESTRUCTIVE_RE.search(effective_for_risk))
    is_preview_only = bool(_PREVIEW_ONLY_RE.search(raw))
    has_deictic = bool(_DEICTIC_RE.search(raw))
    has_concrete_noun = bool(_CONCRETE_TARGET_RE.search(raw))
    is_mutating = bool(_MUTATE_VERB_RE.search(_strip_constraint_clauses(effective_for_risk)))
    is_creative_open = bool(_CREATIVE_OPEN_RE.search(raw))

    preserve_names = [c["target"] for c in extracted]
    preserve_suffix = (
        f"同时严格保留「{'、'.join(preserve_names[:3])}」不动，"
        if preserve_names
        else ""
    )

    # 1. Hard constraint conflict — always gate
    if conflicts:
        conflict_names = "、".join(c["target"] for c in conflicts[:3])
        strategy = "confirm_constraint_conflict"
        risk_level = "high"
        uncertainty = "clear"
        error_class = "deterministic_engineering"
        reversible = True
        undo_mechanism = "snapshot_undo"
        spoken_plan = (
            f"这个操作会改动受保护的对象（{conflict_names}），按保护规则不会直接执行。"
            "请确认是否解除保护并继续，或者告诉我保留它只改其他部分。"
        )
    # 2. High-risk Studio writeback or bulk clear/delete — always gate
    elif is_studio_writeback or is_bulk_destructive:
        strategy = "confirm_high_risk"
        risk_level = "high"
        uncertainty = "clear"
        error_class = "deterministic_engineering"
        reversible = not is_studio_writeback
        undo_mechanism = "studio_checkpoint" if is_studio_writeback else "snapshot_undo"
        if is_studio_writeback:
            spoken_plan = "实机写回会直接更新 Roblox Studio 场景，请先确认预览效果后再执行写回。"
        else:
            spoken_plan = "这是大范围清空或删除操作，确认后我会先保存快照再执行，确保可以一键撤销。"
    # 3. Deterministic local UI / modeling preview action or explicit preview-only negation — execute directly
    elif is_local_ui_action or (has_negated_high_risk and is_preview_only):
        strategy = "execute_local_preview"
        risk_level = "low"
        uncertainty = "clear"
        error_class = "deterministic_engineering"
        reversible = True
        undo_mechanism = "editor_undo"
        spoken_plan = "已直接执行本地预览操作，随时可以撤销。"
    # 4. Unresolved deictic edit target ("把那边改宽一点" without selection/pick/noun)
    elif has_deictic and is_mutating and not has_target and not has_concrete_noun:
        strategy = "clarify_target"
        risk_level = "medium"
        uncertainty = "target_ambiguous"
        error_class = "deterministic_engineering"
        reversible = True
        undo_mechanism = "editor_undo"
        spoken_plan = "我还没看到你选中的具体对象，先点选目标或说出它的名字，我立刻帮你改。"
    # 5. Open-ended creative request — execute reversible first pass without interrogating
    elif is_creative_open:
        strategy = "execute_preview_with_assumption"
        risk_level = "low"
        uncertainty = "creative_open"
        error_class = "creative_preview"
        reversible = True
        undo_mechanism = "snapshot_undo"
        spoken_plan = (
            f"我先按一个清晰的首版方案直接生成可预览效果，{preserve_suffix}"
            "做完后不满意可以随时调整或一键撤销。"
        )
    # 6. Standard clear edit — execute with checkpoint
    else:
        strategy = "execute_with_checkpoint"
        risk_level = "low"
        uncertainty = "clear"
        error_class = "creative_preview"
        reversible = True
        undo_mechanism = "snapshot_undo"
        spoken_plan = (
            f"好的，我直接在预览工作台推进，{preserve_suffix}"
            "完成后请查看操作结果和可用的撤销方式。"
        )

    resolution: dict[str, Any] = {
        "ok": True,
        "strategy": strategy,
        "riskLevel": risk_level,
        "uncertainty": uncertainty,
        "errorClass": error_class,
        "reversible": reversible,
        "undoMechanism": undo_mechanism,
        "activeEditor": active_editor,
        "selectedPart": selected_part,
        "targetResolved": has_target or has_concrete_noun or not has_deictic,
        "extractedConstraints": extracted,
        "constraintConflicts": conflicts,
        "spokenPlan": spoken_plan,
        "systemHint": "",
    }
    resolution["systemHint"] = format_resolution_guidance(resolution)
    return resolution


def format_resolution_guidance(resolution: dict[str, Any]) -> str:
    """Produce a compact Chinese guidance note for prompt/agent injection."""
    if not isinstance(resolution, dict):
        return ""

    parts: list[str] = []
    strategy = str(resolution.get("strategy") or "")
    conflicts = resolution.get("constraintConflicts") or []
    extracted = resolution.get("extractedConstraints") or []

    if conflicts:
        targets = "、".join(str(c.get("target") or "") for c in conflicts if c.get("target"))
        parts.append(
            f"[硬约束冲突] 本次请求触及受保护对象（{targets}），未经用户明确确认不得修改这些对象。"
        )
    if extracted:
        targets = "、".join(str(c.get("target") or "") for c in extracted if c.get("target"))
        parts.append(f"[本轮保护约束] 严格保留以下对象/特征不动：{targets}。")
    if strategy == "execute_preview_with_assumption":
        parts.append(
            "[创意先做再调] 这是一个开放创意需求，不要反问一串参数确认；"
            "用1-2句说明首版假设后直接执行可撤销预览，让用户看实时画面再迭代。"
        )
    elif strategy == "clarify_target":
        parts.append(
            "[目标待确认] 用户使用了指代词但当前无选中对象，先简短确认目标对象再执行修改，避免改错对象。"
        )
    elif strategy == "confirm_high_risk":
        parts.append(
            "[高风险操作待确认] 本次请求涉及实机写回或大范围清空/删除，务必先向用户简短说明影响范围并确认后再执行，执行前先保存快照以便一键撤销。"
        )

    return " ".join(parts).strip()


def build_intent_turn_block(resolution: dict[str, Any] | None) -> str:
    """Format a compact per-turn prompt guidance block for orchestrator injection.

    Returns an empty string when no actionable hint is present so routine turns
    incur zero prompt overhead.
    """
    if not isinstance(resolution, dict):
        return ""
    hint = str(resolution.get("systemHint") or format_resolution_guidance(resolution) or "").strip()
    if not hint:
        return ""
    strategy = str(resolution.get("strategy") or "unknown")
    risk = str(resolution.get("riskLevel") or "low")
    reversible = "是" if resolution.get("reversible", True) else "否"
    lines = [
        "=== 本轮意图决策与交互策略 ===",
        f"- 决策策略: {strategy}（风险: {risk} / 可撤销: {reversible}）",
        f"- 执行要求: {hint}",
    ]
    spoken_plan = str(resolution.get("spokenPlan") or "").strip()
    if spoken_plan and strategy in (
        "execute_preview_with_assumption",
        "confirm_constraint_conflict",
        "confirm_high_risk",
        "clarify_target",
    ):
        lines.append(f"- 建议开场口径: {spoken_plan}")
    return "\n".join(lines)


# -----------------------------------------------------------------------------
# P0-01: Turn-scoped OperationReceipt Contract
# -----------------------------------------------------------------------------

_VALID_RECEIPT_STATUSES = frozenset(
    {
        "executing",
        "awaiting_confirmation",
        "needs_clarification",
        "committed",
        "cancelled",
        "failed",
        "no_op",
    }
)


def build_operation_receipt(
    *,
    project_id: str,
    session_id: str,
    status: str,
    mutated: bool = False,
    operation_id: str | None = None,
    turn_id: str | None = None,
    checkpoint_id: str | None = None,
    undo_token: str | None = None,
    undo_kind: str | None = None,
    pending_operation_id: str | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Construct a strict turn-scoped OperationReceipt.

    Invariants:
    - Undo handles (`checkpointId`, `undoToken`) are ONLY emitted when
      `status == "committed"` AND `mutated is True`.
    - Gated, clarified, cancelled, failed, executing, or non-mutating turns
      NEVER expose an undo handle even if an earlier turn had a checkpoint.
    """
    norm_status = str(status or "failed").strip().lower()
    if norm_status not in _VALID_RECEIPT_STATUSES:
        norm_status = "failed"
    op_id = str(operation_id or f"op_{uuid.uuid4().hex[:16]}").strip()
    t_id = str(turn_id or f"turn_{uuid.uuid4().hex[:12]}").strip()
    p_id = str(project_id or "").strip()
    s_id = str(session_id or "").strip()

    is_undoable = norm_status == "committed" and bool(mutated)
    eff_cp = str(checkpoint_id or "").strip() if is_undoable else ""
    eff_kind = str(undo_kind or "").strip() if is_undoable else "none"
    if is_undoable:
        if eff_cp and not eff_kind:
            eff_kind = "checkpoint"
        elif not eff_kind:
            eff_kind = "none"
        eff_token = str(undo_token or "").strip()
        if not eff_token and (eff_cp or eff_kind == "workbench_undo"):
            eff_token = f"undo:{op_id}:{t_id}:{eff_cp or 'wb'}"
        map_undo = eff_kind == "map_batch" and re.fullmatch(r"maptx_[0-9a-f]{10}", eff_token)
        if not eff_cp and eff_kind != "workbench_undo" and not map_undo:
            eff_token = ""
            eff_kind = "none"
    else:
        eff_cp = ""
        eff_token = ""
        eff_kind = "none"

    return {
        "operationId": op_id,
        "turnId": t_id,
        "projectId": p_id,
        "sessionId": s_id,
        "status": norm_status,
        "mutated": bool(mutated) if norm_status == "committed" else False,
        "checkpointId": eff_cp or None,
        "undoToken": eff_token or None,
        "undoKind": eff_kind,
        "pendingOperationId": str(pending_operation_id or "").strip() or None,
        "reason": str(reason or "").strip(),
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }


def can_undo_receipt(receipt: dict[str, Any] | None) -> bool:
    """Return True iff the receipt permits turn-level undo."""
    if not isinstance(receipt, dict):
        return False
    if receipt.get("status") != "committed" or receipt.get("mutated") is not True:
        return False
    cp = str(receipt.get("checkpointId") or "").strip()
    tok = str(receipt.get("undoToken") or "").strip()
    return bool(cp or tok)


# -----------------------------------------------------------------------------
# P1-04: Server-side Resumable Pending Confirmation Store
# -----------------------------------------------------------------------------


def compute_confirmation_fingerprint(
    *,
    project_id: str,
    session_id: str,
    strategy: str,
    original_message: str,
    pick_ids: list[str] | None = None,
    focused_part_paths: list[str] | None = None,
    mentioned_files: list[str] | None = None,
    conflict_targets: list[str] | None = None,
    must_preserve: list[str] | None = None,
    locked_objects: list[str] | None = None,
    target_version: str = "",
) -> str:
    """Compute a deterministic fingerprint binding a confirmation to its exact context."""
    payload = {
        "projectId": str(project_id or "").strip(),
        "sessionId": str(session_id or "").strip(),
        "strategy": str(strategy or "").strip(),
        "originalMessage": str(original_message or "").strip(),
        "pickIds": [str(x).strip() for x in (pick_ids or []) if str(x).strip()],
        "focusedPartPaths": [str(x).strip() for x in (focused_part_paths or []) if str(x).strip()],
        "mentionedFiles": [str(x).strip() for x in (mentioned_files or []) if str(x).strip()],
        "conflictTargets": sorted({str(x).strip().lower() for x in (conflict_targets or []) if str(x).strip()}),
        "mustPreserve": sorted({str(x).strip().lower() for x in (must_preserve or []) if str(x).strip()}),
        "lockedObjects": sorted({str(x).strip().lower() for x in (locked_objects or []) if str(x).strip()}),
        "targetVersion": str(target_version or "").strip(),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


_CONFIRM_ERROR_MESSAGES = {
    "pending_operation_not_found": "未找到对应的待确认计划，请重新发起请求。",
    "confirmation_already_used": "该确认已使用过，请勿重复提交。",
    "confirmation_already_cancelled": "该待确认操作已取消，请重新发起请求。",
    "confirmation_expired": "待确认操作已过期，请重新发起请求。",
    "confirmation_project_mismatch": "当前项目与待确认计划所属项目不一致，已拒绝执行。",
    "confirmation_session_mismatch": "当前会话与待确认计划所属会话不一致，已拒绝执行。",
    "confirmation_stale_target_changed": "目标对象、保护规则或场景版本已变化，旧确认已失效，请重新发起请求。",
    "invalid_confirmation_decision": "不支持的确认决策类型。",
}


class PendingOperationStore:
    """Thread-safe, TTL-enforced, single-use store for gated confirmation plans.

    Optionally persists plans atomically to a JSON file so confirmations remain
    inspectable across restarts while expired/consumed entries are pruned.
    """

    DEFAULT_TTL_SEC = 600.0
    MAX_RECORDS = 200

    def __init__(self, store_path: Path | str | None = None, *, ttl_sec: float = DEFAULT_TTL_SEC) -> None:
        self._path = Path(store_path) if store_path else None
        self._ttl_sec = max(1.0, float(ttl_sec))
        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self._path or not self._path.is_file():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("records"), dict):
                self._records = {
                    str(k): dict(v)
                    for k, v in data["records"].items()
                    if isinstance(v, dict)
                }
        except Exception:
            self._records = {}

    def _save(self) -> None:
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(self._path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
            payload = {"version": 1, "records": self._records}
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._path)
        except Exception:
            pass

    def _prune_locked(self, now: float) -> None:
        # Mark expired pending entries so replay/late confirm reports expiry clearly up to retention window
        drop_before = now - max(self._ttl_sec * 4.0, 3600.0)
        to_delete: list[str] = []
        for key, rec in self._records.items():
            if rec.get("status") == "pending" and float(rec.get("expiresAt") or 0.0) < now:
                rec["status"] = "expired"
                rec["resolvedAt"] = rec.get("resolvedAt") or now
            if rec.get("status") != "pending" and float(rec.get("resolvedAt") or rec.get("createdAt") or 0.0) < drop_before:
                to_delete.append(key)
        for key in to_delete:
            self._records.pop(key, None)
        if len(self._records) > self.MAX_RECORDS:
            ordered = sorted(
                self._records.items(),
                key=lambda kv: float(kv[1].get("createdAt") or 0.0),
            )
            for key, _ in ordered[: len(self._records) - self.MAX_RECORDS]:
                self._records.pop(key, None)

    def create(
        self,
        *,
        project_id: str,
        session_id: str,
        strategy: str,
        original_message: str,
        intent_resolution: dict[str, Any],
        operation_id: str | None = None,
        turn_id: str | None = None,
        pick_ids: list[str] | None = None,
        focused_part_paths: list[str] | None = None,
        mentioned_files: list[str] | None = None,
        mode: str = "agent",
        speed: str | None = None,
        workflow_domain: str | None = None,
        feature_build: dict[str, Any] | None = None,
        provider: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        must_preserve: list[str] | None = None,
        locked_objects: list[str] | None = None,
        target_version: str = "",
        ttl_sec: float | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        ttl = self._ttl_sec if ttl_sec is None else max(0.01, float(ttl_sec))
        pend_id = f"pend_{uuid.uuid4().hex[:16]}"
        op_id = str(operation_id or f"op_{uuid.uuid4().hex[:16]}").strip()
        t_id = str(turn_id or f"turn_{uuid.uuid4().hex[:12]}").strip()
        conflicts = intent_resolution.get("constraintConflicts") or []
        conflict_targets = [str(c.get("target") or "").strip() for c in conflicts if isinstance(c, dict) and str(c.get("target") or "").strip()]
        p_ids = [str(x).strip() for x in (pick_ids or []) if str(x).strip()]
        f_parts = [str(x).strip() for x in (focused_part_paths or []) if str(x).strip()]
        m_files = [str(x).strip() for x in (mentioned_files or []) if str(x).strip()]
        m_preserve = [str(x).strip() for x in (must_preserve or []) if str(x).strip()]
        l_objs = [str(x).strip() for x in (locked_objects or []) if str(x).strip()]
        fp = compute_confirmation_fingerprint(
            project_id=project_id,
            session_id=session_id,
            strategy=strategy,
            original_message=original_message,
            pick_ids=p_ids,
            focused_part_paths=f_parts,
            mentioned_files=m_files,
            conflict_targets=conflict_targets,
            must_preserve=m_preserve,
            locked_objects=l_objs,
            target_version=target_version,
        )
        record: dict[str, Any] = {
            "pendingOperationId": pend_id,
            "operationId": op_id,
            "turnId": t_id,
            "projectId": str(project_id or "").strip(),
            "sessionId": str(session_id or "").strip(),
            "strategy": str(strategy or "").strip(),
            "originalMessage": str(original_message or "").strip(),
            "pickIds": p_ids,
            "focusedPartPaths": f_parts,
            "mentionedFiles": m_files,
            "mode": str(mode or "agent"),
            "speed": speed,
            "workflowDomain": workflow_domain,
            "featureBuild": dict(feature_build) if isinstance(feature_build, dict) else None,
            "provider": provider,
            "model": model,
            "effort": effort,
            "conflictTargets": conflict_targets,
            "mustPreserve": m_preserve,
            "lockedObjects": l_objs,
            "extractedConstraints": list(intent_resolution.get("extractedConstraints") or []),
            "intentResolution": dict(intent_resolution),
            "targetVersion": str(target_version or "").strip(),
            "fingerprint": fp,
            "status": "pending",
            "decision": None,
            "createdAt": ts,
            "expiresAt": ts + ttl,
            "resolvedAt": None,
        }
        with self._lock:
            self._prune_locked(ts)
            self._records[pend_id] = record
            self._save()
        return dict(record)

    def get(self, pending_operation_id: str) -> dict[str, Any] | None:
        key = str(pending_operation_id or "").strip()
        if not key:
            return None
        with self._lock:
            rec = self._records.get(key)
            return dict(rec) if rec is not None else None

    def consume(
        self,
        pending_operation_id: str,
        *,
        decision: str,
        project_id: str | None = None,
        session_id: str | None = None,
        current_must_preserve: list[str] | None = None,
        current_locked_objects: list[str] | None = None,
        current_target_version: str | None = None,
        now: float | None = None,
    ) -> tuple[dict[str, Any] | None, str | None, str]:
        """Atomically validate and consume a pending confirmation plan (single-use).

        Returns `(plan_copy, error_code, human_message)`.
        """
        key = str(pending_operation_id or "").strip()
        norm_decision = str(decision or "").strip().lower()
        if norm_decision not in ("confirm", "preserve", "cancel"):
            return None, "invalid_confirmation_decision", _CONFIRM_ERROR_MESSAGES["invalid_confirmation_decision"]
        ts = time.time() if now is None else float(now)

        with self._lock:
            self._prune_locked(ts)
            rec = self._records.get(key)
            if rec is None:
                return None, "pending_operation_not_found", _CONFIRM_ERROR_MESSAGES["pending_operation_not_found"]

            # Enforce project & session ownership before state transitions
            req_pid = str(project_id or "").strip()
            if req_pid and rec.get("projectId") and req_pid != rec.get("projectId"):
                return None, "confirmation_project_mismatch", _CONFIRM_ERROR_MESSAGES["confirmation_project_mismatch"]
            req_sid = str(session_id or "").strip()
            if req_sid and rec.get("sessionId") and req_sid != rec.get("sessionId"):
                return None, "confirmation_session_mismatch", _CONFIRM_ERROR_MESSAGES["confirmation_session_mismatch"]

            status = str(rec.get("status") or "")
            if status == "consumed":
                return None, "confirmation_already_used", _CONFIRM_ERROR_MESSAGES["confirmation_already_used"]
            if status == "cancelled":
                return None, "confirmation_already_cancelled", _CONFIRM_ERROR_MESSAGES["confirmation_already_cancelled"]
            if status == "expired" or float(rec.get("expiresAt") or 0.0) < ts:
                rec["status"] = "expired"
                rec["resolvedAt"] = rec.get("resolvedAt") or ts
                self._save()
                return None, "confirmation_expired", _CONFIRM_ERROR_MESSAGES["confirmation_expired"]

            # For confirm / preserve execution, verify target/constraint/version fingerprint has not drifted
            if norm_decision in ("confirm", "preserve"):
                eff_preserve = rec.get("mustPreserve") if current_must_preserve is None else current_must_preserve
                eff_locked = rec.get("lockedObjects") if current_locked_objects is None else current_locked_objects
                eff_version = rec.get("targetVersion") if current_target_version is None else current_target_version
                expected_fp = compute_confirmation_fingerprint(
                    project_id=rec["projectId"],
                    session_id=rec["sessionId"],
                    strategy=rec["strategy"],
                    original_message=rec["originalMessage"],
                    pick_ids=rec.get("pickIds") or [],
                    focused_part_paths=rec.get("focusedPartPaths") or [],
                    mentioned_files=rec.get("mentionedFiles") or [],
                    conflict_targets=rec.get("conflictTargets") or [],
                    must_preserve=eff_preserve,
                    locked_objects=eff_locked,
                    target_version=str(eff_version or ""),
                )
                if expected_fp != rec.get("fingerprint"):
                    return (
                        None,
                        "confirmation_stale_target_changed",
                        _CONFIRM_ERROR_MESSAGES["confirmation_stale_target_changed"],
                    )

            rec["status"] = "cancelled" if norm_decision == "cancel" else "consumed"
            rec["decision"] = norm_decision
            rec["resolvedAt"] = ts
            self._save()
            return dict(rec), None, ""


