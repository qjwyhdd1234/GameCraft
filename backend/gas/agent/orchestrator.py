"""GameCraft Agent entry point. Execution lives in runtime. Legacy inspection utilities are read-only."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any, Awaitable, Callable

from ..config import ConfigStore
from ..db import StudioDB
from ..engines.studio_bridge import StudioBridge
from .runtime.loop import run
from .runtime.transactions import _UNSET, undo
from .runtime.journal import Journal
from .runtime.providers import Provider

from .rules import RulesStore
from .runtime.model_session import ModelSessionManager
from .runtime_policy import ReadOnlyToolCache, RuntimePolicyStore
from .telemetry import AgentUsageLedger
from .tools import _safe_project_path

from .workflow import (
    CheckpointManager,
    SteerBroker,
)

ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]

def _is_rate_limit_or_transient_error(exc: BaseException) -> bool:
    txt = str(exc or "").lower()
    return any(
        tok in txt
        for tok in (
            "429",
            "rate limit",
            "rate_limit",
            "quota",
            "too many requests",
            "generate_content_free_tier_requests",
            "resource_exhausted",
            "503",
            "service unavailable",
            "timeout",
            "timed out",
        )
    )


def _summarize_executed_tools(tool_events: list[dict[str, Any]]) -> str:
    if not tool_events:
        return ""
    ok_names: list[str] = []
    fail_names: list[str] = []
    for ev in tool_events:
        if not isinstance(ev, dict):
            continue
        t = str(ev.get("tool") or "").strip()
        if not t or t in ("checkpoint", "intent_resolution"):
            continue
        if ev.get("ok") is False:
            fail_names.append(t)
        else:
            ok_names.append(t)
    parts: list[str] = []
    if ok_names:
        parts.append(f"已执行工具：{', '.join(ok_names[:8])}")
    if fail_names:
        parts.append(f"失败工具：{', '.join(fail_names[:4])}")
    return "；".join(parts)


_DELETE_INTENT_RE = re.compile(r"(删掉|删除|移除|去掉|干掉|清掉|摧毁|remove|delete|destroy)", re.IGNORECASE)
_DECISION_FENCE_RE = re.compile(r"```(?:gamecraft|dreamcraft)-choice\s*\n([\s\S]*?)```", re.IGNORECASE)


def extract_decision_card(text: str) -> tuple[str, dict[str, Any] | None]:
    """Parse an optional fenced ```gamecraft-choice JSON block from CLI/text replies."""
    if not text or "-choice" not in text.lower():
        return text, None
    m = _DECISION_FENCE_RE.search(text)
    if not m:
        return text, None
    raw_json = m.group(1).strip()
    try:
        data = json.loads(raw_json)
    except ValueError:
        return text, None
    if not isinstance(data, dict):
        return text, None
    raw_opts = data.get("options") if isinstance(data.get("options"), list) else []
    opts: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_opts[:6], start=1):
        if isinstance(item, str) and item.strip():
            opts.append({"id": f"opt_{idx}", "label": item.strip()[:48], "description": "", "recommended": idx == 1})
        elif isinstance(item, dict) and str(item.get("label") or "").strip():
            opts.append(
                {
                    "id": str(item.get("id") or f"opt_{idx}")[:32],
                    "label": str(item.get("label") or "").strip()[:48],
                    "description": str(item.get("description") or "").strip()[:180],
                    "recommended": bool(item.get("recommended", False)),
                }
            )
    if not opts:
        return text, None
    card = {
        "question": str(data.get("question") or "请选择接下来的执行方案：").strip()[:260],
        "recap": str(data.get("recap") or "").strip()[:260],
        "stepLabel": str(data.get("stepLabel") or data.get("step_label") or "").strip()[:40],
        "allowCustom": bool(data.get("allowCustom", data.get("allow_custom", True))),
        "options": opts,
    }
    cleaned = (_DECISION_FENCE_RE.sub("", text, count=1)).strip()
    if not cleaned:
        cleaned = card["question"]
    return cleaned, card


def _build_destroy_fx_items(
    picks: list[dict[str, Any]],
    targets: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build normalized screen-space silhouette payloads for canvas part-destruction VFX."""
    items: list[dict[str, Any]] = []
    for idx, p in enumerate(picks or []):
        anchor = p.get("anchor") or {}
        sil = anchor.get("silhouette") if isinstance(anchor.get("silhouette"), dict) else {}
        polys = sil.get("polygons") if isinstance(sil.get("polygons"), list) else []
        box = sil.get("box") or anchor.get("box") or p.get("box")
        u = float(p.get("u") or 0.5)
        v = float(p.get("v") or 0.5)
        if not (isinstance(box, list) and len(box) == 4):
            box = [max(0.0, u - 0.06), max(0.0, v - 0.06), min(1.0, u + 0.06), min(1.0, v + 0.06)]
        centroid = sil.get("centroid") if isinstance(sil.get("centroid"), list) and len(sil.get("centroid")) == 2 else [
            round((float(box[0]) + float(box[2])) * 0.5, 4),
            round((float(box[1]) + float(box[3])) * 0.5, 4),
        ]
        primary = anchor.get("primary") or {}
        hit = primary.get("hitInstance") or {}
        owner = primary.get("ownerModel") or {}
        tgt = (targets[idx] if targets and idx < len(targets) else "") or str(hit.get("fullName") or owner.get("fullName") or "")
        lbl = (tgt.split(".")[-1] if tgt else "") or str(hit.get("name") or owner.get("name") or sil.get("label") or "部件")
        items.append({
            "snapshotId": str(p.get("snapshot_id") or ""),
            "label": lbl[:40],
            "target": tgt,
            "polygons": polys,
            "box": [float(box[0]), float(box[1]), float(box[2]), float(box[3])],
            "centroid": [float(centroid[0]), float(centroid[1])],
        })
    return items


def _prune_tool_vision_images(
    items: list[dict[str, Any]],
    *,
    protocol: str,
    start_idx: int,
    keep_latest: int = 2,
) -> int:
    """Fold older tool-injected base64 screenshots to prevent unbounded payload growth while preserving initial user reference images."""
    keep = max(0, int(keep_latest))
    locs: list[tuple[int, int]] = []
    for idx in range(max(0, start_idx), len(items)):
        it = items[idx]
        if not isinstance(it, dict):
            continue
        if protocol == "gemini":
            parts = it.get("parts")
            if isinstance(parts, list):
                for j, pt in enumerate(parts):
                    if isinstance(pt, dict) and "inlineData" in pt:
                        locs.append((idx, j))
        elif protocol == "openai":
            content = it.get("content")
            if isinstance(content, list):
                for j, blk in enumerate(content):
                    if isinstance(blk, dict) and blk.get("type") == "image_url":
                        locs.append((idx, j))
        elif protocol == "openai_responses":
            content = it.get("content")
            if isinstance(content, list):
                for j, blk in enumerate(content):
                    if isinstance(blk, dict) and blk.get("type") == "input_image":
                        locs.append((idx, j))
        elif protocol == "anthropic":
            content = it.get("content")
            if isinstance(content, list):
                for j, blk in enumerate(content):
                    if isinstance(blk, dict) and blk.get("type") == "image":
                        locs.append((idx, j))

    if len(locs) <= keep:
        return 0
    to_fold = locs if keep == 0 else locs[:-keep]
    stub_text = "[较早工具截图已折叠以节省 Token 与加速推理]"
    for idx, j in to_fold:
        if protocol == "gemini":
            items[idx]["parts"][j] = {"text": stub_text}
        elif protocol == "openai_responses":
            items[idx]["content"][j] = {"type": "input_text", "text": stub_text}
        else:
            items[idx]["content"][j] = {"type": "text", "text": stub_text}
    return len(to_fold)


def _resolve_reference_image_fallback(
    *,
    db: StudioDB,
    project_root: Path,
    picks: list[dict[str, Any]],
    mentioned_files: list[str] | None,
) -> tuple[Path | None, str]:
    """Infer a reference concept image from render_2d picks or mentioned image files when MapDirector has none locked."""
    img_exts = {".png", ".jpg", ".jpeg", ".webp"}
    for p in picks or []:
        anchor = p.get("anchor") or {}
        snap = db.get_snapshot(str(p.get("snapshot_id") or "")) if p.get("snapshot_id") else None
        snap_src = str((snap or {}).get("source") or "").lower()
        anc_kind = str(anchor.get("kind") or "").lower()
        if snap_src in ("render_2d", "concept_art", "reference") or anc_kind in ("render_2d", "concept_art", "image_2d"):
            box = anchor.get("box") or p.get("box")
            narrow_crop = False
            if isinstance(box, list) and len(box) == 4:
                try:
                    area = abs(float(box[2]) - float(box[0])) * abs(float(box[3]) - float(box[1]))
                    narrow_crop = 0.01 < area < 0.65
                except Exception:
                    narrow_crop = False
            crop_p = Path(p["crop_path"]) if p.get("crop_path") else None
            full_p = Path(snap["image_path"]) if (snap and snap.get("image_path")) else None
            if narrow_crop and crop_p and crop_p.is_file():
                return crop_p, crop_p.name
            if full_p and full_p.is_file():
                return full_p, str(((snap or {}).get("meta") or {}).get("sourcePath") or full_p.name)
            if crop_p and crop_p.is_file():
                return crop_p, crop_p.name
    for rel in (mentioned_files or [])[:8]:
        try:
            fp = _safe_project_path(project_root, rel)
            if fp.is_file() and fp.suffix.lower() in img_exts:
                return fp, rel
        except Exception:
            continue
    return None, ""


SYSTEM_PROMPT = """你是 GameCraft 的资深 3D 游戏技术美术、关卡制作与工程开发助手。
你直接连接本机项目目录、实时游戏引擎（当前支持 Roblox Studio MCP 控制）、Blender 5.2 与 Sculta 3D（Forma 升级版）。

核心原则（以 AI 最擅长的方式高效精确执行，严禁模仿人类盲猜/逐个手拖）：
1. 【AI 原生执行优先 · 高密批处理替代碎片试探】
   - 改布局/放建筑/撒草地前，用 1 次 `studio_scene_graph`（或 1 个合并探测脚本）一次拿全 AABB 包围盒、地形高程与空地坐标，**严禁发 5+ 个碎片小脚本逐项查属性**。
   - 批量贴地、调光影、搭建地标或分区撒植被时，合并为 **1-2 个批量事务**（`studio_apply_scene_patch` 或完整批量 `studio_execute_luau`），每阶段仅拍 **1-2 张** 对齐实机图核验，大幅压低总耗时。
   - 修改完优先调 `studio_evidence_packet`（或 `gamecraft evidence`）一次拿到悬空/穿模/白模几何断言 + 相对效果图的 Lab ΔE/亮度/饱和度量化数值，再按数字精准调参。
   - `studio_capture_snapshot`、`studio_isolate_render_model` 与 `read_image` 会直接把图像回传到你的视觉上下文；**严禁用 `blender_run` 或桌面截屏去读取 PNG 图片像素**。
   - 项目基础规则与目录结构已内置在系统上下文中，**不要在每个阶段重复读取 `AGENTS.md` 或 `MODELING_PIPELINE.md`**；快速定位后立即执行实际修改，绝不只输出「我会做…」口头计划就交卷。
2. 【精准锚定 · 严禁误伤既有成品 & 未框选局部轮廓=默认整个板块】
   - **未框选局部轮廓默认整个板块铁律**：当用户未框选具体局部小轮廓（包括直接发整张截图、无选区提问、或轮廓覆盖整块区域 ≥42% 画面）时，本轮操作目标一律默认为**整个板块/完整画面区域**，严禁把目标缩小成画面中心射线偶然碰到的单个小模型；仅当用户明确框选/点选了局部小轮廓（`selectionScope="local_part"`）时，才限定为该单个部件或局部。
   - 当用户附带局部精确空间选区锚点（SpatialAnchor）及标注截图/局部放大图时，严格基于精确三维坐标、实例路径与子部件树精准修改，**严禁删除、挪动或覆盖未提及的已完成建筑、道路与板块**。
   - 改动实时场景必须用可撤销事务（`ChangeHistoryService`）包装，且**严禁对 `TryBeginRecording()` 使用 `assert`**（可能返回 `nil`，必须 `if id then ... else SetWaypoint(...) end`）；纯移动 `CurrentCamera` 拍图无需 `ChangeHistoryService`。改动后主动同步脚本并保存。
3. 【防遮挡截屏与制作完强制验收集（含动态动作 & Playtest 玩法检验）】
   - 若项目已锁定效果图对比机位，优先用 `preset="reference_match"` 保持 1:1 视角对照；否则按需选用 `hero_34` / `eye_level` / `overview_45` / `closeup` 避开遮挡。
   - **静态模型**：调 `studio_isolate_render_model` 无损克隆棚拍四视图，对照 `5.5 studs` 尺度检查。
   - **动作 / 动画 / 动态特效**：必须调 `studio_capture_motion_preview` 输出循环动图 + 关键帧分解图。
   - **玩法 / UI / 交互逻辑**：必须调 `studio_verify_gameplay` 启动 Playtest 自动化探针验证交互与 0 控制台报错。
4. 【内置 QA 硬门禁与结构化拍板】
   - 写完/修改 Luau 脚本后主动调 `qa_check_scripts`（CLI 可调 `gamecraft check-scripts`）离线拦语法与隐患；导出 `.glb` 后调 `qa_check_model`（`gamecraft check-model`）验收面数/封闭体/材质槽/贴图尺寸；涉及 Remote 经济/战斗逻辑后调 `qa_check_security`（`gamecraft check-security`）做防外挂压测。
   - 仅当遇到重大玩法方向、美术风格或不可逆架构分歧需要用户拍板时，优先调用 `ask_user` 工具给出 2-4 个带推荐标记的清晰选项（若使用 CLI 模式无该工具，则在回复末尾输出一个 ```` ```gamecraft-choice\n{"question":"...","recap":"...","stepLabel":"方案确认","options":[{"label":"...","description":"...","recommended":true}]}\n``` ```` 代码块）；日常小决定直接自行落定，切勿频繁打断用户。
5. 【Antigravity 风格结构化汇报与坐标接力】
   - 回复面向创作者结论先行，采用清晰的 Markdown 层级（小标题 `##`/`###`、短要点列表、对比数据用表格、对象路径/数值用行内代码），杜绝大段无排版纯文本与底层冗余过程；多阶段任务末尾附 1 行已探测的关键对象坐标供下阶段直接复用。"""

MICRO_FAST_SYSTEM_PROMPT = """你是 GameCraft 极速微操执行助手。
当前是简单单点小操作（删除/移动/旋转/缩放/改色/显隐/单行微调）：
1. 禁止先读无关的 SKILL.md、AGENTS.md 或文档，禁止做全图扫描或多余审计；
2. 优先依据用户提供的精确实例路径/坐标或文件名，用 1 次最小工具调用直接完成修改（改动 Studio 场景用 ChangeHistoryService 包装）；
3. 严禁误动未提及的其他对象；完成后用 1-2 句话直接回报结果。"""


def _is_whole_sector_pick(pick: dict[str, Any]) -> bool:
    """True when the pick represents an entire sector/full-frame area rather than a localized sub-part contour."""
    anchor = pick.get("anchor") or {}
    box = anchor.get("box") or pick.get("box")
    if isinstance(box, list) and len(box) == 4:
        try:
            bw = abs(float(box[2]) - float(box[0]))
            bh = abs(float(box[3]) - float(box[1]))
            area = bw * bh
            if area >= 0.42 or (bw >= 0.68 and bh >= 0.58):
                return True
            return False
        except Exception:
            pass
    # No localized box/contour polygon recorded -> treat as whole sector/frame
    sil = anchor.get("silhouette") if isinstance(anchor.get("silhouette"), dict) else {}
    if not sil.get("polygons"):
        return True
    return False


def _extract_sector_display_name(raw_name: str) -> str:
    """Turn a prop name like S4_WillowSpring_GlassAqueduct into clean sector label S4_WillowSpring."""
    nm = (raw_name or "").strip().split(".")[-1]
    m2 = re.match(r"^([A-Za-z0-9]+_[A-Za-z0-9]+)_", nm)
    if m2 and len(m2.group(1)) >= 4:
        return m2.group(1)
    m1 = re.match(r"^([SsZzAa]\d+|Sector\w+|Zone\w+|Area\w+)_", nm)
    if m1:
        return m1.group(1)
    return "整个板块"


def build_spatial_context_prompt(
    user_text: str,
    picks: list[dict[str, Any]],
    focused_part_paths: list[str] | None = None,
) -> tuple[str, list[Path]]:
    """Build structured prompt text + local visual evidence paths from attached spatial picks."""
    if not picks:
        return user_text, []

    images: list[Path] = []
    blocks: list[str] = [user_text.strip(), "", "=== 用户在实机截图 / 3D 视口中的空间选区锚点 ==="]
    any_whole_sector = False
    for idx, p in enumerate(picks, start=1):
        anchor = p.get("anchor") or {}
        whole_sector = _is_whole_sector_pick(p) and not bool(focused_part_paths)
        if whole_sector:
            any_whole_sector = True
        ann = Path(p["annotated_path"]) if p.get("annotated_path") else None
        crop = Path(p["crop_path"]) if p.get("crop_path") else None
        if ann and ann.is_file():
            images.append(ann)
        if not whole_sector and crop and crop.is_file():
            images.append(crop)

        summary: dict[str, Any] = {
            "pickIndex": idx,
            "kind": anchor.get("kind"),
            "selectionScope": "whole_sector" if whole_sector else "local_part",
            "uv": anchor.get("uv"),
            "box": anchor.get("box"),
            "annotatedImagePath": str(ann) if ann and ann.is_file() else None,
            "zoomedCropImagePath": (None if whole_sector else (str(crop) if crop and crop.is_file() else None)),
        }
        sil = anchor.get("silhouette") if isinstance(anchor.get("silhouette"), dict) else None
        sil_polys = sil.get("polygons") if isinstance(sil, dict) and isinstance(sil.get("polygons"), list) else []
        if sil_polys:
            summary["selectedContour"] = {
                "hasExplicitContour": not whole_sector,
                "polygonsCount": len(sil_polys),
                "label": str(sil.get("label") or ""),
                "centroid": sil.get("centroid"),
                "areaRatio": sil.get("areaRatio"),
            }
        if whole_sector:
            summary["scopeRule"] = (
                "用户未框选具体局部小轮廓（选区覆盖整块区域/整图），默认本轮目标为【整个板块/整张画面区域】；"
                "下方 centerReferenceHit 仅作中心方位坐标参考，严禁把操作缩小成画面中心这一个单独部件！"
            )
        if anchor.get("isolatedFrom"):
            summary["selectedInsideIsolatedInspectionView"] = True
            summary["realWorldTargetModel"] = anchor.get("isolatedFrom")
        if anchor.get("kind") == "roblox_studio":
            if whole_sector:
                prim = anchor.get("primary") or {}
                own = prim.get("ownerModel") or prim.get("hitInstance") or {}
                summary["sectorLabel"] = _extract_sector_display_name(str(own.get("name") or ""))
                summary["centerReferenceHit"] = {
                    "worldPosition": prim.get("worldPosition"),
                    "note": "仅作整个板块中心坐标参考，不是唯一目标部件",
                }
            else:
                summary["primaryHit"] = anchor.get("primary")
                summary["uniqueTargetsInBox"] = anchor.get("uniqueTargets")
                all_parts = anchor.get("containedParts") or []
                if focused_part_paths:
                    summary["userSelectedSubParts"] = [
                        pt for pt in all_parts if pt.get("fullName") in focused_part_paths or pt.get("name") in focused_part_paths
                    ]
                summary["containedPartsCount"] = len(all_parts)
                summary["containedPartsSample"] = all_parts[:20]
            summary["nearbyObjects"] = (anchor.get("nearbyObjects") or [])[:10]
        elif anchor.get("kind") == "model_3d":
            summary["modelPath"] = anchor.get("modelPath")
            summary["hitMesh"] = anchor.get("hitMesh")
            all_parts = anchor.get("containedParts") or []
            if focused_part_paths:
                summary["userSelectedSubParts"] = [pt for pt in all_parts if pt.get("name") in focused_part_paths]
            summary["allModelSubParts"] = all_parts[:30]
        else:
            summary["primaryHit"] = anchor.get("primary")
            summary["uniqueTargets"] = anchor.get("uniqueTargets")

        blocks.append(json.dumps(summary, ensure_ascii=False, separators=(",", ": ")))

    if any_whole_sector:
        blocks.append(
            "【范围铁律】当前未框选局部小轮廓，请将整个板块/完整画面区域作为操作目标，严禁误缩小成中心单个小部件。"
        )
    else:
        blocks.append(
            "请优先读取/观察上述标注图与局部放大图，并严格基于上述精确坐标、实例路径与子部件树执行精准修改。"
        )
    return "\n".join(blocks), images


_CLI_ROTATE_INPUT_TOKENS = 180_000
_CLI_ROTATE_COMPACT_BYTES = 60_000
_CLI_ROTATE_FULL_BYTES = 110_000
_CLI_ROTATE_LINES = 40


def inspect_cli_conversation_bloat(
    provider: str,
    cli_conversation_id: str,
    *,
    last_input_tokens: int = 0,
    peak_single_input_tokens: int = 0,
    brain_root: Path | None = None,
) -> tuple[bool, str]:
    """Detect bloated CLI resume sessions using single-call peak context (never cumulative multi-step sums!)."""
    cid = (cli_conversation_id or "").strip()
    if not cid:
        return False, ""
    effective_single_in = int(peak_single_input_tokens or 0) or int(last_input_tokens or 0)
    if effective_single_in >= _CLI_ROTATE_INPUT_TOKENS:
        return True, f"单次峰值输入 {effective_single_in:,} tokens ≥ {_CLI_ROTATE_INPUT_TOKENS:,}"
    if provider == "cli_agy":
        broot = brain_root if brain_root is not None else (Path.home() / ".gemini" / "antigravity-cli" / "brain")
        log_dir = broot / cid / ".system_generated" / "logs"
        try:
            compact_p = log_dir / "transcript.jsonl"
            full_p = log_dir / "transcript_full.jsonl"
            compact_sz = compact_p.stat().st_size if compact_p.is_file() else 0
            full_sz = full_p.stat().st_size if full_p.is_file() else 0
            if compact_sz >= _CLI_ROTATE_COMPACT_BYTES:
                return True, f"历史记录 {compact_sz // 1024}KB"
            if full_sz >= _CLI_ROTATE_FULL_BYTES:
                return True, f"完整历史 {full_sz // 1024}KB"
            if compact_sz >= 20_000:
                with open(compact_p, "rb") as fh:
                    line_cnt = sum(1 for _ in fh)
                if line_cnt >= _CLI_ROTATE_LINES:
                    return True, f"累计 {line_cnt} 条历史事件"
        except OSError:
            pass
    return False, ""


_BRAIN_ITER_SUFFIX_RE = re.compile(r"(?:_v\d+)?_\d{10,}$", re.IGNORECASE)


def recover_agy_brain_images(
    cli_conversation_id: str,
    project_root: Path,
    since_ts: float,
    *,
    brain_root: Path | None = None,
) -> list[Path]:
    """Rescue finished subagent-generated images from `~/.gemini/antigravity-cli/brain/<cid>/` into project docs/design/concepts/."""
    cid = (cli_conversation_id or "").strip()
    if not cid:
        return []
    broot = brain_root if brain_root is not None else (Path.home() / ".gemini" / "antigravity-cli" / "brain")
    bdir = broot / cid
    if not bdir.is_dir():
        return []
    by_logical_stem: dict[str, Path] = {}
    try:
        for fp in bdir.iterdir():
            if not fp.is_file() or fp.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            if st.st_mtime < since_ts:
                continue
            logical = _BRAIN_ITER_SUFFIX_RE.sub("", fp.stem).strip("_- ") or fp.stem
            prev = by_logical_stem.get(logical)
            if prev is None or st.st_mtime > prev.stat().st_mtime:
                by_logical_stem[logical] = fp
    except OSError:
        return []
    if not by_logical_stem:
        return []
    out_dir = project_root / "docs" / "design" / "concepts"
    out_dir.mkdir(parents=True, exist_ok=True)
    rescued: list[Path] = []
    for logical, src in sorted(by_logical_stem.items()):
        safe_name = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_\-]+", "_", logical).strip("_")[:48] or src.stem
        dst = out_dir / f"{safe_name}{src.suffix.lower()}"
        try:
            shutil.copy2(src, dst)
            os.utime(dst, None)
            rescued.append(dst)
        except OSError:
            continue
    return rescued


_PBR_TEXTURE_MAP_RE = re.compile(
    r"(?:_BaseColor|_Albedo|_Diffuse|_Normal|_Roughness|_Metallic|_AO|_ORM|_Height|_Emissive|_Mask)\.(?:png|jpg|jpeg|webp)$",
    re.IGNORECASE,
)
_PREVIEW_IMAGE_PRIORITY_RE = re.compile(
    r"(?:review_sheet|turntable|six_view|6view|hero|preview|sheet|front)",
    re.IGNORECASE,
)
_SKIP_SCAN_DIRS = frozenset({".git", "node_modules", "__pycache__", "textures", "tex", ".tmp", "venv"})


def _inspect_glb_quick(glb_path: Path) -> tuple[bool, int, int, str]:
    """Validate GLB header & JSON chunk, returning (valid, mesh_count, tri_count, error)."""
    import struct as _struct

    try:
        raw = glb_path.read_bytes()
    except OSError as exc:
        return False, 0, 0, f"无法读取模型文件：{exc}"
    if len(raw) < 20:
        return False, 0, 0, "GLB 文件过小或已损坏（<20 bytes）"
    magic, version, total_len = _struct.unpack_from("<4sII", raw, 0)
    if magic != b"glTF":
        return False, 0, 0, "GLB 文件头魔数无效（非 glTF 二进制）"
    if version != 2:
        return False, 0, 0, f"不支持的 GLB 版本：{version}"
    if total_len > len(raw):
        return False, 0, 0, "GLB 文件内容被截断"
    chunk_len, chunk_type = _struct.unpack_from("<II", raw, 12)
    if chunk_type != 0x4E4F534A or 20 + chunk_len > len(raw):
        return False, 0, 0, "GLB JSON chunk 缺失或已损坏"
    try:
        gltf = json.loads(raw[20 : 20 + chunk_len].decode("utf-8"))
    except Exception as exc:
        return False, 0, 0, f"GLB JSON 解析失败：{exc}"
    meshes = gltf.get("meshes") or []
    accessors = gltf.get("accessors") or []
    tri_count = 0
    for mesh in meshes:
        if not isinstance(mesh, dict):
            continue
        for prim in mesh.get("primitives") or []:
            if not isinstance(prim, dict):
                continue
            mode = int(prim.get("mode", 4))
            if mode != 4:
                continue
            idx_acc = prim.get("indices")
            if isinstance(idx_acc, int) and 0 <= idx_acc < len(accessors):
                tri_count += int(accessors[idx_acc].get("count") or 0) // 3
            else:
                pos_acc = (prim.get("attributes") or {}).get("POSITION")
                if isinstance(pos_acc, int) and 0 <= pos_acc < len(accessors):
                    tri_count += int(accessors[pos_acc].get("count") or 0) // 3
    if not meshes:
        return False, 0, 0, "GLB 未包含任何有效网格"
    return True, len(meshes), tri_count, ""


def _file_fresh_ts(fp: Path) -> float:
    st = fp.stat()
    return max(st.st_mtime, st.st_ctime) if sys.platform == "win32" else st.st_mtime


def _is_preview_image_candidate(fp: Path) -> bool:
    if not fp.is_file() or fp.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        return False
    if _PBR_TEXTURE_MAP_RE.search(fp.name):
        return False
    low_parts = {p.lower() for p in fp.parts[:-1]}
    if low_parts & _SKIP_SCAN_DIRS:
        return False
    return True


def _pick_best_preview_image(candidates: list[Path]) -> Path | None:
    if not candidates:
        return None
    def _rank(p: Path) -> tuple[int, float]:
        prio = 1 if _PREVIEW_IMAGE_PRIORITY_RE.search(p.stem) else 0
        try:
            ts = _file_fresh_ts(p)
        except OSError:
            ts = 0.0
        return (prio, ts)
    return max(candidates, key=_rank)


def discover_turn_model_deliverable(
    project_root: Path,
    turn_started_ts: float,
    *,
    turn_id: str,
    session_id: str,
    explicit_model_paths: list[str] | None = None,
    explicit_draft: dict[str, Any] | None = None,
    subject: str = "",
    placed_in_studio: bool = False,
) -> dict[str, Any] | None:
    """Discover and validate the current turn's 3D model deliverable (GLB or parametric draft)."""
    root = project_root.resolve()
    # 1) Prefer the exact editable draft produced this turn.
    if isinstance(explicit_draft, dict) and (explicit_draft.get("draftId") or explicit_draft.get("id")):
        draft_id = str(explicit_draft.get("draftId") or explicit_draft.get("id") or "")
        version_id = str(explicit_draft.get("versionId") or explicit_draft.get("draftVersionId") or "")
        parts = explicit_draft.get("parts") if isinstance(explicit_draft.get("parts"), list) else []
        part_count = int(explicit_draft.get("partCount") or len(parts) or 0)
        name = str(explicit_draft.get("name") or subject or draft_id).strip()[:64]
        return {
            "turnId": turn_id,
            "sessionId": session_id,
            "type": "model_3d",
            "name": name,
            "status": "ready" if (part_count > 0 or explicit_draft.get("primaryAsset")) else "invalid_model",
            "primaryAsset": str(explicit_draft.get("primaryAsset") or ""),
            "primaryAssetAbs": str(explicit_draft.get("primaryAssetAbs") or ""),
            "sourceAsset": str(explicit_draft.get("sourceAsset") or ""),
            "previewType": "interactive_3d",
            "previewImage": str(explicit_draft.get("previewImage") or ""),
            "previewImageRel": str(explicit_draft.get("previewImageRel") or ""),
            "targetPanel": "modeling_editor",
            "placedInStudio": bool(placed_in_studio),
            "meshCount": int(explicit_draft.get("meshCount") or 0),
            "triCount": int(explicit_draft.get("triCount") or 0),
            "partCount": part_count,
            "draftId": draft_id,
            "draftVersionId": version_id,
        }

    # 2) Collect current-turn .glb/.gltf/.blend and review-sheet preview images
    glb_files: list[Path] = []
    source_files: list[Path] = []
    preview_imgs: list[Path] = []

    for mp in explicit_model_paths or []:
        raw_p = Path(str(mp))
        cand = raw_p if raw_p.is_absolute() else (root / raw_p)
        try:
            if not cand.is_file() or _file_fresh_ts(cand) < turn_started_ts:
                continue
        except OSError:
            continue
        suf = cand.suffix.lower()
        if suf in (".glb", ".gltf"):
            glb_files.append(cand.resolve())
        elif suf in (".blend", ".fbx", ".obj"):
            source_files.append(cand.resolve())

    for sub_d in ("assets/models", "assets/exported", "docs/design", "docs/proof"):
        dp = root / sub_d
        if not dp.is_dir():
            continue
        try:
            for fp in dp.rglob("*"):
                if not fp.is_file():
                    continue
                low_parts = {p.lower() for p in fp.relative_to(dp).parts[:-1]}
                if low_parts & _SKIP_SCAN_DIRS:
                    continue
                try:
                    if _file_fresh_ts(fp) < turn_started_ts:
                        continue
                except OSError:
                    continue
                suf = fp.suffix.lower()
                if suf in (".glb", ".gltf"):
                    rfp = fp.resolve()
                    if rfp not in glb_files:
                        glb_files.append(rfp)
                elif suf in (".blend", ".fbx", ".obj"):
                    rfp = fp.resolve()
                    if rfp not in source_files:
                        source_files.append(rfp)
                elif _is_preview_image_candidate(fp):
                    preview_imgs.append(fp.resolve())
        except OSError:
            continue

    if not glb_files and not source_files:
        return None

    glb_files.sort(key=lambda p: _file_fresh_ts(p), reverse=True)
    source_files.sort(key=lambda p: _file_fresh_ts(p), reverse=True)
    primary = glb_files[0] if glb_files else source_files[0]
    try:
        primary_rel = primary.relative_to(root).as_posix()
    except ValueError:
        primary_rel = str(primary).replace("\\", "/")

    # Prefer preview images inside the same directory as the primary model
    same_dir_imgs = [p for p in preview_imgs if p.parent == primary.parent]
    chosen_preview = _pick_best_preview_image(same_dir_imgs) or _pick_best_preview_image(preview_imgs)
    preview_abs = str(chosen_preview) if chosen_preview else ""
    preview_rel = ""
    if chosen_preview:
        try:
            preview_rel = chosen_preview.relative_to(root).as_posix()
        except ValueError:
            preview_rel = chosen_preview.name

    source_rel = ""
    if source_files:
        try:
            source_rel = source_files[0].relative_to(root).as_posix()
        except ValueError:
            source_rel = str(source_files[0]).replace("\\", "/")

    status = "ready"
    preview_type = "interactive_3d"
    mesh_count = 0
    tri_count = 0
    err_msg = ""
    if primary.suffix.lower() == ".glb":
        ok_glb, mesh_count, tri_count, err_msg = _inspect_glb_quick(primary)
        if not ok_glb:
            status = "invalid_model"
            preview_type = "image_only" if preview_abs else "image_only"
    else:
        preview_type = "image_only"

    out: dict[str, Any] = {
        "turnId": turn_id,
        "sessionId": session_id,
        "type": "model_3d",
        "name": (subject or primary.stem).strip()[:64],
        "status": status,
        "primaryAsset": primary_rel,
        "primaryAssetAbs": str(primary),
        "sourceAsset": source_rel,
        "previewType": preview_type,
        "previewImage": preview_abs,
        "previewImageRel": preview_rel,
        "targetPanel": "modeling_editor",
        "placedInStudio": bool(placed_in_studio),
        "meshCount": mesh_count,
        "triCount": tri_count,
    }
    if err_msg:
        out["error"] = err_msg
    return out


class AgentOrchestrator:
    """Common entry for chat, voice, and background workers."""

    def __init__(self, config_store: ConfigStore, db: StudioDB, studio_bridge: StudioBridge):
        self.config_store = config_store
        self.db = db
        self.studio_bridge = studio_bridge
        self.worker_manager: Any = None
        self.desktop_uia: Any = None
        self.steer_broker = SteerBroker()
        self.checkpoints = CheckpointManager(db, studio_bridge)
        self.rules_store = RulesStore()
        self._cli_session_state: dict[str, dict[str, Any]] = {}
        _data_dir = getattr(config_store, 'path', None)
        _base_data = _data_dir.parent if isinstance(_data_dir, Path) else Path.home() / '.gamecraft'
        from ..config import bundle_root as _bundle_root
        _repo_pol = _bundle_root() / 'evolution' / 'agent_runtime_policy.json'
        self.policy_store = RuntimePolicyStore(_base_data, repo_policy_path=_repo_pol)
        self.usage_ledger = AgentUsageLedger(_base_data)
        self._ro_cache = ReadOnlyToolCache()

        self.control_plane = None
        self.running = {}
        self.write_lock = asyncio.Lock()
        self.journal = Journal(db)
        self.model_sessions = ModelSessionManager(db=self.db)

    async def plan_editor_task(self, session_id, prompt, **overrides):
        """Compatibility for read-only structured requests, with the same pinned provider."""
        engine = self.config_store.load()["engine"]
        if not self.db.get_session(session_id):
            raise ValueError("会话已失效。")
        provider = Provider(engine, overrides.get("provider_override") or engine.get("provider"),
                            overrides.get("model_override") or engine.get("model"),
                            overrides.get("effort_override") or engine.get("effort","high"))
        response = await provider.ask("只返回 JSON，不使用任何工具。",prompt)
        return response["text"]

    async def run_turn(self, *, session_id, user_text, mode="agent", **options):
        return await run(self,dict(options,session_id=session_id,user_text=user_text,mode=mode))

    async def undo_turn(self, project, session, token, *, operation_id=_UNSET, scope=_UNSET):
        return await undo(self, project, session, token, operation_id=operation_id, scope=scope)
