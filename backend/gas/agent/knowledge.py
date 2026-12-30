"""Permanent universal game-dev experience memory, engine detection & dynamic Skills injection."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

from ..config import APP_DATA_DIR, bundle_root

KNOWLEDGE_DIR = bundle_root() / "knowledge"
MODELING_EXP_PATH = KNOWLEDGE_DIR / "modeling_experience.md"
SCENE_PROP_EXP_PATH = KNOWLEDGE_DIR / "scene_prop_modeling_experience.md"
MAP_EXP_PATH = KNOWLEDGE_DIR / "map_making_experience.md"
GAMEPLAY_EXP_PATH = KNOWLEDGE_DIR / "gameplay_systems_experience.md"
UI_UX_EXP_PATH = KNOWLEDGE_DIR / "ui_ux_experience.md"
ANIM_VFX_EXP_PATH = KNOWLEDGE_DIR / "animation_vfx_experience.md"
DEBUG_OPT_EXP_PATH = KNOWLEDGE_DIR / "debug_opt_experience.md"
DESIGN_ORCH_EXP_PATH = KNOWLEDGE_DIR / "design_orchestration_experience.md"
AUDIO_CAMERA_EXP_PATH = KNOWLEDGE_DIR / "audio_camera_feel_experience.md"
VERIFICATION_RULES_PATH = KNOWLEDGE_DIR / "verification_capture_rules.md"
USER_MEMORY_PATH = APP_DATA_DIR / "user_experience_memory.md"
USER_KNOWLEDGE_OVERRIDE_DIR = APP_DATA_DIR / "knowledge"


def _active_exp_path(builtin_path: Path) -> Path:
    if getattr(sys, "frozen", False):
        ovr = USER_KNOWLEDGE_OVERRIDE_DIR / builtin_path.name
        if ovr.is_file():
            return ovr
    return builtin_path


def _read_exp_text(builtin_path: Path) -> str:
    p = _active_exp_path(builtin_path)
    return p.read_text(encoding="utf-8") if p.is_file() else ""

_LEGACY_DEFAULT_SNIPPET = "基础柔和基底草（如梦幻蓝绿）"

DEFAULT_USER_MEMORY = """# 我的通用游戏开发经验与审美偏好（可随时补充，所有项目与模型永久生效）

- 【通用建模底线】拒绝粗陋方盒积木、硬卡纸软装、橡皮泥质感、大面积马赛克 UV 与悬空/穿模浮件；硬表面与布料有机结构各用擅长工具。
- 【通用场景底线】先定光影氛围与尺度比例再细化摆件；地表需基础铺装消除塑料裸地，不同区域做出明确层次与密度差异；改场景必保护未提及区域并全图防悬空体检。
- 【通用交付习惯】重大修改优先基于参考图与同机位对比核验；改完代码或场景后主动同步并保存，不掩盖报错。
"""

SKILL_ROOTS = [
    Path.home() / ".agents" / "skills",
    Path.home() / ".codex" / "skills",
]

# Engine-neutral + engine-specific skill routing table
GENERAL_SKILL_ROUTES: list[tuple[tuple[str, ...], list[str]]] = [
    (
        ("ui", "hud", "界面", "按钮", "图标", "弹窗", "菜单", "交互", "排版"),
        ["game-ui-ux"],
    ),
    (
        ("存档", "保存数据", "save", "load", "datastore", "排行榜"),
        ["save-systems"],
    ),
    (
        ("建模", "模型", "mesh", "glb", "fbx", "blender", "雕刻", "拓扑", "布料", "服装", "角色", "武器", "道具", "雕塑", "树"),
        ["blender-3d-agent-pipeline", "blender-hardsurface-modeling", "blender-asset-qa"],
    ),
    (
        ("贴图", "pbr", "uv", "材质", "粗糙", "法线", "烘焙", "normal", "roughness", "发霉", "塑料"),
        ["blender-3d-agent-pipeline", "blender-pbr-materials", "blender-texture-baking"],
    ),
    (
        ("骨骼", "权重", "蒙皮", "动画", "步态", "rig", "skin", "nla", "披风"),
        ["blender-3d-agent-pipeline", "blender-character-rigging", "blender-animation"],
    ),
    (
        ("forma", "sculta", "scolta", "硬表面", "建筑", "塔", "拱门", "齿轮", "桥梁"),
        ["sculta", "blender-hardsurface-modeling", "forma"],
    ),
    (
        ("地图", "场景", "地形", "草地", "植被", "光影", "氛围", "效果图", "悬空", "穿模", "天气", "夜景", "灯光", "关卡", "路线"),
        ["level-design", "blender-environment-kits", "blender-time-of-day"],
    ),
    (
        ("特效", "vfx", "粒子", "火星", "发射率", "烟雾", "焰心", "手感", "打击感", "震屏", "shader", "着色器"),
        ["game-feel", "shader-programming"],
    ),
    (
        ("移速", "移动速度", "跳跃高度", "跳高", "walkspeed", "jumpheight"),
        ["game-feel"],
    ),
    (
        ("优化", "卡顿", "掉帧", "内存", "lod", "面数", "draw call", "性能"),
        ["performance-optimization", "blender-game-optimization"],
    ),
    (
        ("ai", "寻路", "状态机", "行为树", "巡逻", "敌人", "npc"),
        ["game-ai"],
    ),
    (
        ("相机", "镜头", "视角", "跟拍", "第三人称", "防遮挡"),
        ["camera-systems"],
    ),
]

ENGINE_BONUS_SKILLS: dict[str, dict[str, list[str]]] = {
    "roblox": {
        "script": ["roblox-studio-workflow", "roblox-luau"],
        "ui": ["roblox-ui"],
        "save": ["roblox-datastores"],
        "physics": ["roblox-physics"],
    },
    "unity": {
        "script": ["unity-csharp-scripting", "unity-scriptableobjects"],
        "map": ["unity-navmesh", "unity-physics"],
        "anim": ["unity-animation"],
    },
    "godot": {
        "script": ["godot-gdscript", "godot-nodes-scenes"],
        "ui": ["godot-ui-control"],
        "map": ["godot-3d-essentials", "godot-physics"],
        "anim": ["godot-animation"],
    },
    "unreal": {
        "script": ["unreal-blueprints", "unreal-cpp-gameplay"],
        "ai": ["unreal-behavior-trees"],
        "vfx": ["unreal-niagara"],
    },
    "threejs": {
        "script": ["threejs-scene-setup", "threejs-gltf-loading", "threejs-materials-lighting"],
    },
}

_SKILLS_INDEX_CACHE: dict[str, Path] | None = None


def detect_project_engine(project_root: Path, configured_kind: str = "") -> str:
    """Detect active game engine from workspace files rather than assuming a single engine."""
    if project_root.is_dir():
        try:
            if (project_root / "project.godot").is_file():
                return "godot"
            if (project_root / "Assets").is_dir() and (project_root / "ProjectSettings").is_dir():
                return "unity"
            if any(project_root.glob("*.uproject")):
                return "unreal"
            if any(project_root.glob("*.rbxl")) or any(project_root.glob("*.rbxlx")) or (project_root / "default.project.json").is_file():
                return "roblox"
            pkg = project_root / "package.json"
            if pkg.is_file() and "three" in pkg.read_text(encoding="utf-8", errors="ignore").lower():
                return "threejs"
        except OSError:
            pass
    kind = (configured_kind or "").strip().lower()
    return kind or "generic"


def _ensure_user_memory() -> Path:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not USER_MEMORY_PATH.is_file():
        USER_MEMORY_PATH.write_text(DEFAULT_USER_MEMORY, encoding="utf-8")
    else:
        try:
            cur = USER_MEMORY_PATH.read_text(encoding="utf-8")
            if _LEGACY_DEFAULT_SNIPPET in cur and len(cur) < 500:
                USER_MEMORY_PATH.write_text(DEFAULT_USER_MEMORY, encoding="utf-8")
        except OSError:
            pass
    return USER_MEMORY_PATH


def append_user_memory(note: str, *, category: str = "通用经验") -> dict[str, Any]:
    """Append a reusable rule/pitfall into persistent user memory (deduplicated)."""
    p = _ensure_user_memory()
    cleaned = " ".join((note or "").strip().splitlines()).strip()
    if not cleaned:
        return {"ok": False, "error": "Empty experience note."}
    cur = p.read_text(encoding="utf-8")
    if cleaned in cur:
        return {"ok": True, "added": False, "reason": "Already recorded", "path": str(p)}
    cat = (category or "通用经验").strip()[:20]
    line = f"- 【{cat}】{cleaned}"
    updated = cur.rstrip() + "\n" + line + "\n"
    p.write_text(updated, encoding="utf-8")
    return {"ok": True, "added": True, "entry": line, "path": str(p)}


def index_local_skills(force: bool = False) -> dict[str, Path]:
    """Scan ~/.agents/skills and ~/.codex/skills once and return {skill_name: SKILL.md path}."""
    global _SKILLS_INDEX_CACHE
    if _SKILLS_INDEX_CACHE is not None and not force:
        return _SKILLS_INDEX_CACHE
    found: dict[str, Path] = {}
    for root in SKILL_ROOTS:
        if not root.is_dir():
            continue
        try:
            for d in root.iterdir():
                if not d.is_dir():
                    continue
                sf = d / "SKILL.md"
                if sf.is_file() and d.name not in found:
                    found[d.name] = sf
        except OSError:
            continue
    _SKILLS_INDEX_CACHE = found
    return found


def _list_modeling_subtopic_skills() -> list[dict[str, Any]]:
    try:
        from .domain_workflows import list_modeling_subtopic_skills

        return list_modeling_subtopic_skills()
    except Exception:
        return []


def _list_level_design_subtopic_skills() -> list[dict[str, Any]]:
    try:
        from .domain_workflows import list_level_design_subtopic_skills

        return list_level_design_subtopic_skills()
    except Exception:
        return []


def _list_lighting_atmosphere_subtopic_skills() -> list[dict[str, Any]]:
    try:
        from .domain_workflows import list_lighting_atmosphere_subtopic_skills

        return list_lighting_atmosphere_subtopic_skills()
    except Exception:
        return []


def _list_gameplay_subtopic_skills() -> list[dict[str, Any]]:
    try:
        from .domain_workflows import list_gameplay_subtopic_skills

        return list_gameplay_subtopic_skills()
    except Exception:
        return []


def _list_animation_vfx_subtopic_skills() -> list[dict[str, Any]]:
    try:
        from .domain_workflows import list_animation_vfx_subtopic_skills

        return list_animation_vfx_subtopic_skills()
    except Exception:
        return []


def _list_ui_hud_subtopic_skills() -> list[dict[str, Any]]:
    try:
        from .domain_workflows import list_ui_hud_subtopic_skills

        return list_ui_hud_subtopic_skills()
    except Exception:
        return []


def _list_audio_subtopic_skills() -> list[dict[str, Any]]:
    try:
        from .domain_workflows import list_audio_subtopic_skills

        return list_audio_subtopic_skills()
    except Exception:
        return []


def read_knowledge_bundle() -> dict[str, Any]:
    """Return all editable permanent experience playbooks & local skills index summary."""
    _ensure_user_memory()
    modeling_txt = _read_exp_text(MODELING_EXP_PATH)
    scene_prop_txt = _read_exp_text(SCENE_PROP_EXP_PATH)
    map_txt = _read_exp_text(MAP_EXP_PATH)
    gameplay_txt = _read_exp_text(GAMEPLAY_EXP_PATH)
    ui_ux_txt = _read_exp_text(UI_UX_EXP_PATH)
    anim_vfx_txt = _read_exp_text(ANIM_VFX_EXP_PATH)
    debug_opt_txt = _read_exp_text(DEBUG_OPT_EXP_PATH)
    design_orch_txt = _read_exp_text(DESIGN_ORCH_EXP_PATH)
    audio_cam_txt = _read_exp_text(AUDIO_CAMERA_EXP_PATH)
    verify_txt = _read_exp_text(VERIFICATION_RULES_PATH)
    user_txt = USER_MEMORY_PATH.read_text(encoding="utf-8") if USER_MEMORY_PATH.is_file() else ""
    skills = index_local_skills()
    return {
        "modelingExperience": modeling_txt,
        "scenePropExperience": scene_prop_txt,
        "mapExperience": map_txt,
        "gameplayExperience": gameplay_txt,
        "uiUxExperience": ui_ux_txt,
        "animationVfxExperience": anim_vfx_txt,
        "debugOptExperience": debug_opt_txt,
        "designOrchestrationExperience": design_orch_txt,
        "audioCameraFeelExperience": audio_cam_txt,
        "verificationRules": verify_txt,
        "userMemory": user_txt,
        "modelingPath": str(_active_exp_path(MODELING_EXP_PATH)),
        "scenePropPath": str(_active_exp_path(SCENE_PROP_EXP_PATH)),
        "mapPath": str(_active_exp_path(MAP_EXP_PATH)),
        "gameplayPath": str(_active_exp_path(GAMEPLAY_EXP_PATH)),
        "uiUxPath": str(_active_exp_path(UI_UX_EXP_PATH)),
        "animationVfxPath": str(_active_exp_path(ANIM_VFX_EXP_PATH)),
        "debugOptPath": str(_active_exp_path(DEBUG_OPT_EXP_PATH)),
        "designOrchestrationPath": str(_active_exp_path(DESIGN_ORCH_EXP_PATH)),
        "audioCameraFeelPath": str(_active_exp_path(AUDIO_CAMERA_EXP_PATH)),
        "verificationPath": str(_active_exp_path(VERIFICATION_RULES_PATH)),
        "userMemoryPath": str(USER_MEMORY_PATH),
        "localSkillsCount": len(skills),
        "localSkillNamesSample": sorted(skills.keys())[:40],
        "modelingSubtopicSkills": _list_modeling_subtopic_skills(),
        "levelDesignSubtopicSkills": _list_level_design_subtopic_skills(),
        "lightingAtmosphereSubtopicSkills": _list_lighting_atmosphere_subtopic_skills(),
        "gameplaySubtopicSkills": _list_gameplay_subtopic_skills(),
        "animationVfxSubtopicSkills": _list_animation_vfx_subtopic_skills(),
        "uiHudSubtopicSkills": _list_ui_hud_subtopic_skills(),
        "audioSubtopicSkills": _list_audio_subtopic_skills(),
    }


def save_knowledge_bundle(
    *,
    modeling_experience: str | None = None,
    scene_prop_experience: str | None = None,
    map_experience: str | None = None,
    gameplay_experience: str | None = None,
    ui_ux_experience: str | None = None,
    animation_vfx_experience: str | None = None,
    debug_opt_experience: str | None = None,
    design_orchestration_experience: str | None = None,
    audio_camera_feel_experience: str | None = None,
    verification_rules: str | None = None,
    user_memory: str | None = None,
) -> dict[str, Any]:
    """Persist edits made by the user in Settings -> AI 经验库."""
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    target_dir = USER_KNOWLEDGE_OVERRIDE_DIR if getattr(sys, "frozen", False) else KNOWLEDGE_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    if modeling_experience is not None:
        (target_dir / MODELING_EXP_PATH.name).write_text(modeling_experience, encoding="utf-8")
    if scene_prop_experience is not None:
        (target_dir / SCENE_PROP_EXP_PATH.name).write_text(scene_prop_experience, encoding="utf-8")
    if map_experience is not None:
        (target_dir / MAP_EXP_PATH.name).write_text(map_experience, encoding="utf-8")
    if gameplay_experience is not None:
        (target_dir / GAMEPLAY_EXP_PATH.name).write_text(gameplay_experience, encoding="utf-8")
    if ui_ux_experience is not None:
        (target_dir / UI_UX_EXP_PATH.name).write_text(ui_ux_experience, encoding="utf-8")
    if animation_vfx_experience is not None:
        (target_dir / ANIM_VFX_EXP_PATH.name).write_text(animation_vfx_experience, encoding="utf-8")
    if debug_opt_experience is not None:
        (target_dir / DEBUG_OPT_EXP_PATH.name).write_text(debug_opt_experience, encoding="utf-8")
    if design_orchestration_experience is not None:
        (target_dir / DESIGN_ORCH_EXP_PATH.name).write_text(design_orchestration_experience, encoding="utf-8")
    if audio_camera_feel_experience is not None:
        (target_dir / AUDIO_CAMERA_EXP_PATH.name).write_text(audio_camera_feel_experience, encoding="utf-8")
    if verification_rules is not None:
        (target_dir / VERIFICATION_RULES_PATH.name).write_text(verification_rules, encoding="utf-8")
    if user_memory is not None:
        USER_MEMORY_PATH.write_text(user_memory, encoding="utf-8")
    return read_knowledge_bundle()


def _compact_project_context(project_root: Path, engine_kind: str) -> str:
    """Summarize live workspace build progress, board notes/picks, and existing asset catalog."""
    lines: list[str] = [f"- 当前识别项目引擎：`{engine_kind}` · 根目录：`{project_root.name}`"]

    builds_p = project_root / "docs" / "design" / ".genex-builds.json"
    if builds_p.is_file():
        try:
            b = json.loads(builds_p.read_text(encoding="utf-8-sig"))
            if isinstance(b, dict):
                summary = str(b.get("summary") or "").strip()
                if summary:
                    lines.append(f"- 当前项目进度摘要：{summary[:260]}")
                steps = [s for s in (b.get("steps") or []) if isinstance(s, dict)]
                if steps:
                    done_n = sum(1 for s in steps if s.get("status") == "done")
                    active = [str(s.get("title") or "") for s in steps if s.get("status") != "done"][:3]
                    lines.append(f"- 构建阶段：{done_n}/{len(steps)} 已完成；待推进：{' / '.join(active) if active else '全部完成'}")
        except (OSError, ValueError):
            pass

    board_p = project_root / "docs" / "design" / ".genex-board.json"
    if board_p.is_file():
        try:
            bd = json.loads(board_p.read_text(encoding="utf-8-sig"))
            if isinstance(bd, dict):
                stickies = [str(s.get("text") or "").strip() for s in (bd.get("stickies") or []) if isinstance(s, dict) and s.get("text")]
                notes = [str(n).strip() for n in (bd.get("notes") or []) if str(n).strip()]
                if stickies or notes:
                    joined = "；".join((stickies + notes)[:5])[:300]
                    lines.append(f"- 设计画布批注/便签：{joined}")
                use_items = [Path(k).name for k, v in (bd.get("picks") or {}).items() if isinstance(v, dict) and v.get("pick") == "use"]
                cut_items = [Path(k).name for k, v in (bd.get("picks") or {}).items() if isinstance(v, dict) and v.get("pick") == "cut"]
                if use_items:
                    lines.append(f"- 画布标为「采用」参考：{', '.join(use_items[:8])}")
                if cut_items:
                    lines.append(f"- 画布标为「淘汰」方向（勿重复）：{', '.join(cut_items[:6])}")
        except (OSError, ValueError):
            pass

    cat_p = project_root / "assets" / "CATALOG.md"
    if cat_p.is_file():
        try:
            raw = cat_p.read_text(encoding="utf-8", errors="replace")
            asset_names = re.findall(r"^\|\s*`?([A-Za-z0-9_\-\u4e00-\u9fff ]{2,42})`?\s*\|", raw, flags=re.M)
            asset_names = [a.strip() for a in asset_names if a.strip() and a.strip() not in ("资产名", "Asset", "---", "名称")]
            uniq = list(dict.fromkeys(asset_names))
            if uniq:
                lines.append(f"- 项目已有资产清单（`assets/CATALOG.md` 共 {len(uniq)} 项，优先复用禁造粗糙占位块）：{', '.join(uniq[:16])}")
        except OSError:
            pass

    for doc_name in ("AGENTS.md", "MODELING_PIPELINE.md"):
        dp = project_root / doc_name
        if dp.is_file():
            lines.append(f"- 项目本地规范：`{dp}`（如与通用经验同时存在，项目特定约定可作补充）")

    try:
        from ..engines.part_sculpt import summarize_part_manifests_for_prompt

        lines.extend(summarize_part_manifests_for_prompt(project_root))
    except Exception:
        pass

    return "\n".join(lines)


def _kw_matches_text(kw: str, text: str) -> bool:
    if not kw or not text:
        return False
    if kw.isascii():
        return bool(re.search(rf"(?<![a-z0-9_]){re.escape(kw)}(?![a-z0-9_])", text))
    return kw in text


def _match_skill_snippets(
    user_text: str,
    engine_kind: str = "generic",
    *,
    max_skills: int = 2,
    max_chars_per_skill: int = 1100,
) -> list[tuple[str, str]]:
    """Dynamically pick up to 2 most relevant local SKILL.md excerpts tailored to task + detected engine."""
    from .domain_workflows import _strip_negated_clauses

    q = _strip_negated_clauses(user_text or "").lower()
    skills_idx = index_local_skills()
    if not skills_idx or not q:
        return []

    chosen: list[str] = []

    # 1. Engine-aware skills first when relevant keywords appear
    eb = ENGINE_BONUS_SKILLS.get(engine_kind) or {}
    if any(_kw_matches_text(k, q) for k in ("ui", "hud", "界面", "按钮", "菜单", "弹窗")):
        for sn in eb.get("ui", []):
            if sn in skills_idx and sn not in chosen:
                chosen.append(sn)
    if any(_kw_matches_text(k, q) for k in ("脚本", "代码", "bug", "报错", "修复", "系统", "逻辑", "script", "client", "server", "remote")):
        for sn in eb.get("script", []):
            if sn in skills_idx and sn not in chosen:
                chosen.append(sn)
    if any(_kw_matches_text(k, q) for k in ("存档", "保存", "datastore")):
        for sn in eb.get("save", []):
            if sn in skills_idx and sn not in chosen:
                chosen.append(sn)
    if any(_kw_matches_text(k, q) for k in ("地图", "场景", "碰撞", "物理", "地形", "射线")):
        for sn in eb.get("map", []) + eb.get("physics", []):
            if sn in skills_idx and sn not in chosen:
                chosen.append(sn)

    # 2. General cross-engine skills
    for keywords, skill_names in GENERAL_SKILL_ROUTES:
        if any(_kw_matches_text(kw, q) for kw in keywords):
            for sn in skill_names:
                if sn in skills_idx and sn not in chosen:
                    chosen.append(sn)
                    if len(chosen) >= max_skills:
                        break
        if len(chosen) >= max_skills:
            break

    out: list[tuple[str, str]] = []
    for sn in chosen[:max_skills]:
        try:
            raw = skills_idx[sn].read_text(encoding="utf-8", errors="replace")
            body = re.sub(r"^---\s*\n.*?\n---\s*\n", "", raw, count=1, flags=re.DOTALL).strip()
            snippet = body[:max_chars_per_skill]
            if len(body) > max_chars_per_skill:
                snippet += "\n...(完整技能位于 " + str(skills_idx[sn]) + ")"
            out.append((sn, snippet))
        except OSError:
            continue
    return out


def build_split_experience_injection(
    project_root: Path,
    user_text: str,
    *,
    project_kind: str = "",
    has_model_pick: bool = False,
    has_scene_pick: bool = False,
    is_cli_provider: bool = False,
    enabled: bool = True,
    domain_info: dict[str, Any] | None = None,
    model_name: str = "",
    effort: str = "",
    strength_profile: dict[str, Any] | None = None,
    legacy_keyword_routing: bool = False,
) -> tuple[str, str]:
    """Return stable and dynamic context without choosing a workflow for the model.

    A concrete ``domain_info`` may still be supplied by a caller that is
    replaying an old explicit user choice.  The default live path is neutral
    and never classifies ``user_text`` with a keyword router.
    """
    if not enabled:
        return "", ""

    from .domain_workflows import build_domain_workflow_prompt, build_model_decides_prompt

    _ensure_user_memory()
    engine_kind = detect_project_engine(project_root, project_kind)

    # 1) Stable prefix block: lean & byte-identical across every turn for maximum KV-cache hit rate
    stable_sections: list[str] = ["=== GameCraft · 通用开发底线与验收总规（跨工种/跨引擎永久生效） ==="]
    user_mem = USER_MEMORY_PATH.read_text(encoding="utf-8").strip() if USER_MEMORY_PATH.is_file() else ""
    if user_mem:
        stable_sections.append(user_mem[:1400])
    vtxt = _read_exp_text(VERIFICATION_RULES_PATH).strip()
    if vtxt:
        stable_sections.append(vtxt)

    # 2) Dynamic per-turn block: model-owned capability choice + live workspace scan + matched local skills
    dynamic_sections: list[str] = []
    if domain_info is None or not legacy_keyword_routing:
        dom_block = build_model_decides_prompt()
    else:
        dom_block = build_domain_workflow_prompt(
            domain_info,
            user_text=user_text,
            model_name=model_name,
            effort=effort,
            strength_profile=strength_profile,
        )
    if dom_block:
        dynamic_sections.append(dom_block)

    proj_ctx = _compact_project_context(project_root, engine_kind)
    if proj_ctx:
        dynamic_sections.append("=== 当前工作区实时上下文 ===\n" + proj_ctx)

    if legacy_keyword_routing and not is_cli_provider:
        matched = _match_skill_snippets(user_text, engine_kind, max_skills=2, max_chars_per_skill=1100)
        if matched:
            sk_lines = ["=== 本轮按任务动态挂载的本地 Skills ==="]
            for sname, snippet in matched:
                sk_lines.append(f"[Skill: {sname}]\n{snippet}")
            dynamic_sections.append("\n\n".join(sk_lines))
    elif legacy_keyword_routing:
        matched = _match_skill_snippets(user_text, engine_kind, max_skills=3, max_chars_per_skill=80)
        if matched:
            dynamic_sections.append("=== 建议优先参考的本地 Skills ===\n" + ", ".join(sn for sn, _ in matched))

    return "\n\n".join(stable_sections), "\n\n".join(dynamic_sections)


def build_experience_injection(
    project_root: Path,
    user_text: str,
    *,
    project_kind: str = "",
    has_model_pick: bool = False,
    has_scene_pick: bool = False,
    is_cli_provider: bool = False,
    enabled: bool = True,
    legacy_keyword_routing: bool = False,
) -> str:
    """Build compact experience context for a model-owned turn.

    The old keyword-sized topic selection is available only to explicit legacy
    callers.  Production callers should leave ``legacy_keyword_routing`` off
    so the model chooses which knowledge to inspect through Skills tools.
    """
    if not enabled:
        return ""

    _ensure_user_memory()
    engine_kind = detect_project_engine(project_root, project_kind)
    q = (user_text or "").lower() if legacy_keyword_routing else ""

    want_modeling = has_model_pick or any(
        k in q
        for k in (
            "建模", "模型", "mesh", "glb", "fbx", "blender", "forma", "sculta", "雕刻", "贴图", "uv", "pbr",
            "材质", "烘焙", "骨骼", "权重", "动画", "步态", "武器", "角色", "服装", "大衣", "兜帽",
            "披风", "道具", "雕塑", "单独渲染", "隔离", "四视图", "树", "草",
        )
    )
    want_map = has_scene_pick or any(
        k in q
        for k in (
            "地图", "场景", "地形", "草地", "植被", "光影", "氛围", "效果图", "悬空", "穿模", "布局",
            "区域", "板块", "夜景", "灯光", "建筑", "地标", "路径", "道路", "水", "白模", "截屏", "体检", "建图", "关卡",
        )
    )
    want_code_or_ui = any(
        k in q
        for k in (
            "ui", "hud", "界面", "按钮", "图标", "脚本", "代码", "bug", "报错", "修复", "逻辑", "存档", "背包", "商店", "技能",
        )
    )
    want_broad = any(k in q for k in ("巡检", "全局", "总体", "规划", "从头", "整体"))

    # Avoid bloating pure UI/code fixes with unrelated 3D cloth/terrain playbooks; inject both when broad or ambiguous
    if not want_modeling and not want_map and (want_broad or not want_code_or_ui):
        want_modeling = True
        want_map = True

    sections: list[str] = ["=== GameCraft · 通用游戏开发经验库（跨风格/跨引擎自动生效） ==="]

    user_mem = USER_MEMORY_PATH.read_text(encoding="utf-8").strip() if USER_MEMORY_PATH.is_file() else ""
    if user_mem:
        sections.append(user_mem[:1400])

    if want_modeling:
        txt = _read_exp_text(MODELING_EXP_PATH).strip()
        if txt:
            sections.append(txt)

    if want_map:
        txt = _read_exp_text(MAP_EXP_PATH).strip()
        if txt:
            sections.append(txt)

    vtxt = _read_exp_text(VERIFICATION_RULES_PATH).strip()
    if vtxt:
        sections.append(vtxt)

    proj_ctx = _compact_project_context(project_root, engine_kind)
    if proj_ctx:
        sections.append("=== 当前工作区实时上下文 ===\n" + proj_ctx)

    if legacy_keyword_routing and not is_cli_provider:
        matched = _match_skill_snippets(user_text, engine_kind, max_skills=2, max_chars_per_skill=1100)
        if matched:
            sk_lines = ["=== 本轮按任务动态挂载的本地 Skills ==="]
            for sname, snippet in matched:
                sk_lines.append(f"[Skill: {sname}]\n{snippet}")
            sections.append("\n\n".join(sk_lines))
    elif legacy_keyword_routing:
        matched = _match_skill_snippets(user_text, engine_kind, max_skills=3, max_chars_per_skill=80)
        if matched:
            sections.append("=== 建议优先参考的本地 Skills ===\n" + ", ".join(sn for sn, _ in matched))

    return "\n\n".join(sections)


# ---------------------------------------------------------------------------
# v0.10.5: Skill Summarization (Compact Skill Cards) & On-Demand Section Loader
# ---------------------------------------------------------------------------

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
_FENCE_BLOCK_RE = re.compile(r"```[^\n]*\n.*?```", re.DOTALL)
_SEC_VERIFICATION_RE = re.compile(
    r"(?:^##\s*(?:五、|5[\.、\s])|验收|红线|反例|自检|Verification|Redline)",
    re.IGNORECASE,
)
_SEC_SOURCES_RE = re.compile(
    r"(?:^##\s*(?:六、|6[\.、\s])|参考来源|参考资料|出处|References|Sources)",
    re.IGNORECASE,
)


def estimate_tokens(text: str) -> int:
    """Fast, zero-dependency token estimator calibrated to o200k_base for mixed CN/EN/code."""
    if not text:
        return 0
    cjk = len(_CJK_CHAR_RE.findall(text))
    other = len(text) - cjk
    return max(1, int(round(cjk * 0.72 + other / 3.7)))


def parse_skill_sections(md_text: str) -> dict[str, Any]:
    """Parse a 5+1 section Skill markdown file into structured sections."""
    lines = (md_text or "").splitlines()
    title = ""
    preamble_lines: list[str] = []
    sections: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None

    for line in lines:
        stripped = line.strip()
        if not title and stripped.startswith("# ") and not stripped.startswith("## "):
            title = stripped
            continue
        if stripped.startswith("## "):
            if cur is not None:
                cur["body"] = "\n".join(cur["lines"]).strip()
                del cur["lines"]
                sections.append(cur)
            idx = len(sections) + 1
            is_ver = bool(_SEC_VERIFICATION_RE.search(stripped))
            is_src = bool(_SEC_SOURCES_RE.search(stripped)) and not is_ver
            cur = {
                "index": idx,
                "heading": stripped,
                "lines": [],
                "is_verification": is_ver,
                "is_sources": is_src,
            }
            continue
        if cur is None:
            preamble_lines.append(line)
        else:
            cur["lines"].append(line)

    if cur is not None:
        cur["body"] = "\n".join(cur["lines"]).strip()
        del cur["lines"]
        sections.append(cur)

    return {
        "title": title,
        "preamble": "\n".join(preamble_lines).strip(),
        "sections": sections,
    }


def _extract_compact_bullets(body: str, *, max_bullets: int = 4, max_line_chars: int = 135) -> list[str]:
    """Extract concise non-code bullet/rule lines from a skill section body."""
    no_code = _FENCE_BLOCK_RE.sub("", body or "")
    out: list[str] = []
    for raw in no_code.splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("```") or s.startswith("|---") or s.startswith("---"):
            continue
        if s.startswith("### "):
            # Keep subheading only as brief context if we still have room
            if len(out) < max_bullets:
                out.append(s[:80])
            continue
        if s.startswith(("- ", "* ", "• ")) or re.match(r"^\d+[\.、\)]\s+", s):
            cleaned = re.sub(r"\s+", " ", s)
            if len(cleaned) > max_line_chars:
                cleaned = cleaned[: max_line_chars - 1].rstrip() + "…"
            out.append(cleaned)
        elif not out and not s.startswith("|") and len(s) >= 8:
            cleaned = re.sub(r"\s+", " ", s)
            if len(cleaned) > max_line_chars:
                cleaned = cleaned[: max_line_chars - 1].rstrip() + "…"
            out.append(f"- {cleaned}")
        if len(out) >= max_bullets:
            break
    return out


def build_compact_skill_card(
    md_text: str,
    *,
    skill_id: str = "",
    tier: str = "S3",
    max_bullets_per_section: int | None = None,
) -> str:
    """Build a low-token structured Skill Card for prompt injection.

    Guarantees:
    - Never alters the full Markdown file on disk.
    - Strips verbose code templates & Section 6 source links from initial prompt.
    - ALWAYS preserves Section 5 verification / redline rules verbatim.
    - Appends a 1-line lazy-load index for `skills.read`.
    """
    raw = (md_text or "").strip()
    if not raw:
        return ""
    tier_u = (tier or "S3").upper()
    if max_bullets_per_section is None:
        if tier_u == "S5_PLUS":
            max_bullets_per_section = 2
        elif tier_u == "S4":
            max_bullets_per_section = 3
        else:
            max_bullets_per_section = 4

    parsed = parse_skill_sections(raw)
    out_parts: list[str] = []
    if parsed["title"]:
        out_parts.append(parsed["title"])
    if parsed["preamble"]:
        pre_lines = [ln.strip() for ln in parsed["preamble"].splitlines() if ln.strip()][:2]
        if pre_lines:
            pre_text = " ".join(pre_lines)
            if len(pre_text) > 180:
                pre_text = pre_text[:179] + "…"
            out_parts.append(pre_text)

    toc_entries: list[str] = []
    has_code_blocks = bool(_FENCE_BLOCK_RE.search(raw))

    for sec in parsed["sections"]:
        if sec["is_sources"]:
            continue
        heading = sec["heading"]
        idx = sec["index"]
        if tier_u in ("S4", "S5_PLUS") and (idx == 4 or "S1–S3" in heading or "S1-S3" in heading or "避坑要点" in heading):
            continue
        short_h = heading.lstrip("#").strip()
        if sec["is_verification"]:
            # ALWAYS preserve Section 5 verification redlines verbatim
            ver_body = sec["body"].strip()
            out_parts.append(f"{heading}\n{ver_body}" if ver_body else heading)
            continue
        toc_entries.append(f"{idx}:{short_h[:24]}")
        if tier_u == "S5_PLUS" and idx not in (1, 2):
            # S5_PLUS keeps ultra-compact checklist for later sections
            bullets = _extract_compact_bullets(sec["body"], max_bullets=1, max_line_chars=110)
        else:
            bullets = _extract_compact_bullets(
                sec["body"],
                max_bullets=max_bullets_per_section,
                max_line_chars=130,
            )
        if bullets:
            out_parts.append(heading + "\n" + "\n".join(bullets))
        else:
            out_parts.append(heading)

    if skill_id:
        code_hint = " 或 section='code' 读取完整代码模板" if has_code_blocks else ""
        toc_str = " | ".join(toc_entries)
        out_parts.append(
            f"[按需展开] 如需完整参数表/源码模板，调用 `skills.read(id=\"{skill_id}\", section=\"full\")`{code_hint}。目录: {toc_str}"
        )

    return "\n\n".join(p for p in out_parts if p).strip()


def _resolve_skill_file_path(skill_id: str) -> Path | None:
    """Locate a Skill Markdown file by skill_id, stem, or relative knowledge path."""
    sid = (skill_id or "").strip().replace("\\", "/").lstrip("/")
    if not sid or ".." in sid:
        return None
    candidates: list[Path] = []
    if sid.endswith(".md"):
        candidates.append(KNOWLEDGE_DIR / sid)
    else:
        candidates.append(KNOWLEDGE_DIR / f"{sid}.md")
        for sub in (
            "modeling_subtopics",
            "level_design_subtopics",
            "lighting_atmosphere_subtopics",
            "gameplay_subtopics",
            "animation_vfx_subtopics",
            "ui_hud_subtopics",
            "audio_subtopics",
            "audio",
            "2d_art",
        ):
            candidates.append(KNOWLEDGE_DIR / sub / f"{sid}.md")

    for c in candidates:
        active = _active_exp_path(c)
        if active.is_file():
            return active

    # Fallback: scan knowledge/**/*.md for stem match
    target_stem = Path(sid).stem.lower()
    if KNOWLEDGE_DIR.is_dir():
        for p in sorted(KNOWLEDGE_DIR.rglob("*.md")):
            if p.stem.lower() == target_stem:
                return _active_exp_path(p)
    return None


# Explicit numeral / Chinese / English alias normalization for read-only search_skills().
# Never used for host-side intent routing or permission decisions.
_SKILL_QUERY_CANONICAL_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"3\s*渲\s*2", re.IGNORECASE), "三渲二"),
    (re.compile(r"三\s*渲\s*二"), "三渲二"),
    (re.compile(r"3d\s*转\s*2d", re.IGNORECASE), "3d转2d 三渲二"),
    (re.compile(r"赛璐珞"), "赛璐璐"),
    (re.compile(r"cel[\s_\-]*shad(?:e|ing)", re.IGNORECASE), "cel toon 赛璐璐"),
    (re.compile(r"toon[\s_\-]*shad(?:e|ing)", re.IGNORECASE), "toon cel 卡通渲染"),
    (re.compile(r"low[\s_\-]*poly", re.IGNORECASE), "lowpoly 低多边形"),
    (re.compile(r"pbr\s*材质|physically\s*based", re.IGNORECASE), "pbr 材质"),
    (re.compile(r"rim[\s_\-]*light(?:ing)?", re.IGNORECASE), "rimlight 轮廓光"),
    (re.compile(r"path\s*finding|nav\s*mesh", re.IGNORECASE), "pathfinding navmesh 寻路"),
    (re.compile(r"sound\s*effect(?:s)?", re.IGNORECASE), "sfx 音效"),
    (re.compile(r"pixel[\s_\-]*art", re.IGNORECASE), "像素风"),
    (re.compile(r"sprite[\s_\-]*sheet", re.IGNORECASE), "sprite 图集"),
    (re.compile(r"blend[\s_\-]*tree", re.IGNORECASE), "blendtree 混合树"),
    (re.compile(r"safe[\s_\-]*area", re.IGNORECASE), "safearea 安全区"),
    (re.compile(r"hit[\s_\-]*box", re.IGNORECASE), "hitbox 判定盒"),
    (re.compile(r"hit[\s_\-]*stop", re.IGNORECASE), "hitstop 顿帧"),
    (re.compile(r"data\s*store", re.IGNORECASE), "datastore 存档"),
)


def _normalize_skill_search_query(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    extra: list[str] = []
    for pat, repl in _SKILL_QUERY_CANONICAL_REPLACEMENTS:
        if pat.search(text):
            extra.append(repl)
    if not extra:
        return text
    return f"{text} {' '.join(extra)}"


def _tokenize_skill_query(text: str) -> list[str]:
    """Extract lowercase ASCII tokens and CJK 2-grams for lightweight skill search."""
    raw = str(text or "").strip().lower()
    if not raw:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for m in re.findall(r"[a-z0-9]+", raw):
        if len(m) >= 2 and m not in seen:
            seen.add(m)
            tokens.append(m)
    for chunk in re.findall(r"[\u4e00-\u9fff]+", raw):
        if len(chunk) == 1:
            if chunk not in seen:
                seen.add(chunk)
                tokens.append(chunk)
        else:
            if chunk not in seen:
                seen.add(chunk)
                tokens.append(chunk)
            for i in range(len(chunk) - 1):
                bg = chunk[i : i + 2]
                if bg not in seen:
                    seen.add(bg)
                    tokens.append(bg)
    return tokens


# ---------------------------------------------------------------------------
# Phase 2 Track F: Read-only Skill metadata index & domain concept retrieval
# Used ONLY when skills.search / list_skills_catalog is explicitly invoked.
# Never used for automatic host-side intent routing or forced injection.
# ---------------------------------------------------------------------------

_SKILL_METADATA_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}

_SKILL_STOP_TOKENS: frozenset[str] = frozenset(
    {
        # Common conversational / question filler bigrams
        "怎么", "如何", "什么", "为什么", "怎样", "哪儿", "哪里", "哪个", "哪些",
        "一下", "一点", "一些", "一个", "一起", "一致", "一样", "一直", "一般",
        "可以", "可能", "应该", "需要", "想要", "希望", "帮忙", "帮我", "给我",
        "还是", "或者", "如果", "虽然", "但是", "然后", "时候", "时间", "现在",
        "这个", "那个", "这样", "那样", "这里", "那里", "这些", "那些", "自己",
        "我们", "你们", "他们", "今天", "明天", "昨天", "早上", "晚上", "中午",
        "你好", "您好", "谢谢", "感谢", "哈哈", "呵呵", "好的", "可以吗", "行不行",
        "觉得", "感觉", "好像", "似乎", "有点", "比较", "非常", "特别", "挺好",
        "处理", "安排", "解决", "搞定", "弄一下", "做个", "做成", "来做", "做出",
        "很多", "太多", "太少", "没有", "不要", "不是", "不能", "不会", "不行",
        "已经", "正在", "刚刚", "偶尔", "经常", "总是", "每次", "同时", "突然",
        "出来", "进去", "过来", "过去", "起来", "下来", "回来", "上去", "下去",
        "东西", "事情", "问题", "方法", "办法", "方式", "效果", "地方", "部分",
        "开始", "结束", "完成", "继续", "直接", "完全", "基本", "通常", "尽量",
        "自然", "清楚",
        # English stop words
        "the", "and", "for", "with", "that", "this", "from", "have", "what",
        "how", "why", "can", "you", "your", "are", "was", "were", "will", "not",
        "but", "get", "make", "need", "want", "like", "just", "very", "too",
        "hello", "thanks", "please", "today", "tomorrow", "weather",
    }
)

# Short, domain-authentic concept synonyms (NOT user sentences) per skill ID.
# Weights are IDF-adjusted across the 51-skill catalog so rare concepts rank higher.
_SKILL_CONCEPT_TERMS: dict[str, tuple[str, ...]] = {
    # modeling (12)
    "trees_foliage": (
        "植被", "树", "树木", "乔木", "松树", "松针", "针叶", "树冠", "枝叶",
        "叶簇", "叶片", "叶卡", "灌木", "草丛", "藤蔓", "蕨类", "苔藓", "树干",
        "分叉", "树林", "森林", "花草", "剪影", "枝条", "花坛", "竹林", "树影",
        "foliage", "canopy", "pine", "needle", "tree", "leaf", "bush", "grass",
    ),
    "rocks_terrain_props": (
        "岩石", "石头", "巨石", "悬崖", "碎石", "石堆", "岩层", "地貌", "山石",
        "重复感", "复制粘贴", "变体", "风化", "cliff", "boulder", "rock", "stone",
    ),
    "modular_architecture": (
        "建筑", "模块化", "墙体", "屋顶", "门窗", "拱门", "立柱", "走廊", "城墙",
        "隔断", "酒馆", "楼房", "房屋", "套件", "楼梯结构", "architecture", "modular", "wall", "roof",
    ),
    "scene_props_mechanisms": (
        "道具", "机关", "宝箱", "拉杆", "开关", "铁门", "吊桥", "齿轮", "家具",
        "摆件", "桌椅", "木箱", "灯笼", "prop", "mechanism", "lever", "chest",
    ),
    "weapons_gear": (
        "武器", "刀剑", "大剑", "长剑", "盾牌", "护手", "枪械", "弓箭", "法杖",
        "装备", "盔甲配件", "护腕", "weapon", "sword", "shield", "armor", "gear",
    ),
    "humanoid_characters_outfits": (
        "人形", "角色建模", "主角模型", "服饰", "披风", "风衣", "长袍", "铠甲",
        "战甲", "裙子", "外套", "穿搭", "分件", "character", "outfit", "cape", "coat",
    ),
    "creatures_monsters": (
        "生物建模", "怪物建模", "非人", "四足", "巨龙", "飞龙", "蜘蛛", "虫族",
        "史莱姆", "魔像", "怪兽", "异形", "解剖", "触手", "creature", "monster", "beast",
    ),
    "water_stylized_materials_pbr": (
        "水体", "水面", "湖泊", "河流", "海洋", "水波", "焦散", "折射", "反射",
        "pbr", "贴图", "粗糙度", "金属度", "法线贴图", "烘焙", "材质", "uv",
        "water", "roughness", "metallic", "normal", "bake", "texture",
    ),
    "vehicles_mechs": (
        "载具", "车辆", "汽车", "越野车", "坦克", "飞船", "机甲", "车轮", "机械",
        "驾驶舱", "履带", "vehicle", "car", "mech", "wheel", "ship",
    ),
    "faces_hair_eyes": (
        "人脸", "面部", "五官", "眼神", "瞳孔", "眼球", "毛发", "头发", "发型",
        "双马尾", "胡须", "眉毛", "头部", "表情", "face", "hair", "eye", "head",
    ),
    "stylized_lowpoly_npr_voxel": (
        "低多边形", "lowpoly", "low-poly", "体素", "voxel", "三渲二", "3渲2",
        "3d转2d", "赛璐璐", "赛璐珞", "卡通渲染", "卡通建模", "动漫描边",
        "动漫风格", "描边", "轮廓线", "色带", "像素风", "像素艺术", "非pbr",
        "风格化建模", "npr", "cel", "cel-shading", "toon", "outline", "pixel",
        "stylized", "sprite", "图集", "atlas",
    ),
    "destructibles_damage_states": (
        "可破坏", "破碎", "碎裂", "断面", "碎片", "损坏状态", "断裂", "爆破",
        "destructible", "fracture", "debris", "shatter", "damage",
    ),
    # level_design (9)
    "blockout_metrics_scale": (
        "白盒", "灰盒", "粗模", "尺标", "尺度", "门宽", "台阶高度", "比例", "网格",
        "blockout", "greybox", "whitebox", "metrics", "scale", "grid",
    ),
    "spatial_flow_guiding_pacing": (
        "动线", "引导", "视线", "构图", "迷路", "出口", "地标", "诱导", "节奏",
        "视觉引导", "导向", "指引", "leading", "sightline", "landmark", "flow", "pacing", "guiding",
    ),
    "terrain_biomes_environment_storytelling": (
        "生态群落", "群落", "雪山", "沙漠", "沼泽", "废墟", "环境叙事", "地形过渡",
        "biome", "terrain", "storytelling", "ruins",
    ),
    "open_world_hubs_towns": (
        "开放世界", "主城", "枢纽", "小镇", "广场", "商业街", "安全区", "大世界",
        "openworld", "hub", "town", "plaza",
    ),
    "combat_arenas_stealth_encounters": (
        "竞技场", "掩体", "潜行", "暗杀", "遭遇战", "boss房", "交战区", "绕后",
        "arena", "cover", "stealth", "encounter",
    ),
    "dungeons_interiors_verticality": (
        "地牢", "地下城", "捷径", "回环", "单向门", "钥匙锁", "垂直", "立体",
        "多层", "净空", "dungeon", "shortcut", "verticality", "loop",
    ),
    "platforming_obby_puzzles": (
        "跑酷", "跳跳乐", "obby", "平台跳跃", "连续跳", "平台间距", "跳跃距离",
        "存档点", "检查点", "移动平台", "推箱子", "解谜", "platformer", "puzzle", "checkpoint",
    ),
    "pvp_multiplayer_wave_arenas": (
        "pvp", "对战地图", "占点", "夺旗", "红蓝", "波次", "塔防地图", "对称地图",
        "防线", "multiplayer", "wave", "ctf",
    ),
    "level_optimization_streaming_collision": (
        "关卡性能", "流式加载", "streaming", "碰撞体", "空气墙", "遮挡剔除",
        "lod", "drawcall", "大地图卡顿", "collision", "occlusion", "culling",
    ),
    # lighting_atmosphere (6)
    "outdoor_daylight_sky_atmosphere": (
        "自然光", "阳光", "天空盒", "昼夜", "日落", "黄昏", "日出", "黎明", "星空",
        "月光", "户外光照", "大气散射", "skybox", "sunlight", "daynight", "outdoor",
    ),
    "interior_architectural_lighting": (
        "室内照明", "室内光", "布光", "照明", "灯光", "壁灯", "吊灯", "台灯", "火把",
        "光源", "补光", "太暗", "太黑", "看不清", "欠曝", "照亮", "地下室", "暖光",
        "冷光", "漏光", "装灯", "灯效", "light", "lighting", "lamp", "lantern", "basement",
    ),
    "color_grading_post_processing_tonemapping": (
        "调色", "后处理", "发灰", "泛白", "过曝", "对比度", "饱和度", "暗角",
        "tonemapping", "lut", "bloom", "grading", "exposure", "vignette", "aces", "agx",
    ),
    "weather_fog_volumetrics_mood": (
        "雾", "雾气", "雾效", "体积雾", "薄雾", "晨雾", "山谷雾", "迷雾", "大雾",
        "云雾", "雾蒙蒙", "大气", "空气透视", "散射", "体积光", "丁达尔", "光束",
        "耶稣光", "天气", "暴雨", "下雨", "下雪", "暴雪", "雷电", "风暴", "沙尘暴",
        "湿润", "积水", "雨雾", "fog", "mist", "haze", "volumetric", "weather", "rain", "snow", "atmosphere",
    ),
    "stylized_anime_lighting_cel_rim": (
        "二次元光照", "卡通光照", "卡通渲染", "轮廓光", "边缘光", "rimlight",
        "阴影色", "色阶", "明暗分层", "明暗交界", "赛璐璐", "赛璐珞",
        "npr光照", "三渲二光照", "三渲二", "3渲2", "3d转2d", "动漫描边",
        "描边", "npr", "anime", "rim", "toon", "cel", "cel-shading", "outline",
    ),
    "lighting_performance_shadows_optimization": (
        "阴影闪烁", "阴影优化", "光照性能", "阴影剔除", "光源太多", "投影开销",
        "shadow", "cascades", "bake_light",
    ),
    # gameplay (6)
    "character_movement_camera_3c_feel": (
        "3c", "操控手感", "操作手感", "移动手感", "跳跃手感", "二段跳", "土狼时间",
        "输入缓冲", "弹簧臂", "镜头跟随", "第三人称", "第一人称", "相机", "锁敌",
        "冲刺", "攀爬", "转身", "coyote", "buffer", "camera", "movement",
    ),
    "combat_state_machines_hitboxes_juice": (
        "战斗系统", "连招", "判定盒", "hitbox", "格挡", "弹反", "硬直", "顿帧",
        "打击感", "hitstop", "震屏", "无敌帧", "iframes", "受击", "parry", "combo",
    ),
    "enemy_ai_fsm_behavior_pathfinding": (
        "寻路", "路径", "绕障", "绕墙", "避障", "卡墙", "卡住", "墙角", "导航",
        "抖动", "来回抖", "navmesh", "pathfinding", "状态机", "fsm", "行为树",
        "巡逻", "追击", "追人", "追我", "仇恨", "警戒", "感知", "视野", "脱战",
        "敌人ai", "小怪ai", "ai", "enemy", "steer", "stuck", "patrol", "chase",
    ),
    "economy_progression_loot_configs": (
        "经济", "物价", "数值曲线", "掉落", "掉率", "抽卡", "保底", "经验曲线",
        "升级曲线", "配表", "配置表", "商店价格", "数值平衡", "economy", "loot", "gacha", "curve",
    ),
    "multiplayer_server_authority_anticheat": (
        "防外挂", "作弊", "穿墙挂", "刷钱", "服务端权威", "权威校验", "网络同步",
        "预测回滚", "remote", "anticheat", "authority", "replication", "exploit",
    ),
    "persistence_datastore_session_locking": (
        "存档", "云存档", "回档", "丢档", "覆盖", "互相覆盖", "会话锁", "datastore",
        "持久化", "离线保存", "迁移", "数据丢失", "save", "load", "persistence", "session", "lock",
    ),
    # animation_vfx (6)
    "rigging_skinning_weights_motor6d": (
        "绑骨", "骨骼", "蒙皮", "权重", "motor6d", "skinnedmesh", "关节拧巴",
        "ik", "骨架", "rig", "rigging", "skinning", "weight", "armature",
    ),
    "locomotion_combat_animation_blending": (
        "动画混合", "动作混合", "动作过渡", "动作衔接", "切到", "混合树", "blendtree",
        "blend", "动画状态机", "权重混合", "交叉淡化", "淡入淡出", "步态", "走路",
        "跑步", "奔跑", "滑步", "上半身", "挥剑动作", "僵硬", "生硬", "animationpriority",
        "关键帧事件", "anim", "locomotion", "transition", "crossfade", "blending",
    ),
    "physics_ragdoll_secondary_motion": (
        "布娃娃", "ragdoll", "次级运动", "物理惯性", "布料飘动", "头发飘动",
        "摆动", "弹簧骨", "关节限位", "secondary", "cloth", "jiggle", "spring",
    ),
    "vfx_particles_flipbooks_trails_beams": (
        "特效", "粒子", "刀光", "残影", "拖尾", "轨迹", "光束", "序列帧", "flipbook",
        "trail", "beam", "particle", "消散", "爆炸特效", "火花", "烟雾", "vfx", "emit",
    ),
    "stylized_shader_vfx_materials_decals": (
        "溶解", "能量盾", "护盾", "闪白", "受击闪白", "贴花", "地面印记", "水波印记",
        "着色器", "shader", "dissolve", "decal", "shield", "fresnel",
    ),
    "vfx_animation_performance_pooling": (
        "粒子优化", "特效优化", "对象池", "过绘", "overdraw", "特效掉帧", "粒子数量",
        "pooling", "pool", "vfx_perf",
    ),
    # ui_hud (6)
    "hud_information_architecture_clarity": (
        "hud", "血条", "蓝条", "小地图", "技能栏", "信息架构", "层级", "界面太乱",
        "可读性", "首屏", "healthbar", "minimap", "clarity",
    ),
    "responsive_multiscreen_safearea_layout": (
        "安全区", "刘海屏", "灵动岛", "挖孔屏", "多端适配", "响应式", "屏幕适配",
        "分辨率", "错位", "被挡住", "锚点", "平板适配", "手机适配", "safearea", "notch", "responsive", "anchor",
    ),
    "ui_juice_microinteractions_feedback": (
        "微交互", "回弹", "按钮动效", "数字跳动", "数值跳动", "延迟扣血", "残影掉血",
        "弹性", "tween", "缓动", "easing", "juice", "microinteraction",
    ),
    "inventory_shop_dialog_modals_ux": (
        "背包", "商店", "弹窗", "模态", "对话框", "防穿透", "同时打开", "叠加",
        "拖拽道具", "遮罩", "关闭按钮", "模态栈", "inventory", "shop", "modal", "dialog",
    ),
    "gamepad_touch_accessibility_localization": (
        "手柄", "触屏", "触控", "键盘导航", "焦点导航", "无障碍", "色盲", "本地化",
        "多语言", "翻译", "爆框", "gamepad", "touch", "accessibility", "localization", "i18n",
    ),
    "ui_rendering_performance_state_management": (
        "ui性能", "canvasgroup", "显存", "虚拟列表", "长列表", "滑动卡顿", "ui批次",
        "状态驱动", "virtual", "drawcall", "ui_perf",
    ),
    # audio (6)
    "audio_architecture_buses_loudness_mixing": (
        "母线", "总线", "响度", "lufs", "混音", "闪避", "ducking", "音量分组",
        "盖过", "sidechain", "bus", "mixer", "loudness", "mixing",
    ),
    "combat_foley_sfx_layering_variation": (
        "音效", "打击音效", "拟音", "foley", "随机变体", "音高随机", "sfx",
        "单调", "听觉疲劳", "挥剑声", "命中音效", "variation", "layering",
    ),
    "spatial_3d_audio_attenuation_occlusion_reverb": (
        "空间音效", "3d音效", "声场", "遮挡", "隔墙", "穿墙", "发闷", "闷一点",
        "清晰", "低通", "衰减", "距离衰减", "混响", "回音", "回声", "脚步声", "门口",
        "reverb", "occlusion", "attenuation", "spatial", "footstep", "lowpass",
    ),
    "adaptive_interactive_music_bgm_systems": (
        "配乐", "bgm", "背景音乐", "背景音", "切歌", "进战斗", "音轨", "分茎",
        "stem", "节拍", "动态音乐", "音乐过渡", "水平切段", "垂直分层", "music", "soundtrack", "adaptive",
    ),
    "ambient_soundscapes_weather_environmental_audio": (
        "环境音", "声景", "风声", "雨声", "鸟叫", "虫鸣", "环境氛围音", "海浪声",
        "ambience", "ambient", "soundscape",
    ),
    "audio_performance_voice_budget_streaming_memory": (
        "复音", "爆音", "破音", "截断", "声音卡顿", "音频内存", "音频池", "并发上限",
        "voice", "clipping", "polyphony", "audio_perf",
    ),
}

_PLATFORM_DETECT_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("roblox", re.compile(r"\b(?:roblox|luau|studio|meshpart|surfaceappearance|datastore|motor6d|pathfindingservice|particleemitter|canvasgroup|audioplayer)\b", re.IGNORECASE)),
    ("blender", re.compile(r"\b(?:blender|bpy|eevee|cycles|subdiv|solidify|armature|dyntopo)\b", re.IGNORECASE)),
    ("unity", re.compile(r"\b(?:unity|monobehaviour|navmeshagent|cinemachine|scriptableobject|mecanim)\b", re.IGNORECASE)),
    ("unreal", re.compile(r"\b(?:unreal|ue5|niagara|nanite|lumen|blueprint)\b", re.IGNORECASE)),
    ("godot", re.compile(r"\b(?:godot|gdscript|characterbody|tilemaplayer|animationtree)\b", re.IGNORECASE)),
    ("web", re.compile(r"\b(?:three\.?js|webgl|phaser|pixijs|canvas|html5|browser|webgpu)\b", re.IGNORECASE)),
)


def _extract_skill_purpose(preamble: str) -> str:
    """Extract a concise one-line purpose description from a skill preamble."""
    if not preamble:
        return ""
    cleaned_lines: list[str] = []
    for raw in preamble.splitlines():
        s = re.sub(r"^>\s*", "", raw.strip()).strip()
        if not s:
            continue
        s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
        s = re.sub(r"`([^`]+)`", r"\1", s)
        cleaned_lines.append(s)
    joined = " ".join(cleaned_lines)
    joined = re.sub(r"^(?:适用场景|本指南面向|目标)[：:]\s*", "", joined).strip()
    if len(joined) > 160:
        joined = joined[:159].rstrip() + "…"
    return joined


def _detect_skill_platforms(raw_text: str) -> list[str]:
    hits = [name for name, pat in _PLATFORM_DETECT_RES if pat.search(raw_text or "")]
    if not hits:
        return ["cross_engine"]
    if len(hits) >= 2 and "cross_engine" not in hits:
        hits.append("cross_engine")
    return hits


def _extract_skill_file_metadata(path: Path, fallback_title: str) -> dict[str, Any]:
    """Read and cache lightweight structural metadata and content digest for a skill file."""
    key = str(path)
    try:
        st = path.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {
            "title": fallback_title,
            "purpose": "",
            "sectionTitles": [],
            "sectionCount": 0,
            "platforms": ["cross_engine"],
            "digest": "",
            "requiresExternalCheck": False,
        }
    cached = _SKILL_METADATA_CACHE.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {
            "title": fallback_title,
            "purpose": "",
            "sectionTitles": [],
            "sectionCount": 0,
            "platforms": ["cross_engine"],
            "digest": "",
            "requiresExternalCheck": False,
        }
    parsed = parse_skill_sections(raw)
    title = parsed["title"][2:].strip() if parsed["title"].startswith("# ") else (parsed["title"] or fallback_title)
    non_src_secs = [s for s in parsed["sections"] if not s["is_sources"]]
    sec_titles = [s["heading"].lstrip("#").strip() for s in non_src_secs]
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    meta = {
        "title": title,
        "purpose": _extract_skill_purpose(parsed["preamble"]),
        "sectionTitles": sec_titles,
        "sectionCount": len(non_src_secs),
        "platforms": _detect_skill_platforms(raw),
        "digest": digest,
        "requiresExternalCheck": ("未内置自动网格质检工具" in raw) or ("待人工核对" in raw),
    }
    _SKILL_METADATA_CACHE[key] = (sig, meta)
    return meta


def get_skill_digest(skill_id: str) -> str:
    """Return the stable 12-char SHA-256 content digest for a skill file (or '')."""
    path = _resolve_skill_file_path(skill_id)
    if path is None or not path.is_file():
        return ""
    return str(_extract_skill_file_metadata(path, skill_id).get("digest") or "")


def _load_skill_catalog_entries() -> list[dict[str, Any]]:
    """Build read-only metadata entries for all official Skills declared in domain_workflows."""
    try:
        from .domain_workflows import CATALOG_GUIDES, _COLLOQUIAL_SKILL_PATTERNS, _all_subtopic_clusters
    except Exception:
        return []
    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for cluster_name, skills in [*_all_subtopic_clusters(), *CATALOG_GUIDES.items()]:
        for item in skills:
            sid = str(item.get("id") or "").strip()
            if not sid or sid in seen_ids:
                continue
            seen_ids.add(sid)
            rel_file = str(item.get("file") or "").strip()
            path = _resolve_skill_file_path(rel_file or sid)
            exists = bool(path and path.is_file())
            label = str(item.get("label") or sid)
            if exists and path is not None:
                meta = _extract_skill_file_metadata(path, label)
            else:
                meta = {
                    "title": label,
                    "purpose": "",
                    "sectionTitles": [],
                    "sectionCount": 0,
                    "platforms": ["cross_engine"],
                    "digest": "",
                    "requiresExternalCheck": False,
                }
            entries.append(
                {
                    "id": sid,
                    "cluster": cluster_name,
                    "label": label,
                    "title": meta["title"],
                    "purpose": meta["purpose"],
                    "sectionTitles": list(meta["sectionTitles"]),
                    "sectionCount": int(meta["sectionCount"]),
                    "platforms": list(meta["platforms"]),
                    "digest": meta["digest"],
                    "requiresExternalCheck": bool(meta["requiresExternalCheck"]),
                    "file": rel_file,
                    "domains": list(item.get("domains") or ()),
                    "exists": exists,
                    "_pattern": item.get("pattern"),
                    "_colloquial": _COLLOQUIAL_SKILL_PATTERNS.get(sid),
                    "_concepts": _SKILL_CONCEPT_TERMS.get(sid, ()),
                }
            )
    return entries


def _public_skill_entry(
    entry: dict[str, Any],
    *,
    score: int | float | None = None,
    match_basis: list[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": entry["id"],
        "cluster": entry["cluster"],
        "label": entry["label"],
        "title": entry["title"],
        "purpose": entry.get("purpose", ""),
        "platforms": list(entry.get("platforms") or ()),
        "sectionCount": int(entry.get("sectionCount") or 0),
        "sectionTitles": list(entry.get("sectionTitles") or ()),
        "digest": str(entry.get("digest") or ""),
        "file": entry["file"],
        "domains": list(entry["domains"]),
        "exists": bool(entry["exists"]),
    }
    if entry.get("requiresExternalCheck"):
        out["capabilities"] = {"requiresExternalGeometryCheck": True}
    if score is not None:
        out["score"] = int(round(score))
    if match_basis:
        out["matchBasis"] = list(match_basis)
    return out


def list_skills_catalog(
    *,
    cluster: str = "",
    query: str = "",
    limit: int = 200,
) -> dict[str, Any]:
    """Return a read-only catalog of official Skills (optionally filtered by cluster/query)."""
    if str(query or "").strip():
        return search_skills(query, cluster=cluster, limit=limit)
    want_cluster = str(cluster or "").strip().lower()
    cap = max(1, min(200, int(limit or 200)))
    all_entries = _load_skill_catalog_entries()
    entries = (
        [e for e in all_entries if e["cluster"].lower() == want_cluster]
        if want_cluster
        else all_entries
    )
    clusters = sorted({e["cluster"] for e in all_entries})
    return {
        "ok": True,
        "mode": "catalog",
        "total": len(entries),
        "clusters": clusters,
        "skills": [_public_skill_entry(e) for e in entries[:cap]],
    }


def search_skills(
    query: str,
    *,
    cluster: str = "",
    limit: int = 8,
) -> dict[str, Any]:
    """Read-only semantic + lexical search across all official Skills.

    Runs ONLY when explicitly invoked (e.g. via `skills.search`). Scores each
    candidate using title, concise purpose summary, section headings, platform
    applicability, IDF-weighted domain concepts, and existing technical/colloquial
    patterns. Filler-only or unrelated queries return empty rather than noise.
    """
    q_raw = str(query or "").strip()
    if not q_raw:
        return list_skills_catalog(cluster=cluster, limit=limit)
    q = _normalize_skill_search_query(q_raw)
    q_low = q.lower()
    raw_tokens = _tokenize_skill_query(q)
    q_tokens = [tok for tok in raw_tokens if tok not in _SKILL_STOP_TOKENS]
    want_cluster = str(cluster or "").strip().lower()
    cap = max(1, min(200, int(limit or 8)))

    all_entries = _load_skill_catalog_entries()
    total_docs = max(1, len(all_entries))

    # Build document frequencies for lexical tokens and concept terms
    doc_haystacks: dict[str, str] = {}
    doc_purpose: dict[str, str] = {}
    doc_sections: dict[str, str] = {}
    token_df: dict[str, int] = {tok: 0 for tok in q_tokens}
    concept_df: dict[str, int] = {}

    for entry in all_entries:
        sid = entry["id"]
        sid_low = sid.lower()
        hs = " ".join(
            [
                sid_low.replace("_", " "),
                entry["label"].lower(),
                entry["title"].lower(),
                entry["cluster"].lower().replace("_", " "),
                entry["file"].lower().replace("_", " ").replace("/", " "),
            ]
        )
        purp = str(entry.get("purpose") or "").lower()
        secs = " ".join(str(t) for t in entry.get("sectionTitles") or ()).lower()
        doc_haystacks[sid] = hs
        doc_purpose[sid] = purp
        doc_sections[sid] = secs
        combined = f"{hs} {purp} {secs}"
        for tok in q_tokens:
            if tok in combined:
                token_df[tok] += 1
        for c in entry.get("_concepts") or ():
            cl = c.lower()
            if cl not in concept_df:
                concept_df[cl] = 0
            concept_df[cl] += 1

    # Pre-detect explicit platform words present in query
    q_platforms = {
        name for name, pat in _PLATFORM_DETECT_RES if pat.search(q)
    }

    scored: list[tuple[float, list[str], dict[str, Any]]] = []
    for entry in all_entries:
        if want_cluster and entry["cluster"].lower() != want_cluster:
            continue
        sid = entry["id"]
        sid_low = sid.lower()
        hs = doc_haystacks[sid]
        purp = doc_purpose[sid]
        secs = doc_sections[sid]
        score = 0.0
        strong_signal = False
        basis: list[str] = []

        if q_low == sid_low:
            score += 120.0
            strong_signal = True
            basis.append("exact_id")
        elif len(q_low) >= 4 and (q_low in sid_low or sid_low in q_low):
            score += 28.0
            strong_signal = True
            basis.append("id")

        pat = entry.get("_pattern")
        if pat is not None:
            hits = pat.findall(q)
            if hits:
                # Cap repeat inflation from the same token while rewarding distinct terms
                uniq_hits = {str(h).lower() if isinstance(h, str) else str(h[0]).lower() for h in hits}
                score += min(4, len(uniq_hits)) * 16.0
                strong_signal = True
                basis.append("pattern")

        cpat = entry.get("_colloquial")
        if cpat is not None:
            chits = cpat.findall(q)
            if chits:
                uniq_chits = {str(h).lower() if isinstance(h, str) else str(h[0]).lower() for h in chits}
                score += min(4, len(uniq_chits)) * 16.0
                strong_signal = True
                basis.append("colloquial")

        # Domain concept synonym matching with IDF weighting
        concept_score = 0.0
        matched_concepts: list[str] = []
        for term in entry.get("_concepts") or ():
            tl = term.lower()
            if not tl:
                continue
            hit = False
            if tl.isascii():
                if len(tl) >= 2 and re.search(rf"(?<![a-z0-9_]){re.escape(tl)}(?![a-z0-9_])", q_low):
                    hit = True
            else:
                if tl in q_low:
                    hit = True
            if hit:
                # Avoid double-counting substrings of a longer already-matched concept
                if any(tl != mc and tl in mc for mc in matched_concepts):
                    continue
                df = concept_df.get(tl, 1)
                idf = math.log((total_docs + 1.0) / (df + 1.0)) + 1.0
                len_bonus = 1.35 if len(tl) >= 3 else (1.15 if len(tl) == 2 else 0.72)
                concept_score += 5.5 * idf * len_bonus
                matched_concepts.append(tl)
        if concept_score > 0:
            # Cap extreme single-query stacks slightly for balance
            score += min(concept_score, 68.0)
            strong_signal = True
            basis.append("concept")

        # IDF-weighted lexical matching on ID / title / label / purpose / section titles
        lex_score = 0.0
        hit_purpose = False
        hit_section = False
        hit_title = False
        for tok in q_tokens:
            if len(tok) == 1:
                continue
            df = token_df.get(tok, 1)
            # Suppress tokens appearing in >40% of the catalog unless reinforced
            if df / total_docs > 0.40:
                continue
            idf = math.log((total_docs + 1.0) / (df + 1.0)) + 0.6
            if tok in sid_low:
                lex_score += 3.8 * idf
                hit_title = True
            elif tok in hs:
                lex_score += 3.0 * idf
                hit_title = True
            elif tok in purp:
                lex_score += 2.2 * idf
                hit_purpose = True
            elif tok in secs:
                lex_score += 1.4 * idf
                hit_section = True
        if lex_score > 0:
            score += lex_score
            if hit_title and "title" not in basis:
                basis.append("title")
            if hit_purpose and "purpose" not in basis:
                basis.append("purpose")
            if hit_section and "section" not in basis:
                basis.append("section")

        # Light platform boost only when topic already matched
        if q_platforms and score > 0:
            ent_plats = set(entry.get("platforms") or ())
            if q_platforms & ent_plats:
                score += 4.0
                basis.append("platform")

        # Relevance floor: suppress weak bigram noise on unrelated chat queries
        if score <= 0:
            continue
        if not strong_signal and score < 9.0:
            continue

        scored.append((score, basis, entry))

    scored.sort(key=lambda item: (-item[0], item[2]["id"]))
    return {
        "ok": True,
        "mode": "search",
        "query": q_raw,
        "total": len(scored),
        "skills": [
            _public_skill_entry(e, score=s, match_basis=b)
            for s, b, e in scored[:cap]
        ],
    }


def load_skill_section(
    skill_id: str,
    section: str = "full",
    *,
    sections: list[str] | None = None,
    max_chars: int = 14000,
    offset: int = 0,
    cursor: str = "",
) -> dict[str, Any]:
    """On-demand lazy loader for full Skill sections or code templates."""
    path = _resolve_skill_file_path(skill_id)
    if path is None or not path.is_file():
        suggestions = search_skills(skill_id, limit=5).get("skills") or []
        return {
            "ok": False,
            "errorCode": "NOT_FOUND",
            "error": f"Skill not found: {skill_id}",
            "suggestions": suggestions,
            "hint": "可先调用 skills.search(query='关键词') 查找正式 Skill ID，再用 skills.read(id='正式 ID') 读取。",
        }
    raw = path.read_text(encoding="utf-8")
    parsed = parse_skill_sections(raw)
    avail = [
        {"index": s["index"], "heading": s["heading"]}
        for s in parsed["sections"]
        if not s["is_sources"]
    ]

    def _resolve_single_section(spec: str) -> tuple[str | None, str | None]:
        req = (spec or "").strip().lower()
        if not req:
            return None, "Empty section selector"
        if req in ("full", "all", "*"):
            parts = [parsed["title"]] if parsed["title"] else []
            if parsed["preamble"]:
                parts.append(parsed["preamble"])
            for s in parsed["sections"]:
                if not s["is_sources"]:
                    parts.append(f"{s['heading']}\n{s['body']}".strip())
            return "\n\n".join(parts), None
        if req == "code":
            blocks: list[str] = []
            for s in parsed["sections"]:
                if s["is_sources"]:
                    continue
                found = _FENCE_BLOCK_RE.findall(s["body"])
                if found:
                    blocks.append(f"{s['heading']}\n" + "\n\n".join(found))
            return ("\n\n".join(blocks) if blocks else "(此 Skill 无代码块)"), None
        if req.isdigit():
            idx = int(req)
            matched = [s for s in parsed["sections"] if s["index"] == idx and not s["is_sources"]]
            if not matched:
                return None, f"Section {idx} not found in {skill_id}"
            s = matched[0]
            return f"{s['heading']}\n{s['body']}".strip(), None
        matched = [
            s for s in parsed["sections"]
            if not s["is_sources"] and req in s["heading"].lower()
        ]
        if not matched:
            return None, f"No section matching '{spec}' in {skill_id}"
        return "\n\n".join(f"{s['heading']}\n{s['body']}".strip() for s in matched), None

    failed_sections: list[dict[str, str]] = []
    if sections is not None:
        if not isinstance(sections, list) or not sections:
            return {
                "ok": False,
                "errorCode": "INVALID_SECTION",
                "error": "sections must be a non-empty list of section indices or titles",
                "availableSections": avail,
            }
        resolved_blocks: list[str] = []
        norm_specs: list[str] = []
        matched_specs: list[str] = []
        for raw_spec in sections:
            spec_str = str(raw_spec or "").strip()
            block, err = _resolve_single_section(spec_str)
            if err is not None:
                failed_sections.append({"selector": spec_str, "errorCode": "INVALID_SECTION", "error": err})
                continue
            resolved_blocks.append(block or "")
            norm_specs.append(spec_str.lower())
            matched_specs.append(spec_str)
        if not resolved_blocks:
            return {
                "ok": False,
                "errorCode": "INVALID_SECTION",
                "error": failed_sections[0]["error"] if failed_sections else "No matching sections",
                "failedSections": failed_sections,
                "availableSections": avail,
            }
        content = "\n\n".join(resolved_blocks)
        target_key = "sections:" + ",".join(norm_specs)
        display_section: Any = matched_specs
    else:
        sec_req = (section or "full").strip().lower()
        block, err = _resolve_single_section(section or "full")
        if err is not None:
            return {
                "ok": False,
                "errorCode": "INVALID_SECTION",
                "error": err,
                "availableSections": avail,
            }
        content = block or ""
        target_key = f"section:{sec_req}"
        display_section = section

    version = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    target_hash = hashlib.sha256(target_key.encode("utf-8")).hexdigest()[:8]
    full_content = content
    total_chars = len(full_content)

    start_offset = int(offset or 0)
    if start_offset < 0:
        return {
            "ok": False,
            "errorCode": "INVALID_CURSOR",
            "error": f"Invalid negative offset: {offset}",
            "skillId": Path(skill_id).stem,
            "version": version,
            "availableSections": avail,
            "sections": avail,
        }

    if cursor is not None and cursor != "":
        if not isinstance(cursor, str):
            return {
                "ok": False,
                "errorCode": "INVALID_CURSOR",
                "error": f"Invalid cursor type: expected string, got {type(cursor).__name__}",
                "skillId": Path(skill_id).stem,
                "version": version,
                "availableSections": avail,
                "sections": avail,
            }
        cur_str = cursor.strip()
    else:
        cur_str = ""

    if cur_str != "":
        if cur_str.startswith("v1:"):
            parts = cur_str.split(":")
            if len(parts) != 4 or not parts[3].isdigit():
                return {
                    "ok": False,
                    "errorCode": "INVALID_CURSOR",
                    "error": f"Invalid cursor format: {cursor}",
                    "skillId": Path(skill_id).stem,
                    "version": version,
                    "availableSections": avail,
                    "sections": avail,
                }
            _, cur_ver, cur_target, cur_off = parts
            if cur_ver != version:
                return {
                    "ok": False,
                    "errorCode": "REVISION_CHANGED",
                    "error": f"Stale cursor version: expected {version}, got {cur_ver}",
                    "skillId": Path(skill_id).stem,
                    "version": version,
                    "availableSections": avail,
                    "sections": avail,
                }
            if cur_target != target_hash:
                return {
                    "ok": False,
                    "errorCode": "INVALID_CURSOR",
                    "error": "Cursor does not match requested section target",
                    "skillId": Path(skill_id).stem,
                    "version": version,
                    "availableSections": avail,
                    "sections": avail,
                }
            start_offset = int(cur_off)
        elif cur_str.isdigit():
            start_offset = int(cur_str)
        else:
            return {
                "ok": False,
                "errorCode": "INVALID_CURSOR",
                "error": f"Invalid cursor: {cursor}",
                "skillId": Path(skill_id).stem,
                "version": version,
                "availableSections": avail,
                "sections": avail,
            }

    if (total_chars > 0 and start_offset >= total_chars) or (total_chars == 0 and start_offset > 0):
        return {
            "ok": False,
            "errorCode": "INVALID_CURSOR",
            "error": f"Cursor out of bounds: offset {start_offset} >= totalChars {total_chars}",
            "skillId": Path(skill_id).stem,
            "version": version,
            "totalChars": total_chars,
            "availableSections": avail,
            "sections": avail,
        }

    safe_max = max(1, int(max_chars or 14000))
    page = full_content[start_offset : start_offset + safe_max]
    end_offset = start_offset + len(page)
    truncated = end_offset < total_chars
    starts_inside_fence = (full_content[:start_offset].count("```") % 2) == 1
    unclosed_code_fence = (full_content[:end_offset].count("```") % 2) == 1
    next_cursor = f"v1:{version}:{target_hash}:{end_offset}" if truncated else ""
    truncation_notice = "...[truncated]" if truncated else ""

    rel_name = str(path.relative_to(KNOWLEDGE_DIR)) if path.is_relative_to(KNOWLEDGE_DIR) else path.name
    result: dict[str, Any] = {
        "ok": True,
        "status": "partial" if failed_sections else "ok",
        "skillId": Path(skill_id).stem,
        "file": rel_name,
        "section": display_section,
        "version": version,
        "digest": version,
        "availableSections": avail,
        "sections": avail,
        "offset": start_offset,
        "totalChars": total_chars,
        "nextCursor": next_cursor,
        "truncated": truncated,
        "truncationNotice": truncation_notice,
        "startsInsideCodeFence": starts_inside_fence,
        "unclosedCodeFence": unclosed_code_fence,
        "estimatedTokens": estimate_tokens(page),
        "content": page,
    }
    if failed_sections:
        result["failedSections"] = failed_sections
    return result
