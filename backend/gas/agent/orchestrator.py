"""Main Agent Orchestrator with Dual-Speed Workflow, spatial anchoring, gates, critic, steering & memory."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Awaitable, Callable

from ..config import ConfigStore
from ..db import StudioDB
from ..engines.cc_switch import resolve_cc_switch_provider
from ..engines.spatial_studio import capture_studio_spatial_snapshot, isolate_render_studio_model
from ..engines.studio_bridge import StudioBridge
from .knowledge import build_experience_injection
from .models import (
    AnthropicAPIAdapter,
    GeminiAPIAdapter,
    OpenAICompatAdapter,
    OpenAIResponsesAdapter,
    build_anthropic_user_content,
    build_gemini_user_parts,
    build_openai_user_content,
    build_responses_user_content,
    decompose_snapshot_with_vlm,
    extract_responses_output,
    parse_gemini_response,
    run_local_cli_turn,
)
from .tools import TOOL_SCHEMAS, LocalToolExecutor, _safe_project_path
from .feature_builder import (
    archive_step_proof,
    build_steps_to_workflow_stages,
    builds_stats,
    get_resumable_steps,
    load_builds,
    update_build_step,
    upsert_feature_plan,
)
from .workflow import (
    CheckpointManager,
    SteerBroker,
    _NEEDS_USER_RE,
    build_session_memory_prompt,
    build_stage_plan,
    detect_cli_mutations,
    evaluate_hard_finish_gate,
    get_workflow_config,
    infer_verification_contract,
    resolve_execution_speed,
    run_independent_visual_critic,
    update_session_facts_and_compact,
)

ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]


SYSTEM_PROMPT = """你是 造梦工坊（Dreamcraft Studio）的资深 3D 游戏技术美术、关卡制作与工程开发助手。
你直接连接本机项目目录、实时游戏引擎（当前支持 Roblox Studio MCP 控制）、Blender 5.2 与 Sculta 3D（Forma 升级版）。

核心原则（以 AI 最擅长的方式高效精确执行，严禁模仿人类盲猜/逐个手拖）：
1. 【AI 原生执行优先 · 数学与批量事务替代手猜】
   - 改布局/放建筑/撒草地前，优先调 `studio_scene_graph`（或 `dreamcraft scene-graph`）读取精确 AABB 包围盒、7×7 地形高度坡度与无碰撞空地 `openZones`，绝不靠肉眼猜坐标。
   - 批量贴地、调光影、克隆落位或分区撒植被时，优先调 `studio_apply_scene_patch`（或 `dreamcraft scene-patch`）一次声明式原子事务完成（自动射线贴地、自动避让既有成品建筑、泊松均匀散布、失败整批回滚）。
   - 修改完优先调 `studio_evidence_packet`（或 `dreamcraft evidence`）一次拿到悬空/穿模/白模几何断言 + 相对效果图的 Lab ΔE/亮度/饱和度量化数值，再按数字精准调参。
2. 【精准锚定 · 严禁误伤既有成品】
   - 当用户附带「精确空间选区锚点（SpatialAnchor）」及标注截图/局部放大图时，严格基于精确三维坐标、实例路径与子部件树精准修改，**严禁删除、挪动或覆盖未提及的已完成建筑、道路与板块**。
   - 改动实时场景必须用可撤销事务（`ChangeHistoryService`）包装，改动后主动同步脚本并保存。
3. 【防遮挡截屏与制作完强制验收集（含动态动作 & Playtest 玩法检验）】
   - 若项目已锁定效果图对比机位，优先用 `preset="reference_match"` 保持 1:1 视角对照；否则按需选用 `hero_34` / `eye_level` / `overview_45` / `closeup` 避开遮挡。
   - **静态模型**：调 `studio_isolate_render_model` 无损克隆棚拍四视图，对照 `5.5 studs` 尺度检查。
   - **动作 / 动画 / 动态特效**：必须调 `studio_capture_motion_preview` 输出循环动图 + 关键帧分解图。
   - **玩法 / UI / 交互逻辑**：必须调 `studio_verify_gameplay` 启动 Playtest 自动化探针验证交互与 0 控制台报错。
4. 【简洁结果汇报】
   - 回复面向创作者直奔重点：改了哪里、验收结果如何、是否可直接进入下一步；不堆砌冗长底层过程。"""


def build_spatial_context_prompt(
    user_text: str,
    picks: list[dict[str, Any]],
    focused_part_paths: list[str] | None = None,
) -> tuple[str, list[Path]]:
    """Build structured prompt text + local visual evidence paths from attached spatial picks."""
    if not picks:
        return user_text, []

    images: list[Path] = []
    blocks: list[str] = [user_text.strip(), "", "=== 用户在实机截图 / 3D 视口中精确点选的目标锚点 ==="]
    for idx, p in enumerate(picks, start=1):
        anchor = p.get("anchor") or {}
        ann = Path(p["annotated_path"]) if p.get("annotated_path") else None
        crop = Path(p["crop_path"]) if p.get("crop_path") else None
        if ann and ann.is_file():
            images.append(ann)
        if crop and crop.is_file():
            images.append(crop)

        summary: dict[str, Any] = {
            "pickIndex": idx,
            "kind": anchor.get("kind"),
            "uv": anchor.get("uv"),
            "box": anchor.get("box"),
            "annotatedImagePath": str(ann) if ann and ann.is_file() else None,
            "zoomedCropImagePath": str(crop) if crop and crop.is_file() else None,
        }
        if anchor.get("isolatedFrom"):
            summary["selectedInsideIsolatedInspectionView"] = True
            summary["realWorldTargetModel"] = anchor.get("isolatedFrom")
        if anchor.get("kind") == "roblox_studio":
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

        blocks.append(json.dumps(summary, ensure_ascii=False, indent=2))

    blocks.append(
        "请优先读取/观察上述标注图与局部放大图，并严格基于上述精确坐标、实例路径与子部件树执行精准修改。"
    )
    return "\n".join(blocks), images


class AgentOrchestrator:
    """Runs chat turns in Dual-Speed workflow (Fast / Autopilot) with hard gates, checkpoints, critic & steering."""

    def __init__(self, config_store: ConfigStore, db: StudioDB, studio_bridge: StudioBridge):
        self.config_store = config_store
        self.db = db
        self.studio_bridge = studio_bridge
        self.worker_manager: Any = None
        self.desktop_uia: Any = None
        self.steer_broker = SteerBroker()
        self.checkpoints = CheckpointManager(db, studio_bridge)

    async def _drain_live_steers(self, session_id: str, emit: ProgressCallback) -> list[dict[str, Any]]:
        notes = self.steer_broker.drain(session_id)
        if not notes:
            return []
        for n in notes:
            self.db.add_message(session_id, "user", f"[实时插话] {n['text']}")
        await emit({"type": "steer_applied", "notes": notes})
        return notes

    async def _invoke_provider(
        self,
        *,
        provider: str,
        model_name: str,
        effort: str,
        mode: str,
        session_id: str,
        project_root: Path,
        engine_cfg: dict[str, Any],
        history: list[dict[str, Any]],
        prompt_text: str,
        attached_images: list[Path],
        executor: LocalToolExecutor,
        tool_events: list[dict[str, Any]],
        system_prompt: str,
        emit: ProgressCallback,
    ) -> str:
        """Unified provider execution supporting CLI and all 4 native API protocols."""
        session = self.db.get_session(session_id) or {}
        if provider in ("cli_agy", "cli_codex", "cli_claude"):
            cli_bridge_guide = (
                "=== 造梦工坊 AI 原生控制 CLI（优先使用结构化/批量原语，绝不盲猜） ===\n"
                "- 导出场景空间图谱(AABB+地形高程+空地)：`dreamcraft scene-graph --radius 280`\n"
                "- 声明式批量贴地/避让/泊松植被/调光事务：`dreamcraft scene-patch --spec @patch.json`\n"
                "- 一次性几何断言+色板ΔE证据包：`dreamcraft evidence`\n"
                "- 抓防遮挡实机图：`dreamcraft capture --preset reference_match|hero_34|eye_level|overview_45`\n"
                "- 单模型隔离四视图：`dreamcraft isolate --target Workspace.xxx` 或 `--query 名称`\n"
                "- 模型动态动作 8 帧动图：`dreamcraft motion --target Workspace.xxx --frames 8`（运行态加 `--playtest`）\n"
                "- 玩法 Playtest 实机验收+零报错检查：`dreamcraft verify-gameplay --goal \"...\"`\n"
                "- 功能构建清单同步：`dreamcraft build list|next|plan --goal \"...\"|step <id> --status in_progress|done --note \"...\"`\n"
                "- 并行分派专家 Worker：`dreamcraft worker spawn --role modeling|scripting|map|qa --prompt \"...\"`"
            )
            cli_prompt = (
                f"{system_prompt}\n\n{cli_bridge_guide}\n\n当前项目目录：`{project_root}`\n\n{prompt_text}"
            )
            res = await run_local_cli_turn(
                provider,
                cli_prompt,
                project_root,
                engine_cfg=engine_cfg,
                model=model_name,
                effort=effort,
                mode=mode,
                attached_images=attached_images,
                cli_conversation_id=session.get("cli_conversation_id") or "",
                emit=emit,
            )
            if res.get("cli_conversation_id") and res.get("ok"):
                self.db.update_session(session_id, cli_conversation_id=res["cli_conversation_id"])
            for te in res.get("tool_events") or []:
                tool_events.append(te)
            dur = res.get("duration_sec")
            usage = res.get("usage") or {}
            tok_total = usage.get("total_tokens") or ((usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0))
            meta_bits = [b for b in (f"{dur}s" if dur else "", f"{tok_total:,} tok" if tok_total else "") if b]
            tool_events.append(
                {
                    "tool": f"{provider}:{model_name or 'default'}",
                    "ok": res["ok"],
                    "summary": " · ".join(meta_bits) if meta_bits else "CLI 执行完成",
                }
            )
            return str(res.get("text") or "")

        read_only = mode in ("plan", "ask")
        if provider == "gemini_api":
            return await self._run_gemini_loop(
                api_keys=engine_cfg.get("geminiApiKeys") or [],
                model=model_name or engine_cfg.get("geminiModel") or "gemini-2.5-pro",
                base_url=engine_cfg.get("geminiBaseUrl") or "https://generativelanguage.googleapis.com",
                history=history,
                enriched_prompt=prompt_text,
                attached_images=attached_images,
                executor=executor,
                tool_events=tool_events,
                emit=emit,
                read_only=read_only,
                system_prompt=system_prompt,
                session_id=session_id,
            )
        if provider == "openai_compat":
            return await self._run_openai_loop(
                api_key=engine_cfg.get("openaiApiKey") or "",
                base_url=engine_cfg.get("openaiBaseUrl") or "https://api.openai.com/v1",
                model=model_name or engine_cfg.get("openaiModel") or "gpt-4.1",
                history=history,
                enriched_prompt=prompt_text,
                attached_images=attached_images,
                executor=executor,
                tool_events=tool_events,
                emit=emit,
                read_only=read_only,
                system_prompt=system_prompt,
                session_id=session_id,
            )
        if provider.startswith("ccswitch:"):
            ccp = resolve_cc_switch_provider(provider, str(engine_cfg.get("ccSwitchDbPath") or ""))
            if not ccp:
                raise ValueError(f"未在 CC Switch 数据库中找到该通道（{provider}），请在设置中刷新 CC Switch 同步。")
            proto = str(ccp.get("protocol") or "openai").lower()
            chosen_model = model_name or ((ccp.get("models") or [""])[0])
            if proto == "anthropic":
                return await self._run_anthropic_loop(
                    api_key=str(ccp.get("apiKey") or ""),
                    base_url=str(ccp.get("baseUrl") or "https://api.anthropic.com"),
                    model=chosen_model or "claude-opus-5-5",
                    history=history,
                    enriched_prompt=prompt_text,
                    attached_images=attached_images,
                    executor=executor,
                    tool_events=tool_events,
                    emit=emit,
                    read_only=read_only,
                    system_prompt=system_prompt,
                    session_id=session_id,
                )
            if proto == "gemini":
                return await self._run_gemini_loop(
                    api_keys=[str(ccp.get("apiKey") or "")],
                    model=chosen_model or "gemini-2.5-pro",
                    base_url=str(ccp.get("baseUrl") or "https://generativelanguage.googleapis.com"),
                    history=history,
                    enriched_prompt=prompt_text,
                    attached_images=attached_images,
                    executor=executor,
                    tool_events=tool_events,
                    emit=emit,
                    read_only=read_only,
                    system_prompt=system_prompt,
                    session_id=session_id,
                )
            if proto == "openai_responses":
                return await self._run_openai_responses_loop(
                    api_key=str(ccp.get("apiKey") or ""),
                    base_url=str(ccp.get("baseUrl") or "https://api.openai.com/v1"),
                    model=chosen_model or "gpt-4.1",
                    history=history,
                    enriched_prompt=prompt_text,
                    attached_images=attached_images,
                    executor=executor,
                    tool_events=tool_events,
                    emit=emit,
                    read_only=read_only,
                    system_prompt=system_prompt,
                    session_id=session_id,
                )
            return await self._run_openai_loop(
                api_key=str(ccp.get("apiKey") or ""),
                base_url=str(ccp.get("baseUrl") or "https://api.openai.com/v1"),
                model=chosen_model or "gpt-4.1",
                history=history,
                enriched_prompt=prompt_text,
                attached_images=attached_images,
                executor=executor,
                tool_events=tool_events,
                emit=emit,
                read_only=read_only,
                system_prompt=system_prompt,
                session_id=session_id,
            )
        if provider.startswith("custom:"):
            cid = provider.split(":", 1)[1]
            cp = next((p for p in (engine_cfg.get("customProviders") or []) if p.get("id") == cid), None)
            if not cp:
                raise ValueError(f"未找到自定义模型提供商：{cid}，请在设置中检查配置。")
            proto = str(cp.get("protocol") or "openai").lower()
            chosen_model = model_name or ((cp.get("models") or [""])[0])
            if proto == "anthropic":
                return await self._run_anthropic_loop(
                    api_key=str(cp.get("apiKey") or ""),
                    base_url=str(cp.get("baseUrl") or "https://api.anthropic.com"),
                    model=chosen_model or "claude-sonnet-4-5",
                    history=history,
                    enriched_prompt=prompt_text,
                    attached_images=attached_images,
                    executor=executor,
                    tool_events=tool_events,
                    emit=emit,
                    read_only=read_only,
                    system_prompt=system_prompt,
                    session_id=session_id,
                )
            if proto == "gemini":
                keys = [k.strip() for k in str(cp.get("apiKey") or "").replace("\n", ",").split(",") if k.strip()]
                return await self._run_gemini_loop(
                    api_keys=keys,
                    model=chosen_model or "gemini-2.5-pro",
                    base_url=str(cp.get("baseUrl") or "https://generativelanguage.googleapis.com"),
                    history=history,
                    enriched_prompt=prompt_text,
                    attached_images=attached_images,
                    executor=executor,
                    tool_events=tool_events,
                    emit=emit,
                    read_only=read_only,
                    system_prompt=system_prompt,
                    session_id=session_id,
                )
            if proto == "openai_responses":
                return await self._run_openai_responses_loop(
                    api_key=str(cp.get("apiKey") or ""),
                    base_url=str(cp.get("baseUrl") or "https://api.openai.com/v1"),
                    model=chosen_model or "gpt-4.1",
                    history=history,
                    enriched_prompt=prompt_text,
                    attached_images=attached_images,
                    executor=executor,
                    tool_events=tool_events,
                    emit=emit,
                    read_only=read_only,
                    system_prompt=system_prompt,
                    session_id=session_id,
                )
            return await self._run_openai_loop(
                api_key=str(cp.get("apiKey") or ""),
                base_url=str(cp.get("baseUrl") or "https://api.openai.com/v1"),
                model=chosen_model or "gpt-4.1",
                history=history,
                enriched_prompt=prompt_text,
                attached_images=attached_images,
                executor=executor,
                tool_events=tool_events,
                emit=emit,
                read_only=read_only,
                system_prompt=system_prompt,
                session_id=session_id,
            )
        raise ValueError(f"Unsupported provider: {provider}")

    def _persist_executor_snapshot(
        self,
        *,
        executor: LocalToolExecutor,
        project_id: str,
        session_id: str,
        parent_snap_id: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Persist latest visual/motion/gameplay/isolation evidence from executor into DB."""
        if executor.latest_isolation_result is not None:
            iso = executor.latest_isolation_result
            for vp in iso["view_payloads"]:
                if not self.db.get_snapshot(vp["snapshot_id"]):
                    self.db.create_snapshot(
                        snapshot_id=vp["snapshot_id"],
                        project_id=project_id,
                        session_id=session_id,
                        source="isolated_model",
                        title=vp["title"],
                        image_path=vp["image_path"],
                        meta=vp["meta"],
                        regions=vp["regions"],
                        parent_snapshot_id=parent_snap_id,
                    )
            sp = iso["sheet_payload"]
            saved = self.db.get_snapshot(sp["snapshot_id"]) or self.db.create_snapshot(
                snapshot_id=sp["snapshot_id"],
                project_id=project_id,
                session_id=session_id,
                source="isolated_model",
                title=sp["title"],
                image_path=sp["image_path"],
                meta=sp["meta"],
                regions=sp["regions"],
                parent_snapshot_id=parent_snap_id,
            )
            return saved["id"], saved

        if executor.latest_gameplay_result is not None:
            gp = executor.latest_gameplay_result
            sp = gp["sheet_payload"]
            if not self.db.get_snapshot(sp["snapshot_id"]):
                self.db.create_snapshot(
                    snapshot_id=sp["snapshot_id"],
                    project_id=project_id,
                    session_id=session_id,
                    source="gameplay_verify",
                    title=sp["title"],
                    image_path=sp["image_path"],
                    meta=sp["meta"],
                    regions=sp["regions"],
                    parent_snapshot_id=parent_snap_id,
                )
            ap = gp["anim_payload"]
            saved = self.db.get_snapshot(ap["snapshot_id"]) or self.db.create_snapshot(
                snapshot_id=ap["snapshot_id"],
                project_id=project_id,
                session_id=session_id,
                source="gameplay_verify",
                title=ap["title"],
                image_path=ap["image_path"],
                meta=ap["meta"],
                regions=ap["regions"],
                parent_snapshot_id=sp["snapshot_id"],
            )
            return saved["id"], saved

        if executor.latest_motion_result is not None:
            mot = executor.latest_motion_result
            sp = mot["sheet_payload"]
            if not self.db.get_snapshot(sp["snapshot_id"]):
                self.db.create_snapshot(
                    snapshot_id=sp["snapshot_id"],
                    project_id=project_id,
                    session_id=session_id,
                    source="motion_preview",
                    title=sp["title"],
                    image_path=sp["image_path"],
                    meta=sp["meta"],
                    regions=sp["regions"],
                    parent_snapshot_id=parent_snap_id,
                )
            ap = mot["anim_payload"]
            saved = self.db.get_snapshot(ap["snapshot_id"]) or self.db.create_snapshot(
                snapshot_id=ap["snapshot_id"],
                project_id=project_id,
                session_id=session_id,
                source="motion_preview",
                title=ap["title"],
                image_path=ap["image_path"],
                meta=ap["meta"],
                regions=ap["regions"],
                parent_snapshot_id=sp["snapshot_id"],
            )
            return saved["id"], saved

        if executor.latest_snapshot_payload is not None:
            payload = executor.latest_snapshot_payload
            saved = self.db.get_snapshot(payload["snapshot_id"]) or self.db.create_snapshot(
                snapshot_id=payload["snapshot_id"],
                project_id=project_id,
                session_id=session_id,
                source="roblox_studio",
                title=payload["title"],
                image_path=payload["image_path"],
                meta=payload["meta"],
                regions=payload["regions"],
                parent_snapshot_id=parent_snap_id,
            )
            return saved["id"], saved

        return "", None

    def _latest_visual_image_path(self, executor: LocalToolExecutor) -> Path | None:
        if executor.latest_isolation_result is not None:
            p = Path(executor.latest_isolation_result["sheet_payload"]["image_path"])
            if p.is_file():
                return p
        if executor.latest_gameplay_result is not None:
            p = Path(executor.latest_gameplay_result["sheet_payload"]["image_path"])
            if p.is_file():
                return p
        if executor.latest_motion_result is not None:
            p = Path(executor.latest_motion_result["sheet_payload"]["image_path"])
            if p.is_file():
                return p
        if executor.latest_snapshot_payload is not None:
            p = Path(executor.latest_snapshot_payload["image_path"])
            if p.is_file():
                return p
        if executor.latest_render_path and executor.latest_render_path.is_file():
            return executor.latest_render_path
        return None

    async def _run_gate_and_critic(
        self,
        *,
        wf: dict[str, Any],
        speed: str,
        mode: str,
        provider: str,
        model_name: str,
        effort: str,
        session_id: str,
        project_id: str,
        project_root: Path,
        engine_cfg: dict[str, Any],
        history: list[dict[str, Any]],
        user_text: str,
        reply_text: str,
        picks: list[dict[str, Any]],
        ref_file: Path | None,
        ref_cam: dict[str, Any] | None,
        ref_pal: dict[str, Any] | None,
        executor: LocalToolExecutor,
        tool_events: list[dict[str, Any]],
        system_prompt: str,
        stage_gate_kind: str,
        should_critic: bool,
        emit: ProgressCallback,
    ) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """Enforce Hard Finish Gate + optional Independent Visual Critic with bounded auto-rework."""
        gate_verdict: dict[str, Any] = {"passed": True, "required": "none", "detail": "免检放行", "defects": []}
        critic_verdict: dict[str, Any] = {"skipped": True, "pass": True}

        if mode != "agent":
            return reply_text, gate_verdict, critic_verdict

        is_cli = provider in ("cli_agy", "cli_codex", "cli_claude")
        cli_sig = detect_cli_mutations(tool_events, reply_text) if is_cli else {}
        if is_cli and cli_sig.get("studio_touched"):
            executor.studio_touched = True
        if is_cli and cli_sig.get("model_touched"):
            executor.model_touched = True

        max_retries = wf["maxGateRetries"] if speed == "continuous" else min(1, wf["maxGateRetries"])

        # 1) Hard Finish Gate
        if wf["hardFinishGate"]:
            contract = infer_verification_contract(
                user_text,
                mode=mode,
                studio_touched=executor.studio_touched,
                code_touched_files=executor.code_touched_files,
                model_touched=executor.model_touched,
                has_picks=bool(picks),
                stage_gate_kind=stage_gate_kind,
            )
            if contract["required"] != "none":
                for attempt in range(max_retries + 1):
                    await emit(
                        {
                            "type": "workflow_gate",
                            "status": "checking",
                            "kind": contract["required"],
                            "attempt": attempt + 1,
                            "maxAttempts": max_retries + 1,
                            "detail": contract["reason"],
                        }
                    )
                    gate_verdict = await evaluate_hard_finish_gate(
                        contract=contract,
                        studio_bridge=self.studio_bridge,
                        project_id=project_id,
                        project_root=project_root,
                        executor=executor,
                        user_text=user_text,
                        picks=picks,
                        reference_camera=ref_cam,
                        cli_signals=cli_sig,
                        emit=emit,
                    )
                    if gate_verdict["passed"]:
                        tool_events.append(
                            {
                                "tool": f"finish_gate:{contract['required']}",
                                "ok": True,
                                "summary": gate_verdict.get("detail") or "硬验收通过",
                            }
                        )
                        await emit(
                            {
                                "type": "workflow_gate",
                                "status": "passed",
                                "kind": contract["required"],
                                "attempt": attempt + 1,
                                "maxAttempts": max_retries + 1,
                                "detail": gate_verdict.get("detail") or "硬验收通过",
                            }
                        )
                        break

                    tool_events.append(
                        {
                            "tool": f"finish_gate:{contract['required']}",
                            "ok": False,
                            "summary": "; ".join(gate_verdict.get("defects") or [])[:180],
                        }
                    )
                    if attempt >= max_retries:
                        await emit(
                            {
                                "type": "workflow_gate",
                                "status": "failed",
                                "kind": contract["required"],
                                "attempt": attempt + 1,
                                "maxAttempts": max_retries + 1,
                                "detail": gate_verdict.get("detail") or "已达最大返工上限",
                                "defects": gate_verdict.get("defects") or [],
                            }
                        )
                        break

                    # Bounded auto-rework pass
                    await emit(
                        {
                            "type": "workflow_gate",
                            "status": "rework",
                            "kind": contract["required"],
                            "attempt": attempt + 1,
                            "maxAttempts": max_retries + 1,
                            "detail": f"门禁拦截，自动返工第 {attempt + 1} 轮…",
                            "defects": gate_verdict.get("defects") or [],
                        }
                    )
                    steer_notes = await self._drain_live_steers(session_id, emit)
                    if self.steer_broker.is_stop_request(steer_notes):
                        break
                    rework_prompt = gate_verdict["reworkPrompt"]
                    if steer_notes:
                        rework_prompt = f"{rework_prompt}\n\n{self.steer_broker.format_injection(steer_notes)}"
                    # Reset failure verification flag so next check re-evaluates fresh evidence
                    if contract["required"] == "gameplay":
                        executor.gameplay_verified = False
                        executor.gameplay_errors = []
                    elif contract["required"] == "motion":
                        executor.motion_verified = False
                    else:
                        executor.visual_verified = False
                    rework_imgs: list[Path] = []
                    latest_img = self._latest_visual_image_path(executor)
                    if latest_img:
                        rework_imgs.append(latest_img)
                    fix_reply = await self._invoke_provider(
                        provider=provider,
                        model_name=model_name,
                        effort=effort,
                        mode=mode,
                        session_id=session_id,
                        project_root=project_root,
                        engine_cfg=engine_cfg,
                        history=history,
                        prompt_text=rework_prompt,
                        attached_images=rework_imgs,
                        executor=executor,
                        tool_events=tool_events,
                        system_prompt=system_prompt,
                        emit=emit,
                    )
                    if fix_reply:
                        reply_text = f"{reply_text}\n\n---\n**【硬验收门禁自动返工】**\n{fix_reply}".strip()
                    if is_cli:
                        cli_sig = detect_cli_mutations(tool_events, reply_text)

        # 2) Independent Cold-Eye Visual Critic
        critic_mode = wf["visualCritic"]
        want_critic = False
        if critic_mode == "always":
            want_critic = True
        elif critic_mode == "auto":
            want_critic = bool(should_critic or (ref_file is not None and (executor.studio_touched or executor.model_touched)))

        target_img = self._latest_visual_image_path(executor)
        if want_critic and target_img is not None:
            await emit({"type": "status", "text": "独立冷眼视觉评审正在打分挑刺…"})
            critic_verdict = await run_independent_visual_critic(
                target_image=target_img,
                user_goal=user_text,
                engine_cfg=engine_cfg,
                project_root=project_root,
                active_provider=provider,
                active_model=model_name,
                reference_image=ref_file,
                reference_palette=ref_pal,
                allow_cli_fallback=(speed == "continuous" or critic_mode == "always"),
            )
            if not critic_verdict.get("skipped"):
                tool_events.append(
                    {
                        "tool": f"visual_critic:{critic_verdict.get('reviewer') or 'independent'}",
                        "ok": bool(critic_verdict.get("pass")),
                        "summary": f"{critic_verdict.get('score')}/10 · {critic_verdict.get('summary', '')}",
                    }
                )
                await emit({"type": "workflow_critic", "critic": critic_verdict})

                if not critic_verdict.get("pass") and max_retries > 0 and critic_verdict.get("reworkPrompt"):
                    steer_notes = await self._drain_live_steers(session_id, emit)
                    if not self.steer_broker.is_stop_request(steer_notes):
                        await emit(
                            {
                                "type": "status",
                                "text": f"冷眼评审 {critic_verdict.get('score')}/10 未达标，自动按缺陷清单精修 1 轮…",
                            }
                        )
                        cprompt = str(critic_verdict["reworkPrompt"])
                        if steer_notes:
                            cprompt = f"{cprompt}\n\n{self.steer_broker.format_injection(steer_notes)}"
                        cimgs = [p for p in (ref_file, target_img) if p and p.is_file()]
                        polish_reply = await self._invoke_provider(
                            provider=provider,
                            model_name=model_name,
                            effort=effort,
                            mode=mode,
                            session_id=session_id,
                            project_root=project_root,
                            engine_cfg=engine_cfg,
                            history=history,
                            prompt_text=cprompt,
                            attached_images=cimgs,
                            executor=executor,
                            tool_events=tool_events,
                            system_prompt=system_prompt,
                            emit=emit,
                        )
                        if polish_reply:
                            reply_text = (
                                f"{reply_text}\n\n---\n"
                                f"**【独立冷眼视觉评审 {critic_verdict.get('score')}/10 → 自动精修】**\n"
                                f"{polish_reply}"
                            ).strip()
                        # Re-capture aligned proof after polish if Studio online
                        try:
                            studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.1)
                            if studios and executor.studio_touched:
                                payload = await capture_studio_spatial_snapshot(
                                    self.studio_bridge,
                                    project_id,
                                    title="冷眼评审精修后实机快照",
                                    restore_camera=ref_cam,
                                    camera_preset="current",
                                )
                                executor.latest_snapshot_payload = payload
                                executor.visual_verified = True
                        except Exception:
                            pass

        return reply_text, gate_verdict, critic_verdict

    async def run_turn(
        self,
        *,
        session_id: str,
        user_text: str,
        pick_ids: list[str] | None = None,
        focused_part_paths: list[str] | None = None,
        mentioned_files: list[str] | None = None,
        mode: str = "agent",
        speed: str | None = None,
        feature_build: dict[str, Any] | None = None,
        provider_override: str | None = None,
        model_override: str | None = None,
        effort_override: str | None = None,
        emit: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        async def _emit(event: dict[str, Any]) -> None:
            if emit:
                await emit(event)

        session = self.db.get_session(session_id)
        if not session:
            raise ValueError(f"Session not found: {session_id}")
        cfg = self.config_store.load()
        engine_cfg = cfg["engine"]
        wf = get_workflow_config(engine_cfg)
        requested_speed = speed if speed in ("auto", "fast", "continuous") else wf["defaultSpeed"]

        provider = provider_override or session.get("provider") or engine_cfg.get("provider") or "cli_agy"
        model_name = (model_override if model_override is not None else engine_cfg.get("model") or "").strip()
        effort = (effort_override if effort_override is not None else engine_cfg.get("effort") or "high").strip()
        project = self.config_store.get_project(session["project_id"])
        project_root = Path(project["root"])

        picks = [p for pid in (pick_ids or []) if (p := self.db.get_pick(pid))]
        user_msg = self.db.add_message(session_id, "user", user_text, pick_ids=[p["id"] for p in picks])

        # Auto-title first real turn
        existing_msgs = self.db.list_messages(session_id)
        if len(existing_msgs) <= 1 and session.get("title") in ("新对话", ""):
            self.db.update_session(session_id, title=user_text.strip()[:32] or "新对话")

        enriched_prompt, attached_images = build_spatial_context_prompt(user_text, picks, focused_part_paths)
        director = self.config_store.get_map_director(project["id"])
        ref_rel = str(director.get("referenceImagePath") or "").strip()
        ref_cam = director.get("referenceCamera") if isinstance(director.get("referenceCamera"), dict) else None
        ref_pal = director.get("referencePalette")
        ref_file: Path | None = None

        # Inject locked reference concept art context whenever map/reference keywords appear or Auto mode
        map_intent = any(
            k in user_text
            for k in ("效果图", "地图", "地形", "氛围", "光影", "草地", "植被", "对比", "建图", "精修", "还原", "板块", "场景")
        )
        if ref_rel:
            try:
                cand_ref = _safe_project_path(project_root, ref_rel)
                if cand_ref.is_file():
                    ref_file = cand_ref
            except Exception:
                ref_file = None

        route = resolve_execution_speed(
            requested_speed,
            user_text,
            mode=mode,
            has_reference=ref_file is not None,
            has_picks=bool(picks),
        )
        # Explicit Feature Build Pipeline (plan_and_run / resume / run_step)
        custom_build_stages: list[dict[str, Any]] | None = None
        fb_req = dict(feature_build) if isinstance(feature_build, dict) else None
        if fb_req is None and mode == "agent":
            stripped_u = user_text.strip()
            if stripped_u.lower().startswith("/build "):
                arg_txt = stripped_u[7:].strip()
                if arg_txt.lower() in ("resume", "继续", "续建"):
                    fb_req = {"action": "resume"}
                elif arg_txt:
                    fb_req = {"action": "plan_and_run", "goal": arg_txt}
            elif re.search(r"(断点续建|继续构建|继续做没做完的功能|接着构建)", stripped_u):
                fb_req = {"action": "resume"}
            elif route["resolved"] == "continuous" and re.search(
                r"(做一套|新增.*功能|实现.*功能|开发.*功能|构建.*功能|实现.*系统|开发.*系统|功能构建)",
                stripped_u,
            ):
                fb_req = {"action": "plan_and_run", "goal": stripped_u}

        if fb_req and mode == "agent":
            fb_action = str(fb_req.get("action") or "plan_and_run")
            if fb_action == "plan_and_run":
                goal_txt = str(fb_req.get("goal") or user_text).strip()
                plan_res = upsert_feature_plan(
                    project_root,
                    goal=goal_txt,
                    mode=str(fb_req.get("mode") or "append"),
                )
                custom_build_stages = build_steps_to_workflow_stages(plan_res["addedSteps"])
                await _emit({"type": "builds_updated", "builds": plan_res["builds"], "stats": plan_res["stats"]})
                route = {
                    "requested": "continuous",
                    "resolved": "continuous",
                    "autoRouted": False,
                    "reason": f"功能构建闭环：已拆解 {len(custom_build_stages)} 项并写入「构建」进度表",
                }
            elif fb_action == "resume":
                pending_steps = get_resumable_steps(project_root)
                if pending_steps:
                    custom_build_stages = build_steps_to_workflow_stages(pending_steps)
                    route = {
                        "requested": "continuous",
                        "resolved": "continuous",
                        "autoRouted": False,
                        "reason": f"断点续建：从「{pending_steps[0].get('title', '')}」起接续剩余 {len(pending_steps)} 项",
                    }
            elif fb_action == "run_step":
                sid_target = str(fb_req.get("stepId") or "").strip()
                matched = get_resumable_steps(project_root, step_id=sid_target) if sid_target else []
                if not matched and sid_target:
                    all_b = load_builds(project_root).get("steps") or []
                    matched = [s for s in all_b if s.get("id") == sid_target]
                if matched:
                    custom_build_stages = build_steps_to_workflow_stages(matched)
                    route = {
                        "requested": "continuous",
                        "resolved": "continuous",
                        "autoRouted": False,
                        "reason": f"定向功能构建：{matched[0].get('title', sid_target)}",
                    }

        active_speed = route["resolved"]
        await _emit({"type": "workflow_route", **route})

        if ref_file and (map_intent or active_speed == "continuous"):
            if ref_file not in attached_images:
                attached_images.insert(0, ref_file)
            pal_json = json.dumps(ref_pal, ensure_ascii=False) if ref_pal else "{}"
            enriched_prompt += (
                f"\n\n=== 当前锁定的目标效果图（必须以此为视觉基准） ===\n"
                f"- 效果图路径：`{ref_file}`（相对路径 `{ref_rel}`）\n"
                f"- 实测主色板与氛围指标：{pal_json}\n"
                f"- 对比机位状态：{'已锁定对齐机位（请优先使用 preset=reference_match 截屏对比）' if ref_cam else '未锁定（建议选好英雄视角并锁定）'}\n"
            )

        if mentioned_files:
            img_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
            model_exts = {".glb", ".gltf", ".fbx", ".obj", ".blend"}
            file_blocks: list[str] = ["", "=== 用户拖入或通过 @ 引用的项目文件 ==="]
            for rel in mentioned_files[:8]:
                try:
                    fp = _safe_project_path(project_root, rel)
                    if fp.is_file():
                        ext = fp.suffix.lower()
                        if ext in img_exts:
                            if fp not in attached_images:
                                attached_images.append(fp)
                            file_blocks.append(f"--- 参考图片: {rel} (已作为视觉图片附件传入，绝对路径: {fp}) ---")
                        elif ext in model_exts:
                            sz_kb = round(fp.stat().st_size / 1024.0, 1)
                            extra = ""
                            if ext == ".glb":
                                try:
                                    from ..engines.spatial_3d import inspect_glb_hierarchy

                                    h = inspect_glb_hierarchy(fp)
                                    names = [p.get("name") for p in (h.get("parts") or [])[:20] if p.get("name")]
                                    if names:
                                        extra = f" | 子网格: {', '.join(names)}"
                                except Exception:
                                    pass
                            file_blocks.append(f"--- 3D 模型文件: {rel} ({sz_kb} KB, 绝对路径: {fp}{extra}) ---")
                        else:
                            raw_txt = fp.read_text(encoding="utf-8", errors="replace")
                            snippet = raw_txt[:4500]
                            suffix = "\n... (已截断)" if len(raw_txt) > 4500 else ""
                            file_blocks.append(f"--- 文件: {rel} ---\n{snippet}{suffix}")
                except Exception:
                    file_blocks.append(f"--- 文件: {rel} (引用路径) ---")
            enriched_prompt = f"{enriched_prompt}\n" + "\n".join(file_blocks)

        if mode == "plan":
            enriched_prompt = (
                "【运行模式：Plan 规划模式】请先分析问题并输出清晰的步骤计划、受影响的对象/文件路径，暂不直接改动场景或写入文件，等待用户确认。\n\n"
                + enriched_prompt
            )
        elif mode == "ask":
            enriched_prompt = (
                "【运行模式：Ask 只读问答模式】仅负责解答、定位和分析，严禁修改任何项目文件或 Roblox Studio 场景。\n\n"
                + enriched_prompt
            )

        tool_events: list[dict[str, Any]] = []
        executor = LocalToolExecutor(
            project["id"],
            project_root,
            self.studio_bridge,
            reference_camera=ref_cam,
            reference_image=ref_file,
            worker_manager=self.worker_manager,
            desktop_uia=self.desktop_uia,
        )

        # Pre-capture clean 4-view isolation when user explicitly requests it
        iso_intent = bool(re.search(r"单独渲染|隔离渲染|拉出来.*渲染|四视图检查|单独.*检查", user_text))
        if iso_intent and picks:
            p0_anchor = picks[0].get("anchor") or {}
            p0_primary = p0_anchor.get("primary") or {}
            p0_owner = p0_primary.get("ownerModel") or p0_primary.get("hitInstance") or {}
            t_path = str(p0_anchor.get("isolatedFrom") or p0_owner.get("fullName") or "")
            t_query = str(p0_owner.get("name") or (p0_anchor.get("silhouette") or {}).get("label") or "")
            if t_path or t_query:
                try:
                    await _emit({"type": "status", "text": f"正在 Studio 隔离棚拍四视图：{t_query or t_path}…"})
                    iso_res = await isolate_render_studio_model(
                        self.studio_bridge,
                        project["id"],
                        project_root,
                        target_path=t_path,
                        query=t_query,
                        source_snapshot_id=str(picks[0].get("snapshot_id") or ""),
                    )
                    executor.latest_isolation_result = iso_res
                    executor.latest_snapshot_payload = iso_res["sheet_payload"]
                    executor.visual_verified = True
                    sheet_p = Path(iso_res["sheet_payload"]["image_path"])
                    if sheet_p.is_file():
                        attached_images.append(sheet_p)
                    tool_events.append(
                        {
                            "tool": "studio_isolate_render_model",
                            "ok": True,
                            "summary": f"已隔离渲染 {iso_res['isolation']['targetName']}（4 视角 + 四视图总览）",
                        }
                    )
                    enriched_prompt = (
                        f"{enriched_prompt}\n\n"
                        f"=== 已自动完成该模型的 Studio 无损隔离四视图渲染 ===\n"
                        f"- 真实实例路径：{iso_res['isolation']['targetFullName']}\n"
                        f"- 实测尺寸：{iso_res['isolation']['sizeStuds']} studs · 子部件数：{iso_res['isolation']['partCount']}\n"
                        f"- 四视图检查图路径：`{sheet_p}`（已自动推送到用户右侧画布，请直接读取此图向用户汇报模型外观/穿模/比例/材质细节检查结果）。"
                    )
                except Exception as exc:
                    tool_events.append({"tool": "studio_isolate_render_model", "ok": False, "summary": str(exc)[:140]})

        # Build experience + persisted session memory injection
        has_model_pick = any((p.get("anchor") or {}).get("kind") == "model_3d" or (p.get("anchor") or {}).get("isolatedFrom") for p in picks)
        has_scene_pick = any((p.get("anchor") or {}).get("kind") == "roblox_studio" for p in picks)
        exp_block = build_experience_injection(
            project_root,
            user_text,
            project_kind=str(project.get("kind") or ""),
            has_model_pick=has_model_pick,
            has_scene_pick=has_scene_pick,
            is_cli_provider=provider in ("cli_agy", "cli_codex", "cli_claude"),
            enabled=bool(engine_cfg.get("autoInjectExperience", True)),
        )
        mem_block = build_session_memory_prompt(self.db, session_id)
        sys_parts = [SYSTEM_PROMPT]
        if exp_block:
            sys_parts.append(exp_block)
        if mem_block:
            sys_parts.append(mem_block)
        active_system_prompt = "\n\n".join(sys_parts)

        # Keep raw API history lean when compacted memory already exists
        has_compacted_mem = bool((self.db.get_session_memory(session_id) or {}).get("summary_md"))
        history_slice = existing_msgs[:-1][-8:] if has_compacted_mem else existing_msgs[:-1][-12:]

        label_now = f"{provider} · {model_name}" if model_name else provider
        last_checkpoint: dict[str, Any] | None = None
        last_gate: dict[str, Any] = {"passed": True, "required": "none"}
        last_critic: dict[str, Any] = {"skipped": True, "pass": True}
        completed_stage_label = ""
        parent_snap_id = picks[0]["snapshot_id"] if picks else ""
        reply_text = ""

        # =====================================================================
        # PATH A: CONTINUOUS STAGED MODE (持续多阶段 + 功能构建自动同步 + 自动存档点 + 实时插话 + 硬门禁 + 冷眼评审)
        # =====================================================================
        if active_speed == "continuous" and mode == "agent":
            stages = custom_build_stages if custom_build_stages else build_stage_plan(
                user_text, has_reference=ref_file is not None, has_picks=bool(picks)
            )
            await _emit({"type": "workflow_stages", "stages": stages})

            if wf["autoCheckpoint"]:
                await _emit({"type": "status", "text": f"{route['reason']} · 正在创建初始安全存档点…"})
                try:
                    last_checkpoint = await self.checkpoints.create(
                        project_id=project["id"],
                        project_root=project_root,
                        session_id=session_id,
                        label=f"持续开始前 · {user_text.strip()[:24]}",
                        stage_index=0,
                        snapshot_id=parent_snap_id,
                    )
                    tool_events.append(
                        {
                            "tool": "checkpoint",
                            "ok": True,
                            "checkpoint_id": last_checkpoint["id"],
                            "summary": f"已建基线存档点 {last_checkpoint['id']}",
                        }
                    )
                    await _emit({"type": "checkpoint", "checkpoint": last_checkpoint})
                except Exception as exc:
                    tool_events.append({"tool": "checkpoint", "ok": False, "summary": str(exc)[:100]})

            stage_reports: list[str] = []
            paused_reason = ""

            for st in stages:
                # Live steering check before starting stage
                pre_steers = await self._drain_live_steers(session_id, _emit)
                if self.steer_broker.is_stop_request(pre_steers):
                    st["status"] = "skipped"
                    paused_reason = "已按你的实时插话指令安全暂停后续阶段。"
                    for rem in stages[st["index"] :]:
                        rem["status"] = "skipped"
                    await _emit({"type": "workflow_stages", "stages": stages})
                    break

                st["status"] = "in_progress"
                if st.get("buildStepId"):
                    try:
                        b_upd = update_build_step(
                            project_root,
                            step_id=str(st["buildStepId"]),
                            status="in_progress",
                            note=f"正在构建：{st['title']}",
                        )
                        await _emit({"type": "builds_updated", "builds": b_upd["builds"], "stats": b_upd["stats"]})
                    except Exception:
                        pass
                await _emit({"type": "workflow_stages", "stages": stages})
                await _emit(
                    {
                        "type": "status",
                        "provider": provider,
                        "model": model_name,
                        "text": f"持续阶段 {st['index']}/{len(stages)} · {st['title']}（{label_now}）…",
                    }
                )

                # Per-stage automatic checkpoint before stages 2..N if prior stage mutated workspace
                if st["index"] > 1 and wf["autoCheckpoint"] and (executor.studio_touched or executor.code_touched_files or executor.model_touched):
                    try:
                        last_checkpoint = await self.checkpoints.create(
                            project_id=project["id"],
                            project_root=project_root,
                            session_id=session_id,
                            label=f"阶段 {st['index']} 前 · {st['title']}",
                            stage_index=st["index"],
                            save_studio=executor.studio_touched,
                        )
                        tool_events.append(
                            {"tool": "checkpoint", "ok": True, "summary": f"阶段 {st['index']} 存档点 {last_checkpoint['id']}"}
                        )
                        await _emit({"type": "checkpoint", "checkpoint": last_checkpoint})
                    except Exception:
                        pass

                prior_recap = (
                    "\n\n=== 已完成的前置阶段汇报 ===\n" + "\n".join(stage_reports[-3:])
                    if stage_reports
                    else ""
                )
                steer_block = f"\n\n{self.steer_broker.format_injection(pre_steers)}" if pre_steers else ""
                stage_prompt = (
                    f"{enriched_prompt}{prior_recap}{steer_block}\n\n"
                    f"=== 当前持续阶段 {st['index']}/{len(stages)}：{st['title']} ===\n"
                    f"本阶段核心任务：{st['focus']}\n"
                    f"要求：只专注完成本阶段目标，不要跳过验证；若遇到必须由用户拍板的阻塞问题，请明确写「需要你确认：…」并停下等待。"
                )

                st_reply = await self._invoke_provider(
                    provider=provider,
                    model_name=model_name,
                    effort=effort,
                    mode=mode,
                    session_id=session_id,
                    project_root=project_root,
                    engine_cfg=engine_cfg,
                    history=history_slice,
                    prompt_text=stage_prompt,
                    attached_images=attached_images,
                    executor=executor,
                    tool_events=tool_events,
                    system_prompt=active_system_prompt,
                    emit=_emit,
                )

                # Gate + Critic per stage
                st_reply, last_gate, last_critic = await self._run_gate_and_critic(
                    wf=wf,
                    speed="continuous",
                    mode=mode,
                    provider=provider,
                    model_name=model_name,
                    effort=effort,
                    session_id=session_id,
                    project_id=project["id"],
                    project_root=project_root,
                    engine_cfg=engine_cfg,
                    history=history_slice,
                    user_text=f"{user_text}（阶段：{st['title']}）",
                    reply_text=st_reply,
                    picks=picks,
                    ref_file=ref_file,
                    ref_cam=ref_cam,
                    ref_pal=ref_pal,
                    executor=executor,
                    tool_events=tool_events,
                    system_prompt=active_system_prompt,
                    stage_gate_kind=str(st.get("gateKind") or "auto"),
                    should_critic=bool(st.get("shouldCritic")),
                    emit=_emit,
                )

                # Check if model explicitly requires user decision
                if _NEEDS_USER_RE.search(st_reply or "") and not last_gate.get("defects"):
                    st["status"] = "needs_you"
                    if st.get("buildStepId"):
                        try:
                            b_upd = update_build_step(
                                project_root,
                                step_id=str(st["buildStepId"]),
                                status="in_progress",
                                note=f"等待拍板：{(st_reply or '')[:160]}",
                            )
                            await _emit({"type": "builds_updated", "builds": b_upd["builds"], "stats": b_upd["stats"]})
                        except Exception:
                            pass
                    stage_reports.append(f"### 阶段 {st['index']} · {st['title']}（等你拍板）\n{st_reply}")
                    self.db.add_journal_entry(
                        session_id=session_id,
                        project_id=project["id"],
                        speed="continuous",
                        stage_title=f"阶段 {st['index']} · {st['title']}",
                        status="needs_you",
                        summary=(st_reply or "")[:260],
                        gate=last_gate,
                        critic=last_critic,
                        checkpoint_id=last_checkpoint["id"] if last_checkpoint else "",
                    )
                    await _emit({"type": "workflow_stages", "stages": stages})
                    paused_reason = f"已在阶段 {st['index']}（{st['title']}）暂停，等待你拍板确认后继续。"
                    break

                st["status"] = "done" if last_gate.get("passed", True) else "warn"
                completed_stage_label = f"持续 {st['index']}/{len(stages)} · {st['title']}"
                stage_reports.append(f"### 阶段 {st['index']} · {st['title']}\n{st_reply}")
                if st.get("buildStepId"):
                    try:
                        proof_rel = archive_step_proof(
                            project_root,
                            str(st["buildStepId"]),
                            self._latest_visual_image_path(executor),
                        )
                        gate_ok = bool(last_gate.get("passed", True))
                        first_line = next((ln.strip() for ln in (st_reply or "").splitlines() if ln.strip()), "已完成")[:140]
                        step_note = (
                            f"已通过验收：{first_line}"
                            if gate_ok
                            else f"门禁待修：{'; '.join(last_gate.get('defects') or [])[:160]}"
                        )
                        b_data = load_builds(project_root)
                        b_st = builds_stats(b_data)
                        done_after = b_st["done"] + (1 if gate_ok else 0)
                        b_upd = update_build_step(
                            project_root,
                            step_id=str(st["buildStepId"]),
                            status="done" if gate_ok else "failed",
                            note=step_note,
                            proof_path=proof_rel or None,
                            summary=f"最新进展：{st['title']} {'已完成并通过验收' if gate_ok else '待修复'}（{min(done_after, b_st['total'])}/{b_st['total']}）",
                        )
                        tool_events.append(
                            {
                                "tool": "build_step_sync",
                                "ok": gate_ok,
                                "summary": f"已同步构建项 {st['buildStepId']} -> {'done' if gate_ok else 'failed'}"
                                + (f" · 证明图 {proof_rel}" if proof_rel else ""),
                            }
                        )
                        await _emit({"type": "builds_updated", "builds": b_upd["builds"], "stats": b_upd["stats"]})
                    except Exception:
                        pass
                self.db.add_journal_entry(
                    session_id=session_id,
                    project_id=project["id"],
                    speed="continuous",
                    stage_title=f"阶段 {st['index']} · {st['title']}",
                    status=st["status"],
                    summary=(st_reply or "")[:260],
                    gate=last_gate,
                    critic=last_critic,
                    checkpoint_id=last_checkpoint["id"] if last_checkpoint else "",
                )
                await _emit({"type": "workflow_stages", "stages": stages})

                # Also push fresh stage snapshot live to right pane
                _, st_snap = self._persist_executor_snapshot(
                    executor=executor,
                    project_id=project["id"],
                    session_id=session_id,
                    parent_snap_id=parent_snap_id,
                )
                if st_snap:
                    await _emit({"type": "stage_snapshot", "snapshot": st_snap})

            reply_text = "\n\n".join(stage_reports).strip()
            if paused_reason:
                reply_text = f"{reply_text}\n\n> {paused_reason}".strip()

        # =====================================================================
        # PATH B: FAST MODE (快速模式：单轮极速 + 改前轻存档支持一键撤回 + 硬门禁)
        # =====================================================================
        else:
            if wf["autoCheckpoint"] and mode == "agent" and (
                bool(picks) or bool(re.search(r"(改|修|做|加|删|换|调|建|放|刷|生成|优化|同步|布置|还原)", user_text))
            ):
                try:
                    last_checkpoint = await self.checkpoints.create(
                        project_id=project["id"],
                        project_root=project_root,
                        session_id=session_id,
                        label=f"修改前 · {user_text.strip()[:24]}",
                        stage_index=0,
                        snapshot_id=parent_snap_id,
                        save_studio=False,
                    )
                    tool_events.append(
                        {
                            "tool": "checkpoint",
                            "ok": True,
                            "checkpoint_id": last_checkpoint["id"],
                            "summary": f"已自动备好一键撤回点 {last_checkpoint['id']}",
                        }
                    )
                except Exception:
                    pass
            status_prefix = "自动 → 快速 · " if route.get("autoRouted") else ""
            await _emit({"type": "status", "provider": provider, "model": model_name, "text": f"{status_prefix}正在调用 {label_now}…"})
            reply_text = await self._invoke_provider(
                provider=provider,
                model_name=model_name,
                effort=effort,
                mode=mode,
                session_id=session_id,
                project_root=project_root,
                engine_cfg=engine_cfg,
                history=history_slice,
                prompt_text=enriched_prompt,
                attached_images=attached_images,
                executor=executor,
                tool_events=tool_events,
                system_prompt=active_system_prompt,
                emit=_emit,
            )
            if provider in ("cli_agy", "cli_codex", "cli_claude") and mode == "agent":
                if picks and any((p.get("anchor") or {}).get("kind") == "roblox_studio" for p in picks):
                    executor.studio_touched = True

            reply_text, last_gate, last_critic = await self._run_gate_and_critic(
                wf=wf,
                speed="fast",
                mode=mode,
                provider=provider,
                model_name=model_name,
                effort=effort,
                session_id=session_id,
                project_id=project["id"],
                project_root=project_root,
                engine_cfg=engine_cfg,
                history=history_slice,
                user_text=user_text,
                reply_text=reply_text,
                picks=picks,
                ref_file=ref_file,
                ref_cam=ref_cam,
                ref_pal=ref_pal,
                executor=executor,
                tool_events=tool_events,
                system_prompt=active_system_prompt,
                stage_gate_kind="",
                should_critic=False,
                emit=_emit,
            )

        # Auto-save Studio place after edits so work is never lost
        if mode == "agent" and executor.studio_touched and engine_cfg.get("autoSaveStudioAfterEdit", True):
            try:
                await _emit({"type": "status", "text": "正在自动保存 Roblox Studio 场景…"})
                sid, _ = await self.studio_bridge.resolve_studio_id()
                await self.studio_bridge.call_raw("save_place", {"studio_id": sid}, timeout=25)
                tool_events.append({"tool": "studio_auto_save", "ok": True, "summary": "已自动保存 Studio 场景"})
            except Exception:
                pass

        # Attach final snapshot (or fallback auto-capture if gate didn't capture one yet)
        attached_snapshot_id, attached_snapshot = self._persist_executor_snapshot(
            executor=executor,
            project_id=project["id"],
            session_id=session_id,
            parent_snap_id=parent_snap_id,
        )
        restore_cam = ref_cam
        if not restore_cam and parent_snap_id:
            parent_snap = self.db.get_snapshot(parent_snap_id)
            if parent_snap and (parent_snap.get("meta") or {}).get("camera"):
                restore_cam = parent_snap["meta"]["camera"]

        if (
            not attached_snapshot
            and mode == "agent"
            and engine_cfg.get("autoCaptureAfterEdit", True)
            and (executor.studio_touched or bool(picks))
        ):
            try:
                studios = await self.studio_bridge.list_studios(poll_attempts=2, poll_delay=0.2)
                if studios:
                    await _emit({"type": "status", "text": "正在按对齐机位自动抓取实机最新快照…"})
                    payload = await capture_studio_spatial_snapshot(
                        self.studio_bridge,
                        project["id"],
                        title="对齐机位实机快照" if ref_cam else ("修改后实机快照" if parent_snap_id else "Roblox Studio 当前镜头实机快照"),
                        restore_camera=restore_cam,
                        camera_preset="current",
                    )
                    regions = payload["regions"]
                    if engine_cfg.get("autoDecomposeSnapshot", True):
                        try:
                            vlm_regs = await decompose_snapshot_with_vlm(
                                Path(payload["image_path"]),
                                payload["meta"].get("objects") or [],
                                engine_cfg,
                                content_kind="terrain_map",
                                allow_cli_vlm=False,
                            )
                            if vlm_regs:
                                regions = vlm_regs + [r for r in regions if not any(v.get("fullName") == r.get("fullName") for v in vlm_regs)]
                        except Exception:
                            pass
                    saved = self.db.create_snapshot(
                        snapshot_id=payload["snapshot_id"],
                        project_id=project["id"],
                        session_id=session_id,
                        source="roblox_studio",
                        title=payload["title"],
                        image_path=payload["image_path"],
                        meta=payload["meta"],
                        regions=regions,
                        parent_snapshot_id=parent_snap_id,
                    )
                    attached_snapshot_id = saved["id"]
                    attached_snapshot = saved
            except Exception:
                pass

        assistant_msg = self.db.add_message(
            session_id,
            "assistant",
            reply_text or "已完成处理。",
            tool_events=tool_events,
            snapshot_id=attached_snapshot_id,
        )

        # Record journal entry for fast mode & update persistent memory + auto-compaction
        if active_speed == "fast":
            self.db.add_journal_entry(
                session_id=session_id,
                project_id=project["id"],
                speed="fast",
                stage_title=user_text.strip()[:48],
                status="done" if last_gate.get("passed", True) else "warn",
                summary=(reply_text or "")[:240],
                gate=last_gate,
                critic=last_critic,
                checkpoint_id=last_checkpoint["id"] if last_checkpoint else "",
            )

        mem_res = update_session_facts_and_compact(
            self.db,
            session_id=session_id,
            project_id=project["id"],
            picks=picks,
            code_touched_files=executor.code_touched_files,
            stage_title=completed_stage_label,
            checkpoint_label=last_checkpoint["label"] if last_checkpoint else "",
            critic=last_critic,
            user_text=user_text,
            force_compact=False,
            compact_threshold=wf["autoCompactMessages"],
        )

        wf_meta = {
            "speed": active_speed,
            "requestedSpeed": requested_speed,
            "route": route,
            "gate": last_gate,
            "critic": last_critic,
            "checkpoint": last_checkpoint,
            "memoryCompacted": bool(mem_res.get("compactedNow")),
        }
        await _emit({"type": "done", "message": assistant_msg, "snapshot": attached_snapshot, "workflow": wf_meta})
        return {
            "userMessage": user_msg,
            "assistantMessage": assistant_msg,
            "snapshot": attached_snapshot,
            "workflow": wf_meta,
        }

    # -------------------------------------------------------------------------
    # Native Tool-Calling Loops (with Mid-Run Live Steering Injection!)
    # -------------------------------------------------------------------------
    async def _run_gemini_loop(
        self,
        *,
        api_keys: list[str],
        model: str,
        base_url: str,
        history: list[dict[str, Any]],
        enriched_prompt: str,
        attached_images: list[Path],
        executor: LocalToolExecutor,
        tool_events: list[dict[str, Any]],
        emit: ProgressCallback,
        read_only: bool = False,
        system_prompt: str = SYSTEM_PROMPT,
        session_id: str = "",
    ) -> str:
        adapter = GeminiAPIAdapter(api_keys=api_keys, model=model, base_url=base_url)
        contents: list[dict[str, Any]] = []
        for msg in history[-12:]:
            role = "user" if msg["role"] == "user" else "model"
            contents.append({"role": role, "parts": [{"text": msg["content"]}]})
        contents.append({"role": "user", "parts": build_gemini_user_parts(enriched_prompt, attached_images)})

        active_tools = None if read_only else TOOL_SCHEMAS
        final_text = ""
        for _step in range(10):
            resp = await adapter.generate(system_prompt=system_prompt, contents=contents, tools=active_tools)
            text, calls, model_content = parse_gemini_response(resp)
            if text:
                final_text = text
                await emit({"type": "token", "delta": text})
            contents.append(model_content)
            if not calls:
                if session_id and self.steer_broker.has_pending(session_id):
                    notes = await self._drain_live_steers(session_id, emit)
                    if not self.steer_broker.is_stop_request(notes):
                        contents.append({"role": "user", "parts": [{"text": self.steer_broker.format_injection(notes)}]})
                        continue
                break

            fn_responses: list[dict[str, Any]] = []
            for call in calls:
                tname = str(call["name"])
                targs = call.get("args") or {}
                await emit({"type": "tool_start", "tool": tname, "args": targs})
                try:
                    result = await executor.execute(tname, targs)
                    ok = bool(result.get("ok", True))
                except Exception as exc:
                    result = {"ok": False, "error": str(exc)}
                    ok = False
                tool_events.append({"tool": tname, "ok": ok, "summary": json.dumps(result, ensure_ascii=False)[:240]})
                await emit({"type": "tool_end", "tool": tname, "ok": ok})
                fn_responses.append({"functionResponse": {"name": tname, "response": {"result": result}}})
            if session_id and self.steer_broker.has_pending(session_id):
                notes = await self._drain_live_steers(session_id, emit)
                if self.steer_broker.is_stop_request(notes):
                    break
                fn_responses.append({"text": self.steer_broker.format_injection(notes)})
            contents.append({"role": "user", "parts": fn_responses})
        return final_text

    async def _run_openai_loop(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        history: list[dict[str, Any]],
        enriched_prompt: str,
        attached_images: list[Path],
        executor: LocalToolExecutor,
        tool_events: list[dict[str, Any]],
        emit: ProgressCallback,
        read_only: bool = False,
        system_prompt: str = SYSTEM_PROMPT,
        session_id: str = "",
    ) -> str:
        adapter = OpenAICompatAdapter(api_key=api_key, base_url=base_url, model=model)
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in history[-12:]:
            messages.append({"role": msg["role"], "content": msg["content"]})
        messages.append({"role": "user", "content": build_openai_user_content(enriched_prompt, attached_images)})

        active_tools = None if read_only else TOOL_SCHEMAS
        final_text = ""
        for _step in range(10):
            resp = await adapter.chat(messages=messages, tools=active_tools)
            choice = (resp.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            if msg.get("content"):
                final_text = str(msg["content"])
                await emit({"type": "token", "delta": final_text})
            tool_calls = msg.get("tool_calls") or []
            messages.append(msg)
            if not tool_calls:
                if session_id and self.steer_broker.has_pending(session_id):
                    notes = await self._drain_live_steers(session_id, emit)
                    if not self.steer_broker.is_stop_request(notes):
                        messages.append({"role": "user", "content": self.steer_broker.format_injection(notes)})
                        continue
                break
            for tc in tool_calls:
                fn = tc.get("function") or {}
                tname = str(fn.get("name") or "")
                try:
                    targs = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    targs = {}
                await emit({"type": "tool_start", "tool": tname, "args": targs})
                try:
                    result = await executor.execute(tname, targs)
                    ok = bool(result.get("ok", True))
                except Exception as exc:
                    result = {"ok": False, "error": str(exc)}
                    ok = False
                tool_events.append({"tool": tname, "ok": ok, "summary": json.dumps(result, ensure_ascii=False)[:240]})
                await emit({"type": "tool_end", "tool": tname, "ok": ok})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id") or tname,
                        "content": json.dumps(result, ensure_ascii=False)[:12000],
                    }
                )
            if session_id and self.steer_broker.has_pending(session_id):
                notes = await self._drain_live_steers(session_id, emit)
                if self.steer_broker.is_stop_request(notes):
                    break
                messages.append({"role": "user", "content": self.steer_broker.format_injection(notes)})
        return final_text

    async def _run_openai_responses_loop(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        history: list[dict[str, Any]],
        enriched_prompt: str,
        attached_images: list[Path],
        executor: LocalToolExecutor,
        tool_events: list[dict[str, Any]],
        emit: ProgressCallback,
        read_only: bool = False,
        system_prompt: str = SYSTEM_PROMPT,
        session_id: str = "",
    ) -> str:
        adapter = OpenAIResponsesAdapter(api_key=api_key, base_url=base_url, model=model)
        input_items: list[dict[str, Any]] = []
        for msg in history[-12:]:
            role = "user" if msg["role"] == "user" else "assistant"
            ctype = "input_text" if role == "user" else "output_text"
            input_items.append({"role": role, "content": [{"type": ctype, "text": msg["content"]}]})
        input_items.append({"role": "user", "content": build_responses_user_content(enriched_prompt, attached_images)})

        active_tools = None if read_only else TOOL_SCHEMAS
        final_text = ""
        for _step in range(10):
            try:
                resp = await adapter.respond(instructions=system_prompt, input_items=input_items, tools=active_tools)
            except LookupError:
                if _step == 0:
                    return await self._run_openai_loop(
                        api_key=api_key,
                        base_url=base_url,
                        model=model,
                        history=history,
                        enriched_prompt=enriched_prompt,
                        attached_images=attached_images,
                        executor=executor,
                        tool_events=tool_events,
                        emit=emit,
                        read_only=read_only,
                        system_prompt=system_prompt,
                        session_id=session_id,
                    )
                raise

            text, calls, out_items = extract_responses_output(resp)
            if text:
                final_text = text
                await emit({"type": "token", "delta": text})
            if out_items:
                input_items.extend(out_items)
            if not calls:
                if session_id and self.steer_broker.has_pending(session_id):
                    notes = await self._drain_live_steers(session_id, emit)
                    if not self.steer_broker.is_stop_request(notes):
                        input_items.append(
                            {
                                "role": "user",
                                "content": [{"type": "input_text", "text": self.steer_broker.format_injection(notes)}],
                            }
                        )
                        continue
                break
            for call in calls:
                tname = str(call.get("name") or "")
                try:
                    targs = json.loads(call.get("arguments") or "{}")
                except ValueError:
                    targs = {}
                await emit({"type": "tool_start", "tool": tname, "args": targs})
                try:
                    result = await executor.execute(tname, targs)
                    ok = bool(result.get("ok", True))
                except Exception as exc:
                    result = {"ok": False, "error": str(exc)}
                    ok = False
                tool_events.append({"tool": tname, "ok": ok, "summary": json.dumps(result, ensure_ascii=False)[:240]})
                await emit({"type": "tool_end", "tool": tname, "ok": ok})
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.get("call_id") or tname,
                        "output": json.dumps(result, ensure_ascii=False)[:12000],
                    }
                )
            if session_id and self.steer_broker.has_pending(session_id):
                notes = await self._drain_live_steers(session_id, emit)
                if self.steer_broker.is_stop_request(notes):
                    break
                input_items.append(
                    {
                        "role": "user",
                        "content": [{"type": "input_text", "text": self.steer_broker.format_injection(notes)}],
                    }
                )
        return final_text

    async def _run_anthropic_loop(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        history: list[dict[str, Any]],
        enriched_prompt: str,
        attached_images: list[Path],
        executor: LocalToolExecutor,
        tool_events: list[dict[str, Any]],
        emit: ProgressCallback,
        read_only: bool = False,
        system_prompt: str = SYSTEM_PROMPT,
        session_id: str = "",
    ) -> str:
        adapter = AnthropicAPIAdapter(api_key=api_key, base_url=base_url, model=model)
        messages: list[dict[str, Any]] = []
        for msg in history[-12:]:
            messages.append({"role": "user" if msg["role"] == "user" else "assistant", "content": msg["content"]})
        messages.append({"role": "user", "content": build_anthropic_user_content(enriched_prompt, attached_images)})

        active_tools = None if read_only else TOOL_SCHEMAS
        final_text = ""
        for _step in range(10):
            resp = await adapter.messages(system_prompt=system_prompt, messages=messages, tools=active_tools)
            blocks = resp.get("content") or []
            texts = [str(b.get("text") or "") for b in blocks if b.get("type") == "text"]
            tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
            if texts:
                final_text = "\n".join(texts).strip()
                await emit({"type": "token", "delta": final_text})
            messages.append({"role": "assistant", "content": blocks})
            if not tool_uses:
                if session_id and self.steer_broker.has_pending(session_id):
                    notes = await self._drain_live_steers(session_id, emit)
                    if not self.steer_broker.is_stop_request(notes):
                        messages.append({"role": "user", "content": self.steer_broker.format_injection(notes)})
                        continue
                break
            tool_results: list[dict[str, Any]] = []
            for tu in tool_uses:
                tname = str(tu.get("name") or "")
                targs = tu.get("input") or {}
                await emit({"type": "tool_start", "tool": tname, "args": targs})
                try:
                    result = await executor.execute(tname, targs)
                    ok = bool(result.get("ok", True))
                except Exception as exc:
                    result = {"ok": False, "error": str(exc)}
                    ok = False
                tool_events.append({"tool": tname, "ok": ok, "summary": json.dumps(result, ensure_ascii=False)[:240]})
                await emit({"type": "tool_end", "tool": tname, "ok": ok})
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu.get("id") or tname,
                        "content": json.dumps(result, ensure_ascii=False)[:12000],
                    }
                )
            if session_id and self.steer_broker.has_pending(session_id):
                notes = await self._drain_live_steers(session_id, emit)
                if self.steer_broker.is_stop_request(notes):
                    break
                tool_results.append({"type": "text", "text": self.steer_broker.format_injection(notes)})
            messages.append({"role": "user", "content": tool_results})
        return final_text
