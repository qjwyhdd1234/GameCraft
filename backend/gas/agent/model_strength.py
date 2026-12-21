"""Future-Proof Model-Strength Adaptive Engine: 4 Tiers (S1-S5+), Per-Capability Matrix,
Universal 2-Level Skill Pruning, Controlled Exploration Probe & Dynamic Stage Collapse.

Designed to stay effective even when future models undergo a qualitative leap without
requiring hardcoded model-name regex updates:
- `S1_S2` (light / fast / lower-reliability): full 5-part Skills, deterministic tools first,
  10-step cap, mandatory small-step readback.
- `S3` (standard balanced — safe default for unknown models): full 5-part Skills, 14-step cap.
- `S4` (frontier fast-lane): auto-prunes `## 4. 当前阶段（S1–S3）避坑要点`, keeps Sections 1/2/3/5,
  16-step cap, autonomous batching.
- `S5_PLUS` (qualitative-leap Goal-Only autonomous — earned purely via verified zero-rework
  mastery per capability dimension or via controlled single-turn exploration probe):
  auto-prunes BOTH `## 4. 当前阶段（S1–S3）避坑要点` AND `## 1. 全流程步骤`, preserving ONLY
  evergreen quality standards (`## 2`), quantitative guardrails (`## 3`), and immutable final
  QA gates (`## 5`); enables Dynamic Stage Collapse (`dynamicStageCollapse=True`) and 24-step cap.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from ..config import APP_DATA_DIR
from ..engines.adaptive_builder import ModelExperienceLedger, VALID_DIMENSIONS

_LIGHT_MODEL_RE = re.compile(
    r"(\bflash\b|\bhaiku\b|\bmini\b|\bnano\b|\blite\b|\bturbo\b|\bsmall\b|\binstant\b|\b7b\b|\b8b\b|\b9b\b|\b14b\b|\b32b\b)",
    re.IGNORECASE,
)
_FRONTIER_MODEL_RE = re.compile(
    r"(opus|gpt-5|gpt5|\bo1\b|\bo3\b|\bo4\b|gemini-3-pro|gemini-2\.5-pro|pro-preview|ultra|deepseek-r1|reasoner)",
    re.IGNORECASE,
)

# Section 1: procedural step-by-step recipe (pruned only at S5_PLUS Goal-Only tier)
_STEP_BY_STEP_SECTION_RE = re.compile(
    r"(?ms)^##\s*1\.\s*全流程步骤.*?(?=^##\s+|\Z)"
)
# Section 4: current-era S1-S3 pitfall & golden code scaffold (pruned at S4 and S5_PLUS)
_S1_S3_SECTION_RE = re.compile(
    r"(?ms)^##\s*4\.\s*当前阶段[（(]S1[–\-—]S3[）)]避坑要点.*?(?=^##\s+|\Z)"
)
_S1_S3_TAG_BLOCK_RE = re.compile(
    r"(?ms)<!--\s*S1-S3-ONLY\s*-->.*?<!--\s*/S1-S3-ONLY\s*-->"
)
# Section 6: human developer provenance bibliography (kept on disk for auditability, stripped at LLM runtime)
_SOURCES_SECTION_RE = re.compile(
    r"(?ms)^##\s*6\.\s*人类开发者教学与实战来源.*?(?=^##\s+|\Z)"
)

DOMAIN_TO_LEDGER_DIMENSION: dict[str, str] = {
    "character_outfit": "visual",
    "scene_prop_foliage": "visual",
    "animation_vfx": "visual",
    "map_level": "spatial",
    "gameplay_system": "code",
    "ui_hud": "code",
    "debug_qa_opt": "code",
    "design_orchestration": "tool_use",
}

_TIER_ORDER = ("S1_S2", "S3", "S4", "S5_PLUS")

_TIER_SPECS: dict[str, dict[str, Any]] = {
    "S1_S2": {
        "tier": "S1_S2",
        "label": "轻量稳健档（S1–S2）",
        "skillMode": "full_scaffold",
        "toolStrategy": "guided_stepwise",
        "toolSurface": "deterministic_first",
        "stageMaxSteps": 10,
        "fastMaxSteps": 8,
        "readonlyMaxSteps": 8,
        "allowBatchMutations": False,
        "preferDeterministicTools": True,
        "dynamicStageCollapse": False,
    },
    "S3": {
        "tier": "S3",
        "label": "标准均衡档（S3）",
        "skillMode": "full_scaffold",
        "toolStrategy": "balanced_scaffold",
        "toolSurface": "balanced",
        "stageMaxSteps": 14,
        "fastMaxSteps": 12,
        "readonlyMaxSteps": 10,
        "allowBatchMutations": True,
        "preferDeterministicTools": True,
        "dynamicStageCollapse": False,
    },
    "S4": {
        "tier": "S4",
        "label": "强模型快车道（S4）",
        "skillMode": "concise_evergreen",
        "toolStrategy": "autonomous_batch",
        "toolSurface": "full_batch",
        "stageMaxSteps": 16,
        "fastMaxSteps": 14,
        "readonlyMaxSteps": 10,
        "allowBatchMutations": True,
        "preferDeterministicTools": False,
        "dynamicStageCollapse": False,
    },
    "S5_PLUS": {
        "tier": "S5_PLUS",
        "label": "未来质变自主档（S5+ Goal-Only）",
        "skillMode": "goal_only",
        "toolStrategy": "goal_only_autonomous",
        "toolSurface": "unrestricted_direct",
        "stageMaxSteps": 24,
        "fastMaxSteps": 18,
        "readonlyMaxSteps": 12,
        "allowBatchMutations": True,
        "preferDeterministicTools": False,
        "dynamicStageCollapse": True,
    },
}


def _default_ledger_dir() -> Path:
    return APP_DATA_DIR / "adaptive_builder"


def infer_base_model_tier(model_name: str, *, effort: str = "") -> str:
    """Infer baseline strength tier from model identifier (caps at S4; S5_PLUS is strictly evidence-earned)."""
    raw = (model_name or "").strip()
    if not raw:
        return "S3"
    if _LIGHT_MODEL_RE.search(raw):
        return "S1_S2"
    if _FRONTIER_MODEL_RE.search(raw):
        return "S4"
    if "sonnet" in raw.lower() and str(effort or "").strip().lower() in ("high", "max", "xhigh"):
        return "S4"
    return "S3"


def _recent_dimension_records(
    ledger: ModelExperienceLedger,
    model_id: str,
    dimension: str,
    limit: int = 5,
    *,
    task_type: str = "",
    provider: str = "",
    engine: str = "",
) -> list[dict[str, Any]]:
    tt = (task_type or "").strip()
    prov = (provider or "").strip()
    eng = (engine or "").strip()
    recs = [
        r
        for r in (getattr(ledger, "_state", {}) or {}).get("records", [])
        if r.get("source") == "verified"
        and r.get("modelId") == model_id
        and r.get("dimension") == dimension
        and (not tt or r.get("taskType") == tt)
        and (not prov or (r.get("provider") or "") == prov)
        and (not eng or (r.get("engine") or "") == eng)
    ]
    return recs[-limit:]


def _resolve_dimension_tier(
    *,
    base_tier: str,
    model_id: str,
    dimension: str,
    ledger: ModelExperienceLedger | None,
    allow_auto_promote: bool = True,
    task_type: str = "",
    provider: str = "",
    engine: str = "",
) -> dict[str, Any]:
    """Resolve one capability dimension (`code` / `spatial` / `visual` / `tool_use`) with optional taskType/provider/engine isolation."""
    effective_tier = base_tier
    exploration_probe = False
    reason = "按模型基准档位匹配"
    stats: dict[str, Any] = {
        "samples": 0,
        "firstPassRate": 0.0,
        "finalPassRate": 0.0,
        "avgReworks": 0.0,
    }

    if not model_id or ledger is None:
        return {
            "dimension": dimension,
            "tier": effective_tier,
            "explorationProbe": False,
            "reason": reason,
            "stats": stats,
        }

    stats = ledger.summarize(
        model_id=model_id,
        dimension=dimension,
        task_type=task_type or None,
        provider=provider or None,
        engine=engine or None,
    )
    recent = _recent_dimension_records(
        ledger,
        model_id,
        dimension,
        limit=5,
        task_type=task_type,
        provider=provider,
        engine=engine,
    )
    samples = int(stats.get("samples") or 0)
    first_pass = float(stats.get("firstPassRate") or 0.0)
    final_pass = float(stats.get("finalPassRate") or 0.0)
    avg_reworks = float(stats.get("avgReworks") or 0.0)
    idx = _TIER_ORDER.index(base_tier)

    # 1) Instant safety fallback if the latest high-autonomy / probe run failed or reworked
    latest = recent[-1] if recent else None
    latest_high_autonomy_failed = bool(
        latest
        and latest.get("strategy") in ("goal_only_autonomous", "exploration_probe")
        and (not latest.get("finalPass") or int(latest.get("reworkCount") or 0) > 0)
    )
    if latest_high_autonomy_failed:
        safe_idx = max(0, min(idx, _TIER_ORDER.index("S4") - (1 if base_tier == "S4" else 0)))
        effective_tier = _TIER_ORDER[safe_idx]
        reason = f"{dimension} 维度上轮高自由度试探出现返工/未通过 → 立即安全回落至 {effective_tier}"
        return {
            "dimension": dimension,
            "tier": effective_tier,
            "explorationProbe": False,
            "reason": reason,
            "stats": stats,
        }

    # 2) Auto-downgrade on poor reliability
    if samples >= 3 and (final_pass < 0.65 or avg_reworks >= 1.5):
        if idx > 0:
            effective_tier = _TIER_ORDER[idx - 1]
            reason = (
                f"{dimension} 实测降档（近 {samples} 次通过率 {final_pass*100:.0f}% / 返工 {avg_reworks:.1f} → 切回严格脚手架）"
            )
    elif not allow_auto_promote:
        if samples > 0:
            reason = "按模型基准档位匹配（自动升档已暂停，仅保留安全降档）"
    # 3) Evidence-driven S5_PLUS unlock (works for ANY future model name without regex updates!)
    elif samples >= 4 and first_pass >= 0.85 and final_pass >= 0.95 and avg_reworks <= 0.25:
        effective_tier = "S5_PLUS"
        reason = (
            f"{dimension} 实测达标解锁 S5+（{samples} 次首过率 {first_pass*100:.0f}% / 终过率 {final_pass*100:.0f}% → 启用 Goal-Only 与阶段折叠）"
        )
    # 4) Evidence-driven promotion to S4 (or S1_S2 -> S3)
    elif samples >= 3 and final_pass >= 0.85 and avg_reworks <= 0.5:
        promoted_idx = min(idx + 1, _TIER_ORDER.index("S4"))
        effective_tier = _TIER_ORDER[promoted_idx]
        if effective_tier != base_tier:
            reason = (
                f"{dimension} 实测升档（{samples} 次通过率 {final_pass*100:.0f}% / 返工 {avg_reworks:.1f} → 升至 {effective_tier}）"
            )
        # If already at S4 with 3 perfect zero-rework runs, run a controlled S5_PLUS probe on run 4!
        if effective_tier == "S4" and first_pass == 1.0 and final_pass == 1.0 and avg_reworks == 0.0:
            effective_tier = "S5_PLUS"
            exploration_probe = True
            reason = f"{dimension} 连续 {samples} 次零返工一次过 → 触发 S5+ 受控试探（跳过冗长步骤并折叠阶段，翻车即秒退回）"
    # 5) Early controlled exploration probe (samples == 2, 100% first-pass zero-rework momentum)
    elif samples == 2 and first_pass == 1.0 and final_pass == 1.0 and avg_reworks == 0.0:
        next_idx = min(idx + 1, len(_TIER_ORDER) - 1)
        if next_idx > idx:
            effective_tier = _TIER_ORDER[next_idx]
            exploration_probe = True
            reason = f"{dimension} 连续 2 次零返工一次过 → 自动试探升档至 {effective_tier}（验证通过即固化，返工即秒退）"

    return {
        "dimension": dimension,
        "tier": effective_tier,
        "explorationProbe": exploration_probe,
        "reason": reason,
        "stats": stats,
    }


def resolve_capability_matrix(
    model_name: str,
    *,
    effort: str = "",
    ledger_dir: Path | None = None,
    allow_auto_promote: bool = True,
    task_type: str = "",
    provider: str = "",
    engine: str = "",
) -> dict[str, dict[str, Any]]:
    """Resolve independent strength tiers across all 4 capability dimensions (`code`, `spatial`, `visual`, `tool_use`)."""
    base_tier = infer_base_model_tier(model_name, effort=effort)
    clean_model = (model_name or "").strip()
    ledger: ModelExperienceLedger | None = None
    if clean_model:
        try:
            ledger = ModelExperienceLedger(ledger_dir or _default_ledger_dir())
        except Exception:
            ledger = None
    return {
        dim: _resolve_dimension_tier(
            base_tier=base_tier,
            model_id=clean_model,
            dimension=dim,
            ledger=ledger,
            allow_auto_promote=allow_auto_promote,
            task_type=task_type,
            provider=provider,
            engine=engine,
        )
        for dim in VALID_DIMENSIONS
    }


def resolve_model_strength_profile(
    model_name: str,
    domain: str = "gameplay_system",
    *,
    effort: str = "",
    ledger_dir: Path | None = None,
    allow_auto_promote: bool = True,
    provider: str = "",
    engine: str = "",
) -> dict[str, Any]:
    """Resolve active model strength profile scoped strictly by (model, provider, dimension, taskType, engine)."""
    base_tier = infer_base_model_tier(model_name, effort=effort)
    clean_model = (model_name or "").strip()
    clean_provider = (provider or "").strip()
    clean_engine = (engine or "").strip()
    dim = DOMAIN_TO_LEDGER_DIMENSION.get(domain, "tool_use")
    matrix = resolve_capability_matrix(
        clean_model,
        effort=effort,
        ledger_dir=ledger_dir,
        allow_auto_promote=allow_auto_promote,
        provider=clean_provider,
        engine=clean_engine,
    )
    # Fine-grained taskType isolation so passes in gameplay_system never promote untested ui_hud
    ledger: ModelExperienceLedger | None = None
    if clean_model:
        try:
            ledger = ModelExperienceLedger(ledger_dir or _default_ledger_dir())
        except Exception:
            ledger = None
    dim_res = _resolve_dimension_tier(
        base_tier=base_tier,
        model_id=clean_model,
        dimension=dim,
        ledger=ledger,
        allow_auto_promote=allow_auto_promote,
        task_type=domain,
        provider=clean_provider,
        engine=clean_engine,
    )
    effective_tier = str(dim_res["tier"])
    spec = dict(_TIER_SPECS[effective_tier])
    cap_mat = {d: info["tier"] for d, info in matrix.items()}
    cap_mat[dim] = effective_tier
    spec.update(
        {
            "modelName": clean_model,
            "provider": clean_provider,
            "engine": clean_engine,
            "baseTier": base_tier,
            "domain": domain,
            "dimension": dim,
            "explorationProbe": bool(dim_res.get("explorationProbe")),
            "adjustmentReason": str(dim_res.get("reason") or "按模型基准档位匹配"),
            "ledgerStats": dim_res.get("stats") or {},
            "capabilityMatrix": cap_mat,
        }
    )
    return spec


def adapt_skill_markdown_for_strength(markdown_text: str, profile: dict[str, Any] | None) -> str:
    """Universal 2-level Skill pruning across ALL current and future 5-part domain Skills.

    - `full_scaffold` (S1_S2 / S3): keeps all 5 sections verbatim.
    - `concise_evergreen` (S4): prunes Section 4 (`## 4. 当前阶段（S1–S3）避坑要点`) & S1-S3 tags.
    - `goal_only` (S5_PLUS): prunes BOTH Section 4 AND Section 1 (`## 1. 全流程步骤`), preserving
      ONLY evergreen aesthetic/quality standards (`## 2`), quantitative guardrails (`## 3`), and
      immutable final QA gates (`## 5`).
    """
    text = (markdown_text or "").strip()
    if not text:
        return text
    # Always strip Section 6 human-audit bibliography at runtime to save prompt tokens across all tiers
    text = _SOURCES_SECTION_RE.sub("", text).strip()
    if not profile:
        return text
    mode = str(profile.get("skillMode") or "full_scaffold")
    if mode == "full_scaffold":
        return text

    pruned = _S1_S3_TAG_BLOCK_RE.sub("", text)
    if _S1_S3_SECTION_RE.search(pruned):
        sec4_stub = (
            "## 4. 强模型自主执行模式（已自动精简 S1–S3 细碎代码模板）\n"
            "- 当前模型处于高阶自主档：保持上述常青品质标准、量化红线与引擎硬限制，可自主编写高质量脚本并批量推进；终验红线（第 5 节）绝不降级。\n\n"
        )
        pruned = _S1_S3_SECTION_RE.sub(sec4_stub, pruned)

    if mode == "goal_only" and _STEP_BY_STEP_SECTION_RE.search(pruned):
        sec1_stub = (
            "## 1. 目标导向自主规划（S5+ Goal-Only 已折叠固定步骤）\n"
            "- 当前模型在本能力维度已通过实测零返工认证：无需拘泥于固定流水线步骤，请直接围绕最终目标、第 2 节常青品质标准与第 3 节量化红线自主规划最优实现路径，并在完工后严格通过第 5 节实机验收红线。\n\n"
        )
        pruned = _STEP_BY_STEP_SECTION_RE.sub(sec1_stub, pruned)

    return pruned.strip()


def collapse_stages_for_strength(
    stages: list[dict[str, Any]],
    profile: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Dynamically collapse intermediate scaffold stages for S5_PLUS (or active S5_PLUS probe)
    while NEVER collapsing Stage 0 user concept lock, read-only/planning stages, custom build steps,
    or the final immutable QA gate stage.
    """
    if not stages or not profile or not profile.get("dynamicStageCollapse"):
        return stages
    if any(st.get("buildStepId") for st in stages):
        return stages
    if len(stages) <= 2:
        return stages

    prefix: list[dict[str, Any]] = []
    idx = 0
    while idx < len(stages) and (
        str(stages[idx].get("id") or "") == "stage_0_concept"
        or bool(stages[idx].get("readOnlyOrPlanning"))
    ):
        prefix.append(dict(stages[idx]))
        idx += 1

    remaining = stages[idx:]
    if len(remaining) <= 2:
        return stages

    middle = remaining[:-1]
    final_stage = dict(remaining[-1])

    merged_titles = " → ".join(str(s.get("title") or s.get("id") or "") for s in middle)
    merged_focus = "\n".join(
        f"- 【{s.get('title') or s.get('id')}】{s.get('focus') or ''}" for s in middle
    )
    collapsed_stage: dict[str, Any] = {
        "id": "s5_collapsed_autonomous_exec",
        "title": f"S5+ 自主直出合并执行（{len(middle)} 阶段合一）",
        "focus": (
            f"当前模型在本能力维度已解锁【动态阶段折叠】，允许在单次连续自主回合内直接贯通完成以下 {len(middle)} 个中间阶段"
            f"（{merged_titles}），无需逐阶段停顿，完成后直接进入终验门禁：\n{merged_focus}"
        ),
        "gateKind": str(middle[-1].get("gateKind") or "auto"),
        "shouldCritic": any(bool(s.get("shouldCritic")) for s in middle),
        "collapsedFrom": [str(s.get("id") or "") for s in middle],
    }

    combined = prefix + [collapsed_stage, final_stage]
    return [{**st, "index": new_idx} for new_idx, st in enumerate(combined, start=1)]


def format_tool_calling_directive(profile: dict[str, Any], domain: str = "") -> str:
    """Return a concise tool-calling pacing & scaffolding directive tailored to the active strength tier."""
    tier = str(profile.get("tier") or "S3")
    label = str(profile.get("label") or "标准均衡档（S3）")
    reason = str(profile.get("adjustmentReason") or "")
    step_cap = int(profile.get("stageMaxSteps") or 14)
    probe_tag = " · 受控试探" if profile.get("explorationProbe") else ""

    if tier == "S1_S2":
        return (
            f"- 模型强度自适应策略：【{label}{probe_tag} · {reason}】强制小步稳推（单阶段预算 {step_cap} 步）："
            "优先调用高封装确定性工具（Sculta / 配方脚本 / 黄金代码模板 / `model_part_sculpt` 分件锁定），"
            "每次只改 1 个小目标并立刻跑回读/质检，严禁一次性跨多文件或多部件盲改。"
        )
    if tier == "S5_PLUS":
        return (
            f"- 模型强度自适应策略：【{label}{probe_tag} · {reason}】目标导向全自主直出（单阶段预算 {step_cap} 步 · 已启用动态阶段折叠）："
            "已自动折叠 S1–S3 避坑代码与固定步骤模板，开放全工具面与跨阶段一次性合并执行，请直接按常青品质标准与量化红线自主规划最优路径；"
            "但所有终验硬门禁（`qa_check_*` / `Playtest` / 实机多视角对照）绝不跳过或降级，如出现返工系统将自动回落脚手架。"
        )
    if tier == "S4":
        return (
            f"- 模型强度自适应策略：【{label}{probe_tag} · {reason}】高自由度快车道（单阶段预算 {step_cap} 步）："
            "已自动裁剪 S1–S3 冗长避坑模板，允许合并相邻探测与批量工具调用、自由编写复杂脚本或跨文件联动；"
            "但所有终验硬门禁（`qa_check_*` / `Playtest` / 实机多视角对照）绝不跳过或降级。"
        )
    return (
        f"- 模型强度自适应策略：【{label}{probe_tag} · {reason}】标准平衡脚手架（单阶段预算 {step_cap} 步）："
        "按完整分阶段工作流与黄金代码片段稳步推进，支持轻量并行只读探测，写操作完成后必跑对应域质检。"
    )


def record_turn_outcome_to_ledger(
    *,
    model_name: str,
    domain: str,
    strategy: str,
    first_pass: bool,
    final_pass: bool,
    rework_count: int,
    duration_sec: float,
    cost_usd: float = 0.0,
    ledger_dir: Path | None = None,
    provider: str = "",
    engine: str = "",
    skill_ids: list[str] | None = None,
    skill_mode: str = "",
    experience_tokens: int = 0,
    tool_tokens: int = 0,
) -> dict[str, Any] | None:
    """Persist real verified turn outcome into `ModelExperienceLedger` (never raises)."""
    clean_model = (model_name or "").strip()
    if not clean_model:
        return None
    dim = DOMAIN_TO_LEDGER_DIMENSION.get(domain, "tool_use")
    try:
        ledger = ModelExperienceLedger(ledger_dir or _default_ledger_dir())
        return ledger.record(
            model_id=clean_model,
            dimension=dim,
            task_type=domain or "gameplay_system",
            strategy=strategy or "balanced_scaffold",
            first_pass=bool(first_pass),
            final_pass=bool(final_pass),
            rework_count=max(0, int(rework_count)),
            duration_sec=max(0.0, float(duration_sec)),
            cost_usd=max(0.0, float(cost_usd)),
            provider=provider,
            engine=engine,
            skill_ids=skill_ids,
            skill_mode=skill_mode,
            experience_tokens=experience_tokens,
            tool_tokens=tool_tokens,
        )
    except Exception:
        return None
