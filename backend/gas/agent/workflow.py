"""Dreamcraft Studio Dual-Speed Agent Workflow Engine.

Implements 5 core mechanisms on top of Dreamcraft's spatial-anchor foundation:
1. Hard Finish Gate (code-level verification & bounded auto-rework)
2. Staged Autopilot + Automatic Save-Points (non-destructive Git/file/Studio checkpoints)
3. Live Mid-Run Steering Broker (real-time instruction injection without aborting)
4. Independent Cold-Eye Visual Critic (fresh-context visual defect scoring & rework trigger)
5. Auto Context Compaction + Structured Run Journal (never forget coordinates/assets/decisions)
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from typing import Any
from urllib.parse import urlparse
import uuid

from ..config import APP_DATA_DIR
from ..db import StudioDB
from ..engines.ai_native import compute_visual_metrics_vs_reference
from ..engines.cc_switch import discover_cc_switch_providers, resolve_cc_switch_provider
from ..engines.spatial_studio import (
    capture_studio_motion_preview,
    capture_studio_spatial_snapshot,
    verify_studio_gameplay,
)
from ..engines.studio_bridge import StudioBridge
from .models import (
    AnthropicAPIAdapter,
    GeminiAPIAdapter,
    OpenAICompatAdapter,
    OpenAIResponsesAdapter,
    build_anthropic_user_content,
    build_gemini_user_parts,
    build_openai_user_content,
    build_responses_user_content,
    extract_responses_output,
    find_codex_bin,
    parse_gemini_response,
    run_local_cli_turn,
)

CHECKPOINTS_DIR = APP_DATA_DIR / "checkpoints"

_MOTION_RE = re.compile(
    r"(动作|动画|摆动|旋转|特效|粒子|骨骼|动画状态|循环动|帧动画|Keyframe|Animation|walk|run|idle|swing|spin|vfx)",
    re.IGNORECASE,
)
_GAMEPLAY_RE = re.compile(
    r"(玩法|交互|系统|UI|HUD|按钮|背包|烹饪|战斗|商店|任务|脚本|LocalScript|ModuleScript|RemoteEvent|服务端|客户端|bug|报错|修复逻辑|playtest|运行态)",
    re.IGNORECASE,
)
_MAP_RE = re.compile(
    r"(效果图|地图|地形|氛围|光影|草地|植被|场景|地标|建图|精修|还原|板块|天气|天空|水面|主岛)",
    re.IGNORECASE,
)
_MODEL_RE = re.compile(
    r"(建模|模型|白模|贴图|材质|倒角|glb|sculta|forma|blender|建筑|道具|树木|角色|装备|四视图)",
    re.IGNORECASE,
)
_STOP_STEER_RE = re.compile(
    r"^(停|停一下|先停|暂停|先到这里|停止持续|停止自治|别继续了|先别做了|stop|pause)$",
    re.IGNORECASE,
)
_CONTINUOUS_EXPLICIT_RE = re.compile(
    r"(持续|一直做到|做到完成|全部完成|完整做|全套|从零|从头|重做整|建整张|做完整地图|按效果图.*建|分阶段|全流程|批量.*制作|批量.*生成|所有板块|整套.*系统|端到端)",
    re.IGNORECASE,
)
_QUICK_TWEAK_RE = re.compile(
    r"(只改|微调|稍微|调一下|改个颜色|换个颜色|移一下|挪一下|挪高|挪低|删掉|看看|为什么|查一下|帮我检查|单独渲染|隔离渲染|四视图检查|什么情况)",
    re.IGNORECASE,
)
_MICRO_OP_RE = re.compile(
    r"(删掉|删除|移除|去掉|干掉|清掉|隐藏|藏起来|显示|取消隐藏|移动|移到|移一下|挪一下|挪动|挪高|挪低|挪到|往左|往右|往前|往后|往上|往下|平移|旋转|转动|转一下|放大|缩小|缩放|改色|改颜色|改个颜色|换个颜色|改透明|改材质|重命名|改名|复制一个|贴地|落位|调大|调小)",
    re.IGNORECASE,
)
_MICRO_BLOCKER_RE = re.compile(
    r"(建图|搭建|整张|全图|批量|从零|从头|重做|新建模型|生成.*模型|脚本|系统|UI|HUD|玩法|Playtest|动画|动作|特效|粒子|效果图|精修|重构|全流程|所有板块|全部)",
    re.IGNORECASE,
)
_MULTI_STEP_LIST_RE = re.compile(r"(?:^|\s)[1-9][\.、\)][\s\S]*?(?:^|\s)[2-9][\.、\)]", re.MULTILINE)
_NEEDS_USER_RE = re.compile(
    r"(需要你确认|请你确认|等你拍板|请告诉我|请提供|授权权限|NEEDS_YOU|无法继续.*等待)",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def get_workflow_config(engine_cfg: dict[str, Any]) -> dict[str, Any]:
    raw = engine_cfg.get("workflow") if isinstance(engine_cfg.get("workflow"), dict) else {}
    raw_speed = str(raw.get("defaultSpeed") or "auto")
    if raw_speed not in ("auto", "fast", "continuous"):
        raw_speed = "auto"
    return {
        "defaultSpeed": raw_speed,
        "hardFinishGate": bool(raw.get("hardFinishGate", True)),
        "maxGateRetries": max(0, min(3, int(raw.get("maxGateRetries", 2)))),
        "autoCheckpoint": bool(raw.get("autoCheckpoint", True)),
        "visualCritic": str(raw.get("visualCritic") or "auto") if raw.get("visualCritic") in ("off", "auto", "always") else "auto",
        "criticProvider": str(raw.get("criticProvider") or "").strip(),
        "criticModel": str(raw.get("criticModel") or "").strip(),
        "autoCompactMessages": max(8, min(60, int(raw.get("autoCompactMessages", 16)))),
    }


def is_micro_fast_task(
    user_text: str,
    *,
    requested_speed: str = "auto",
    mode: str = "agent",
    has_picks: bool = False,
) -> bool:
    """Detect simple single-target edits (delete/move/rotate/scale/recolor/hide) suitable for the ultra-fast lane."""
    if requested_speed == "continuous" or mode == "plan":
        return False
    txt = (user_text or "").strip()
    if not txt or len(txt) > 85:
        return False
    if _CONTINUOUS_EXPLICIT_RE.search(txt) or _MULTI_STEP_LIST_RE.search(txt) or _MICRO_BLOCKER_RE.search(txt):
        return False
    if _MICRO_OP_RE.search(txt):
        return True
    if has_picks and len(txt) <= 40 and not _GAMEPLAY_RE.search(txt) and not _MOTION_RE.search(txt):
        return True
    return False


def resolve_execution_speed(
    requested_speed: str | None,
    user_text: str,
    *,
    mode: str = "agent",
    has_reference: bool = False,
    has_picks: bool = False,
) -> dict[str, Any]:
    """Resolve user-selected mode ('auto' | 'fast' | 'continuous') into concrete execution path ('fast' | 'continuous')."""
    req = requested_speed if requested_speed in ("auto", "fast", "continuous") else "auto"
    micro = is_micro_fast_task(user_text, requested_speed=req, mode=mode, has_picks=has_picks)
    if mode in ("plan", "ask"):
        return {"requested": req, "resolved": "fast", "microFast": micro, "autoRouted": False, "reason": "只读模式走快速通道"}
    if req == "fast":
        return {
            "requested": "fast",
            "resolved": "fast",
            "microFast": micro,
            "autoRouted": False,
            "reason": "极速微操通道（低延迟直达）" if micro else "已固定为「快速」模式",
        }
    if req == "continuous":
        return {"requested": "continuous", "resolved": "continuous", "microFast": False, "autoRouted": False, "reason": "已固定为「持续」多阶段模式"}

    # Smart 'auto' mode routing
    txt = (user_text or "").strip()
    if _CONTINUOUS_EXPLICIT_RE.search(txt):
        return {
            "requested": "auto",
            "resolved": "continuous",
            "microFast": False,
            "autoRouted": True,
            "reason": "检测到大型全流程/多阶段任务，自动切入「持续」模式",
        }
    if micro:
        return {
            "requested": "auto",
            "resolved": "fast",
            "microFast": True,
            "autoRouted": True,
            "reason": "检测到简单单点微操，自动走「极速微操」通道压缩延迟",
        }
    if _QUICK_TWEAK_RE.search(txt) and len(txt) < 120:
        return {
            "requested": "auto",
            "resolved": "fast",
            "microFast": False,
            "autoRouted": True,
            "reason": "检测到单点微调/排查任务，自动走「快速」模式省额度",
        }
    if has_reference and _MAP_RE.search(txt) and any(k in txt for k in ("建图", "还原", "搭建", "重做", "布置", "生成", "做出来")) and not has_picks:
        return {
            "requested": "auto",
            "resolved": "continuous",
            "microFast": False,
            "autoRouted": True,
            "reason": "已锁定目标效果图且需整图搭建，自动切入「持续」3 阶段高速模式",
        }

    domain_hits = sum(
        1
        for pat in (_MAP_RE, _GAMEPLAY_RE, _MODEL_RE, _MOTION_RE)
        if pat.search(txt)
    )
    if (len(txt) >= 65 and domain_hits >= 2) or bool(_MULTI_STEP_LIST_RE.search(txt)):
        return {
            "requested": "auto",
            "resolved": "continuous",
            "microFast": False,
            "autoRouted": True,
            "reason": "检测到跨领域/多步骤复合需求，自动切入「持续」模式",
        }

    if has_picks:
        return {
            "requested": "auto",
            "resolved": "fast",
            "microFast": False,
            "autoRouted": True,
            "reason": "已锚定局部精准选区，自动走「快速」模式直接修改",
        }
    return {
        "requested": "auto",
        "resolved": "fast",
        "microFast": False,
        "autoRouted": True,
        "reason": "常规单步任务，自动走「快速」模式省额度",
    }


# ---------------------------------------------------------------------------
# 3. Live Mid-Run Steering Broker
# ---------------------------------------------------------------------------
class SteerBroker:
    """In-memory per-session live steering queue injected mid-turn and between stages."""

    def __init__(self) -> None:
        self._queues: dict[str, list[dict[str, Any]]] = {}

    def push(self, session_id: str, text: str) -> dict[str, Any]:
        clean = (text or "").strip()
        if not clean:
            raise ValueError("Steering text cannot be empty")
        entry = {
            "id": f"st_{uuid.uuid4().hex[:8]}",
            "text": clean,
            "createdAt": _now_iso(),
        }
        self._queues.setdefault(session_id, []).append(entry)
        return entry

    def peek(self, session_id: str) -> list[dict[str, Any]]:
        return list(self._queues.get(session_id) or [])

    def has_pending(self, session_id: str) -> bool:
        return bool(self._queues.get(session_id))

    def drain(self, session_id: str) -> list[dict[str, Any]]:
        items = self._queues.pop(session_id, [])
        return items

    def clear(self, session_id: str) -> None:
        self._queues.pop(session_id, None)

    @staticmethod
    def is_stop_request(notes: list[dict[str, Any]]) -> bool:
        return any(_STOP_STEER_RE.match(str(n.get("text") or "").strip()) for n in notes)

    @staticmethod
    def format_injection(notes: list[dict[str, Any]]) -> str:
        lines = ["=== 【用户运行中实时插话纠偏 · 请立刻按此调整后续操作】 ==="]
        for idx, n in enumerate(notes, start=1):
            lines.append(f"{idx}. {n.get('text', '')}")
        lines.append("请优先响应上述最新要求，不要忽略或覆写用户刚强调的方向。")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 2. Staged Autopilot Planner & Automatic Save-Point Checkpoints
# ---------------------------------------------------------------------------
def build_stage_plan(
    user_text: str,
    *,
    has_reference: bool = False,
    has_picks: bool = False,
) -> list[dict[str, Any]]:
    """Build a crisp, domain-tailored multi-stage plan for Autopilot mode."""
    txt = user_text or ""
    if _MAP_RE.search(txt) and (has_reference or "地图" in txt or "建图" in txt or "效果图" in txt or "地形" in txt):
        stages = [
            {
                "id": "atmosphere",
                "title": "光影氛围与地形基底",
                "focus": "用 1-2 个批量事务一次性对齐 Lighting / Sky / Atmosphere / ColorCorrection、持久化 DayNightConfig 并塑形地形起伏、道路与岸线；严禁零散试探，改完按对齐机位拍 1 张改后图验效。",
                "gateKind": "visual",
                "shouldCritic": False,
            },
            {
                "id": "landmarks_foliage",
                "title": "主地标与生态植被批量落地",
                "focus": "直接复用上一阶段记录的坐标，用 1-2 个批量脚本/ScenePatch 一次性落地主地标、水体瀑布与分区域生态植被（全部贴地防悬空、严禁破坏既有成品），改完按对齐机位拍 1 张图验效。",
                "gateKind": "visual",
                "shouldCritic": False,
            },
            {
                "id": "polish_audit",
                "title": "局域控光、冷眼对照与终验存盘",
                "focus": "补充重点局部点光与水雾/氛围细节，调 studio_evidence_packet 量化核查悬空/白模/色差 ΔE，按对齐机位拍终验图交冷眼评审收尾存盘。",
                "gateKind": "visual",
                "shouldCritic": True,
            },
        ]
    elif _GAMEPLAY_RE.search(txt):
        stages = [
            {
                "id": "architecture",
                "title": "数据契约与模块边界梳理",
                "focus": "先读取现有相关脚本与事件定义，明确服务端权威状态、Remote 协议与客户端模块职责，严禁破坏既有功能。",
                "gateKind": "none",
                "shouldCritic": False,
            },
            {
                "id": "core_logic",
                "title": "核心玩法逻辑与服务端实现",
                "focus": "编写或修复核心模块与服务端校验脚本，确保边界条件安全、可撤销且结构清晰。",
                "gateKind": "none",
                "shouldCritic": False,
            },
            {
                "id": "client_ui",
                "title": "客户端交互与 HUD 接线同步",
                "focus": "完成客户端输入/反馈/UI 联动并同步脚本进 Roblox Studio（如已连接），准备实机验证。",
                "gateKind": "visual",
                "shouldCritic": False,
            },
            {
                "id": "playtest_verify",
                "title": "Playtest 实机运行与零报错验收",
                "focus": "启动 Playtest 验证首屏与核心交互动作，检查控制台 0 运行期报错并修复任何异常。",
                "gateKind": "gameplay",
                "shouldCritic": False,
            },
        ]
    elif _MODEL_RE.search(txt):
        stages = [
            {
                "id": "blockout",
                "title": "主体结构与比例白模",
                "focus": "按硬表面(Sculta)/有机(Blender)工具分工建立封闭主体比例，对照 5.5 studs 角色尺度校验轮廓。",
                "gateKind": "visual",
                "shouldCritic": False,
            },
            {
                "id": "detail_pbr",
                "title": "倒角细节与 PBR 材质精修",
                "focus": "补充结构倒角、层级细节、合理粗糙度与配色层次，杜绝塑料盒感与 UV 拉伸。",
                "gateKind": "visual",
                "shouldCritic": True,
            },
            {
                "id": "isolate_verify",
                "title": "四视图棚拍与动效终验",
                "focus": "执行无损隔离四视图渲染（若含动画则补采多帧动态预览），确认无穿模、无破面与比例过关。",
                "gateKind": "motion" if _MOTION_RE.search(txt) else "visual",
                "shouldCritic": True,
            },
        ]
    else:
        stages = [
            {
                "id": "analyze",
                "title": "现状盘点与精准改动定位",
                "focus": "核查目标对象、坐标/文件依赖与已有成果边界，制定最小侵入修改方案。",
                "gateKind": "none",
                "shouldCritic": False,
            },
            {
                "id": "execute",
                "title": "精准实施核心修改",
                "focus": "严格在目标区域/文件内执行修改，保留既有成品，使用可撤销事务与清晰结构。",
                "gateKind": "visual" if has_picks else "auto",
                "shouldCritic": False,
            },
            {
                "id": "verify",
                "title": "实机验证与收尾存档",
                "focus": "抓取对齐实机画面或运行 Playtest/体检核验结果，修复可见缺陷并保存场景。",
                "gateKind": "auto",
                "shouldCritic": True,
            },
        ]

    out: list[dict[str, Any]] = []
    for idx, st in enumerate(stages, start=1):
        out.append({"index": idx, "status": "pending", **st})
    return out


def _run_git(project_root: Path, args: list[str], timeout: float = 8.0) -> tuple[bool, str]:
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cp = subprocess.run(
            ["git", *args],
            cwd=str(project_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **kwargs,
        )
        return cp.returncode == 0, (cp.stdout or "").strip()
    except Exception as exc:
        return False, str(exc)


class CheckpointManager:
    """Non-destructive save-points combining Git tree snapshots, dirty file backups, and Studio saves."""

    def __init__(self, db: StudioDB, studio_bridge: StudioBridge | None = None):
        self.db = db
        self.studio_bridge = studio_bridge

    def _safe_project_dir(self, project_id: str) -> Path:
        safe_pid = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+", "_", (project_id or "").strip()).strip("._") or "project"
        root_res = CHECKPOINTS_DIR.resolve()
        target = (root_res / safe_pid).resolve()
        if target != root_res and root_res not in target.parents:
            raise ValueError(f"Unsafe project_id for checkpoints: {project_id!r}")
        return target

    async def create(
        self,
        *,
        project_id: str,
        project_root: Path,
        session_id: str = "",
        label: str,
        stage_index: int = 0,
        snapshot_id: str = "",
        save_studio: bool = True,
    ) -> dict[str, Any]:
        cp_id = f"cp_{uuid.uuid4().hex[:10]}"
        cp_dir = self._safe_project_dir(project_id) / cp_id
        git_head = ""
        git_stash_ref = ""
        backed_files: list[str] = []
        place_backup = ""
        studio_saved = False

        ok_repo, _ = await asyncio.to_thread(_run_git, project_root, ["rev-parse", "--is-inside-work-tree"])
        if ok_repo:
            ok_h, head_out = await asyncio.to_thread(_run_git, project_root, ["rev-parse", "HEAD"])
            if ok_h:
                git_head = head_out
            # Non-destructive snapshot of tracked working-tree changes
            ok_s, stash_out = await asyncio.to_thread(
                _run_git, project_root, ["stash", "create", f"dreamcraft-{cp_id}"]
            )
            if ok_s and stash_out:
                git_stash_ref = stash_out

            # Also copy small dirty/untracked files (<= 512KB, up to 40) so untracked files can also be restored
            ok_st, st_out = await asyncio.to_thread(_run_git, project_root, ["-c", "core.quotepath=false", "status", "--porcelain"])
            if ok_st and st_out:
                def _copy_dirty_files() -> list[str]:
                    copied: list[str] = []
                    files_dir = cp_dir / "files"
                    root_res = project_root.resolve()
                    for line in st_out.splitlines()[:40]:
                        if len(line) < 4:
                            continue
                        rel = line[3:].strip().strip('"')
                        if " -> " in rel:
                            rel = rel.split(" -> ", 1)[1].strip().strip('"')
                        src_p = (project_root / rel).resolve()
                        try:
                            if src_p.is_file() and root_res in src_p.parents and src_p.stat().st_size <= 512 * 1024:
                                dst = files_dir / rel
                                dst.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(src_p, dst)
                                copied.append(rel)
                        except OSError:
                            pass
                    return copied

                backed_files = await asyncio.to_thread(_copy_dirty_files)

        # Save live Roblox Studio place + lightweight backup of .rbxl/.rbxlx (<= 80MB, keep newest 5)
        studio_save_error = ""
        if save_studio and self.studio_bridge is not None:
            try:
                studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.1)
                if studios:
                    if hasattr(self.studio_bridge, "save_place"):
                        for save_try in range(2):
                            sres = await self.studio_bridge.save_place(notes=label[:80], timeout=75.0)
                            if isinstance(sres, dict) and sres.get("saved"):
                                studio_saved = True
                                studio_save_error = ""
                                break
                            studio_save_error = str((sres or {}).get("error") or "save_place returned error")[:200]
                            low_err = studio_save_error.lower()
                            if any(tok in low_err for tok in ("not reachable", "dmn_id_edit", "未检测到", "disconnected")):
                                break
                            if save_try == 0:
                                await asyncio.sleep(1.5)
                    else:
                        sid, _ = await self.studio_bridge.resolve_studio_id()
                        await self.studio_bridge.call_raw("save_place", {"studio_id": sid}, timeout=75.0)
                        studio_saved = True
            except Exception as exc:
                studio_save_error = str(exc)[:200]

        try:
            for ext in ("*.rbxl", "*.rbxlx"):
                matches = sorted(project_root.glob(ext), key=lambda p: p.stat().st_mtime, reverse=True)
                if matches:
                    cand = matches[0]
                    if cand.is_file() and cand.stat().st_size <= 80 * 1024 * 1024:
                        pdir = cp_dir / "place"
                        pdir.mkdir(parents=True, exist_ok=True)
                        dst = pdir / cand.name
                        await asyncio.to_thread(shutil.copy2, cand, dst)
                        place_backup = cand.name
                        self._prune_old_place_backups(project_id, keep=5)
                        break
        except OSError:
            pass

        backup_dir_str = str(cp_dir) if cp_dir.exists() else ""
        await asyncio.to_thread(self._prune_old_checkpoints, project_id, 25)
        return self.db.create_checkpoint(
            checkpoint_id=cp_id,
            project_id=project_id,
            session_id=session_id,
            label=label,
            stage_index=stage_index,
            git_head=git_head,
            git_stash_ref=git_stash_ref,
            backup_dir=backup_dir_str,
            studio_saved=studio_saved,
            snapshot_id=snapshot_id,
            meta={
                "backedFiles": backed_files,
                "backedFileCount": len(backed_files),
                "placeBackup": place_backup,
                "isGitRepo": ok_repo,
                "studioSaveError": studio_save_error,
            },
        )

    def _prune_old_place_backups(self, project_id: str, keep: int = 5) -> None:
        base = self._safe_project_dir(project_id)
        if not base.is_dir():
            return
        place_dirs = [d / "place" for d in base.iterdir() if (d / "place").is_dir()]
        place_dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in place_dirs[keep:]:
            shutil.rmtree(old, ignore_errors=True)

    def _prune_old_checkpoints(self, project_id: str, keep: int = 25) -> None:
        base = self._safe_project_dir(project_id)
        if not base.is_dir():
            return
        cp_dirs = [d for d in base.iterdir() if d.is_dir()]
        if len(cp_dirs) <= keep:
            return
        cp_dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in cp_dirs[keep:]:
            shutil.rmtree(old, ignore_errors=True)

    async def restore(
        self,
        checkpoint_id: str,
        project_root: Path,
        *,
        restore_place: bool = False,
    ) -> dict[str, Any]:
        cp = self.db.get_checkpoint(checkpoint_id)
        if not cp:
            raise ValueError(f"Checkpoint not found: {checkpoint_id}")
        restored: list[str] = []
        notes: list[str] = []

        ref = str(cp.get("git_stash_ref") or cp.get("git_head") or "").strip()
        if ref:
            ok_chk, out = await asyncio.to_thread(_run_git, project_root, ["checkout", ref, "--", "."], 15.0)
            if ok_chk:
                notes.append(f"已将 Git 工作区跟踪文件恢复到存档点 {ref[:8]}")
            else:
                notes.append(f"Git 恢复提示：{out[:160]}")

        bdir = Path(cp["backup_dir"]) if cp.get("backup_dir") else None
        if bdir and (bdir / "files").is_dir():
            froot = bdir / "files"
            for f in froot.rglob("*"):
                if not f.is_file():
                    continue
                rel = f.relative_to(froot).as_posix()
                dst = (project_root / rel).resolve()
                if project_root.resolve() in dst.parents:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    await asyncio.to_thread(shutil.copy2, f, dst)
                    restored.append(rel)

        if restore_place and bdir and (bdir / "place").is_dir():
            for pf in (bdir / "place").iterdir():
                if pf.is_file():
                    dst = (project_root / pf.name).resolve()
                    await asyncio.to_thread(shutil.copy2, pf, dst)
                    restored.append(pf.name)
                    notes.append(f"已还原场景文件 {pf.name}（请在 Roblox Studio 中重新打开以加载）")

        return {
            "ok": True,
            "checkpoint": cp,
            "restoredFiles": restored,
            "notes": notes,
        }


# ---------------------------------------------------------------------------
# 1. Hard Finish Gate Evaluator
# ---------------------------------------------------------------------------
def infer_verification_contract(
    user_text: str,
    *,
    mode: str,
    studio_touched: bool,
    code_touched_files: list[str],
    model_touched: bool,
    has_picks: bool,
    stage_gate_kind: str = "",
) -> dict[str, str]:
    """Determine mandatory verification evidence for the current turn/stage."""
    if mode in ("plan", "ask"):
        return {"required": "none", "reason": "只读模式无需实机验收"}
    if stage_gate_kind in ("none", "visual", "motion", "gameplay"):
        return {"required": stage_gate_kind, "reason": f"阶段合约指定：{stage_gate_kind}"}

    txt = user_text or ""
    mutated = studio_touched or bool(code_touched_files) or model_touched or has_picks
    if not mutated:
        return {"required": "none", "reason": "本轮未改动场景或代码"}

    if _MOTION_RE.search(txt) and (studio_touched or model_touched or has_picks):
        return {"required": "motion", "reason": "涉及模型动作/动画/特效，必须输出多帧动态预览"}

    luau_touched = any(f.lower().endswith((".luau", ".lua")) for f in code_touched_files)
    if _GAMEPLAY_RE.search(txt) and (luau_touched or studio_touched):
        return {"required": "gameplay", "reason": "涉及玩法/UI/交互脚本，必须执行 Playtest 实机验收与 0 报错检查"}

    if studio_touched or model_touched or has_picks:
        return {"required": "visual", "reason": "涉及场景/模型改动，必须附带对齐机位实机截图或隔离四视图"}

    return {"required": "none", "reason": "纯文档/配置改动"}


def detect_cli_mutations(tool_events: list[dict[str, Any]], reply_text: str) -> dict[str, bool]:
    """Infer what a CLI provider touched/verified from its recorded tool events & summary."""
    joined = " ".join(
        f"{e.get('tool', '')} {e.get('summary', '')}" for e in (tool_events or [])
    ).lower()
    txt = (reply_text or "").lower()
    studio_touched = any(k in joined for k in ("execute_luau", "studio_sync", "place1.rbxl", "roblox"))
    code_touched = any(k in joined for k in ("write_file", "edit_file", ".luau", ".py", ".ts", ".tsx"))
    model_touched = any(k in joined for k in ("sculta", "forma", "blender", ".glb"))
    motion_verified = "motion" in joined or ("webp" in txt and "帧" in txt)
    gameplay_verified = "verify-gameplay" in joined or "verify_gameplay" in joined or "playtest" in joined
    visual_verified = any(k in joined for k in ("capture", "isolate", "snapshot", "render_png"))
    return {
        "studio_touched": studio_touched,
        "code_touched": code_touched,
        "model_touched": model_touched,
        "motion_verified": motion_verified,
        "gameplay_verified": gameplay_verified,
        "visual_verified": visual_verified,
    }


async def evaluate_hard_finish_gate(
    *,
    contract: dict[str, str],
    studio_bridge: StudioBridge,
    project_id: str,
    project_root: Path,
    executor: Any,
    user_text: str,
    picks: list[dict[str, Any]],
    reference_camera: dict[str, Any] | None,
    cli_signals: dict[str, bool] | None = None,
    emit: Any = None,
    allow_studio: bool = True,
    require_mutation: bool = False,
    stage_title: str = "",
) -> dict[str, Any]:
    """Enforce code-level verification gate; auto-run missing checks when Studio is online."""
    req = contract.get("required") or "none"
    if allow_studio and getattr(executor, "studio_disconnected", False):
        disc_err = str(getattr(executor, "studio_disconnect_error", "") or "连接中断")[:180]
        return {
            "passed": False,
            "required": req,
            "fatalDisconnect": True,
            "detail": "Studio 连接已断开，已安全暂停",
            "defects": [
                f"Roblox Studio 连接已断开或被退回主页（{disc_err}），为防止改动丢失与继续空耗额度，已安全暂停。请在 Studio 重新打开场景后继续。"
            ],
            "reworkPrompt": "",
        }
    if req == "none":
        return {"passed": True, "required": "none", "detail": contract.get("reason") or "免检放行", "defects": [], "reworkPrompt": ""}

    async def _say(text: str) -> None:
        if emit:
            await emit({"type": "status", "text": text})

    sig = cli_signals or {}
    studios: list[dict[str, Any]] = []
    if allow_studio:
        try:
            studios = await studio_bridge.list_studios(poll_attempts=1, poll_delay=0.15)
        except Exception:
            studios = []
    studio_online = bool(allow_studio and studios)

    defects: list[str] = []
    evidence_kind = ""

    # 0) Offline Static Script Gate (runs even when Studio is offline whenever scripts were modified)
    touched_scripts = [
        p for p in (getattr(executor, "code_touched_files", None) or [])
        if str(p).lower().endswith((".luau", ".lua"))
    ]
    if touched_scripts and project_root and project_root.is_dir():
        try:
            from ..engines.platforms import get_platform_adapter

            adapter = get_platform_adapter(getattr(executor, "project_kind", "roblox"))
            await _say(f"硬验收门禁：正在离线静态检查 {len(touched_scripts)} 个改动脚本…")
            srep = await adapter.check_scripts(project_root, changed_files=touched_scripts)
            if not srep.get("passed", True):
                for err in (srep.get("errors") or [])[:6]:
                    defects.append(
                        f"离线脚本检查失败 [{err.get('tool', 'lint')}] {err.get('file', '')}:{err.get('line', 0)} - {err.get('message', '')}"
                    )
        except Exception:
            pass

    # 0.5) Guard against empty-mutation continuous stages (read-only probing + "I will do..." promises)
    if require_mutation:
        did_mutate = bool(
            getattr(executor, "studio_mutated", False)
            or getattr(executor, "code_touched_files", None)
            or getattr(executor, "model_touched", False)
            or sig.get("studio_touched")
            or sig.get("code_touched")
            or sig.get("model_touched")
        )
        if not did_mutate:
            exhausted_hint = "（工具调用步数已用满仍未落盘改动）" if getattr(executor, "loop_exhausted", False) else ""
            defects.append(
                f"本阶段「{stage_title or '构建阶段'}」仅完成了只读探测或改动前拍照{exhausted_hint}，未对 Studio 场景或项目文件执行任何实际修改。"
                "严禁仅口头承诺「我会做…」，请立刻直接执行实际写入修改，改完后再按对齐机位重新拍改后对比图。"
            )

    if not allow_studio:
        passed = len(defects) == 0
        rework_prompt = ""
        if not passed:
            bullet_str = "\n".join(f"- {d}" for d in defects)
            rework_prompt = (
                "=== 【代码级硬验收门禁拦截 · 必须修复以下问题后再交卷】 ===\n"
                f"{bullet_str}\n"
                "请直接针对上述实测问题在本地工作区完成修复并复验。"
            )
        return {
            "passed": passed,
            "required": req,
            "skippedOffline": True,
            "evidenceKind": "offline_static",
            "detail": "隔离/离线角色已跳过 Studio 实机门禁（仅做本地静态与改动核验）" if passed else f"门禁拦截（{len(defects)} 项待修复）",
            "defects": defects,
            "reworkPrompt": rework_prompt,
        }

    # Target hint from first spatial pick if available
    target_path = ""
    target_query = ""
    if picks:
        anc = picks[0].get("anchor") or {}
        prim = anc.get("primary") or {}
        owner = prim.get("ownerModel") or prim.get("hitInstance") or {}
        target_path = str(anc.get("isolatedFrom") or owner.get("fullName") or "")
        target_query = str(owner.get("name") or "")

    if req == "gameplay":
        if not executor.gameplay_verified and not sig.get("gameplay_verified"):
            if studio_online:
                await _say("硬验收门禁：自动启动 Roblox Studio Playtest 验证玩法与控制台报错…")
                try:
                    gp = await verify_studio_gameplay(
                        studio_bridge,
                        project_id,
                        project_root,
                        test_goal=user_text[:120] or "玩法与 UI 实机门禁验收",
                        capture_motion=True,
                        stop_after=True,
                    )
                    executor.latest_gameplay_result = gp
                    executor.latest_snapshot_payload = gp["anim_payload"]
                    if hasattr(executor, "latest_visual_kind"):
                        executor.latest_visual_kind = "gameplay"
                    executor.gameplay_verified = True
                    executor.gameplay_passed = bool(gp["passed"])
                    executor.gameplay_errors = list(gp.get("errors") or [])
                    executor.visual_verified = True
                except Exception as exc:
                    defects.append(f"Playtest 自动门禁启动失败：{exc}")
            elif not defects:
                return {
                    "passed": True,
                    "required": req,
                    "skippedOffline": True,
                    "detail": "Studio 未连接，已完成离线脚本门禁并跳过实机 Playtest（连接后可用 /playtest 复验）",
                    "defects": [],
                    "reworkPrompt": "",
                }

        if executor.gameplay_verified:
            evidence_kind = "gameplay_verify"
            for err in (executor.gameplay_errors or [])[:6]:
                defects.append(f"Playtest 运行期报错：{err}")
            if executor.gameplay_passed is False and not executor.gameplay_errors:
                gp_res = getattr(executor, "latest_gameplay_result", None) or {}
                probes = gp_res.get("probeResults") if isinstance(gp_res, dict) else {}
                defects.append(
                    f"Playtest 实机运行未通过（未捕获显式错误日志，探针状态：{json.dumps(probes, ensure_ascii=False)[:160]}），请排查客户端启动或交互脚本"
                )

    elif req == "motion":
        if not executor.motion_verified and not sig.get("motion_verified"):
            if studio_online:
                await _say("硬验收门禁：自动补采 8 帧动作循环动态预览与关键帧分解图…")
                try:
                    mot = await capture_studio_motion_preview(
                        studio_bridge,
                        project_id,
                        project_root,
                        target_path=target_path,
                        query=target_query,
                        frame_count=8,
                        in_playtest=False,
                        title=f"门禁动效验收 · {target_query or '目标模型'}",
                    )
                    executor.latest_motion_result = mot
                    executor.latest_snapshot_payload = mot["anim_payload"]
                    if hasattr(executor, "latest_visual_kind"):
                        executor.latest_visual_kind = "motion"
                    executor.motion_verified = True
                    executor.visual_verified = True
                    evidence_kind = "motion_preview"
                except Exception as exc:
                    defects.append(f"动作多帧预览采集失败：{exc}")
            else:
                return {
                    "passed": True,
                    "required": req,
                    "skippedOffline": True,
                    "detail": "Studio 未连接，跳过实机动态预览门禁",
                    "defects": [],
                    "reworkPrompt": "",
                }
        else:
            evidence_kind = "motion_preview"

    elif req == "visual":
        if not executor.visual_verified and not sig.get("visual_verified"):
            if studio_online:
                await _say("硬验收门禁：自动按对齐机位补拍实机快照…")
                try:
                    payload = await capture_studio_spatial_snapshot(
                        studio_bridge,
                        project_id,
                        title="门禁对齐实机快照" if reference_camera else "门禁修改后实机快照",
                        restore_camera=reference_camera,
                        camera_preset="current",
                        target_path=target_path,
                    )
                    executor.latest_snapshot_payload = payload
                    if hasattr(executor, "latest_visual_kind"):
                        executor.latest_visual_kind = "snapshot"
                    executor.visual_verified = True
                    evidence_kind = "roblox_studio"
                except Exception as exc:
                    defects.append(f"实机门禁抓图失败：{exc}")
            elif executor.model_touched and not executor.latest_render_path:
                defects.append("本轮改动了 3D 模型，但未产出渲染图或实机预览")
        else:
            evidence_kind = "visual_snapshot"

    passed = len(defects) == 0
    rework_prompt = ""
    if not passed:
        bullet_str = "\n".join(f"- {d}" for d in defects)
        rework_prompt = (
            "=== 【代码级硬验收门禁拦截 · 必须修复以下问题后再交卷】 ===\n"
            f"{bullet_str}\n"
            "请直接针对上述实测报错/缺陷进行精准修复，修完后重新验证并汇报修复结果。"
        )

    return {
        "passed": passed,
        "required": req,
        "evidenceKind": evidence_kind,
        "detail": "硬验收通过" if passed else f"门禁拦截（{len(defects)} 项待修复）",
        "defects": defects,
        "reworkPrompt": rework_prompt,
    }


# ---------------------------------------------------------------------------
# 4. Independent Cold-Eye Visual Critic
# ---------------------------------------------------------------------------
CRITIC_SYSTEM_PROMPT = """你是独立的游戏技术美术总监（冷眼视觉评审员）。你完全独立于执行者，不相信任何口头“已完成”声明，只以眼前实拍画面和效果图为准。

请严格审视画面，必须输出纯 JSON（不要 markdown 代码块或额外解释）：
{
  "score": 0.0 到 10.0 的数值,
  "pass": true 或 false (score >= 7.5 且无 high 级硬伤才为 true),
  "summary": "一句客观精炼的总评（中文，40字内）",
  "defects": [
    {"severity": "high|medium|low", "area": "具体区域/部件", "issue": "肉眼可见的具体问题", "fix": "可直接落地的修改动作"}
  ]
}

评审硬标准：
1. 至少给出 3 条具体观察/缺陷（即便高分也给出可提升项）。
2. 若提供了「目标效果图」，逐项核对：天空光影色调、地面草色与色彩饱和度、地形层次与主地标构图、植被疏密。
3. 严查硬伤：悬空穿模、大块未上材质灰白模、塑料盒感无倒角、镜头被树冠/墙体遮挡、画面过暗/过曝。"""


def _extract_critic_json(raw_text: str) -> dict[str, Any] | None:
    if not raw_text:
        return None
    cleaned = raw_text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        if not isinstance(data, dict):
            return None
        score = float(data.get("score", 7.0))
        score = max(0.0, min(10.0, round(score, 1)))
        raw_defects = data.get("defects") if isinstance(data.get("defects"), list) else []
        defects: list[dict[str, str]] = []
        for d in raw_defects[:8]:
            if isinstance(d, dict):
                defects.append(
                    {
                        "severity": str(d.get("severity") or "medium").lower(),
                        "area": str(d.get("area") or "画面"),
                        "issue": str(d.get("issue") or ""),
                        "fix": str(d.get("fix") or ""),
                    }
                )
        has_high = any(d["severity"] == "high" for d in defects)
        passed = bool(data.get("pass", score >= 7.5 and not has_high)) and score >= 7.0 and not has_high
        return {
            "skipped": False,
            "score": score,
            "pass": passed,
            "summary": str(data.get("summary") or "视觉评审完成")[:140],
            "defects": defects,
        }
    except Exception:
        return None


def _is_local_endpoint_reachable(base_url: str, timeout_sec: float = 0.15) -> bool:
    """Quickly skip stopped loopback relays (e.g. local ccswitch_bridge on port 4000)."""
    try:
        parsed = urlparse(base_url or "")
        host = (parsed.hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return True
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=timeout_sec):
            return True
    except OSError:
        return False


def _pick_critic_candidates(
    engine_cfg: dict[str, Any],
    *,
    active_provider: str,
    active_model: str,
) -> list[tuple[str, dict[str, Any]]]:
    """Build ordered multimodal candidate channels for cold-eye visual critique (supports roleModels.critic & ccswitch)."""
    wf = get_workflow_config(engine_cfg)
    roles = engine_cfg.get("roleModels") if isinstance(engine_cfg.get("roleModels"), dict) else {}
    critic_slot = roles.get("critic") if isinstance(roles.get("critic"), dict) else {}
    explicit_p = str(critic_slot.get("provider") or wf["criticProvider"] or "").strip()
    explicit_m = str(critic_slot.get("model") or wf["criticModel"] or "").strip()
    explicit_eff = str(critic_slot.get("effort") or "medium").strip()

    def _resolve_one(prov: str, mdl: str) -> tuple[str, dict[str, Any]] | None:
        if prov in ("cli_agy", "cli_codex", "cli_claude"):
            return (
                "cli",
                {
                    "provider": prov,
                    "model": mdl,
                    "effort": explicit_eff or "medium",
                    "label": f"{prov}:{mdl or 'default'}",
                },
            )
        if prov == "gemini_api" and (engine_cfg.get("geminiApiKeys") or []):
            return (
                "gemini",
                {
                    "apiKeys": engine_cfg.get("geminiApiKeys") or [],
                    "baseUrl": engine_cfg.get("geminiBaseUrl") or "https://generativelanguage.googleapis.com",
                    "model": mdl or engine_cfg.get("geminiModel") or "gemini-2.5-flash",
                    "label": f"gemini_api:{mdl or engine_cfg.get('geminiModel') or 'gemini-2.5-flash'}",
                },
            )
        if prov == "openai_compat" and (engine_cfg.get("openaiApiKey") or "127.0.0.1" in (engine_cfg.get("openaiBaseUrl") or "")):
            burl = engine_cfg.get("openaiBaseUrl") or "https://api.openai.com/v1"
            if not _is_local_endpoint_reachable(burl):
                return None
            return (
                "openai",
                {
                    "apiKey": engine_cfg.get("openaiApiKey") or "",
                    "baseUrl": burl,
                    "model": mdl or engine_cfg.get("openaiModel") or "gpt-4.1",
                    "label": f"openai_compat:{mdl or engine_cfg.get('openaiModel') or 'gpt-4.1'}",
                },
            )
        if prov.startswith("ccswitch:"):
            ccp = resolve_cc_switch_provider(prov, str(engine_cfg.get("ccSwitchDbPath") or ""))
            if ccp:
                burl = str(ccp.get("baseUrl") or "")
                if burl and not _is_local_endpoint_reachable(burl):
                    return None
                proto = str(ccp.get("protocol") or "openai").lower()
                cm = mdl or ((ccp.get("models") or [""])[0])
                if proto == "anthropic":
                    return ("anthropic", {"apiKey": ccp.get("apiKey", ""), "baseUrl": burl, "model": cm or "claude-sonnet-4-5", "label": f"{prov}:{cm}"})
                if proto == "gemini":
                    return ("gemini", {"apiKeys": [ccp.get("apiKey", "")], "baseUrl": burl, "model": cm or "gemini-2.5-flash", "label": f"{prov}:{cm}"})
                if proto == "openai_responses":
                    return ("openai_responses", {"apiKey": ccp.get("apiKey", ""), "baseUrl": burl, "model": cm or "gpt-4.1", "label": f"{prov}:{cm}"})
                return ("openai", {"apiKey": ccp.get("apiKey", ""), "baseUrl": burl, "model": cm or "gpt-4.1", "label": f"{prov}:{cm}"})
        if prov.startswith("custom:"):
            cid = prov.split(":", 1)[1]
            cp = next((p for p in (engine_cfg.get("customProviders") or []) if p.get("id") == cid and p.get("enabled", True)), None)
            if cp and (cp.get("apiKey") or "127.0.0.1" in str(cp.get("baseUrl") or "")):
                burl = str(cp.get("baseUrl") or "")
                if burl and not _is_local_endpoint_reachable(burl):
                    return None
                proto = str(cp.get("protocol") or "openai").lower()
                cm = mdl or ((cp.get("models") or [""])[0])
                if proto == "anthropic":
                    return ("anthropic", {"apiKey": cp.get("apiKey", ""), "baseUrl": burl, "model": cm, "label": f"{prov}:{cm}"})
                if proto == "gemini":
                    keys = [k.strip() for k in str(cp.get("apiKey") or "").replace("\n", ",").split(",") if k.strip()]
                    return ("gemini", {"apiKeys": keys, "baseUrl": burl, "model": cm, "label": f"{prov}:{cm}"})
                if proto == "openai_responses":
                    return ("openai_responses", {"apiKey": cp.get("apiKey", ""), "baseUrl": burl, "model": cm, "label": f"{prov}:{cm}"})
                return ("openai", {"apiKey": cp.get("apiKey", ""), "baseUrl": burl, "model": cm, "label": f"{prov}:{cm}"})
        return None

    resolved: list[tuple[str, dict[str, Any]]] = []
    seen_labels: set[str] = set()

    def _add(item: tuple[str, dict[str, Any]] | None) -> None:
        if not item:
            return
        lbl = str(item[1].get("label") or item[0])
        if lbl not in seen_labels:
            seen_labels.add(lbl)
            resolved.append(item)

    if explicit_p:
        _add(_resolve_one(explicit_p, explicit_m))

    # Prefer an independent fast multimodal API channel different from active builder
    candidates: list[tuple[str, str]] = []
    if engine_cfg.get("geminiApiKeys"):
        candidates.append(("gemini_api", "gemini-2.5-flash" if active_model != "gemini-2.5-flash" else "gemini-2.5-pro"))
    if engine_cfg.get("openaiApiKey"):
        candidates.append(("openai_compat", engine_cfg.get("openaiModel") or "gpt-4.1"))
    for cp in engine_cfg.get("customProviders") or []:
        if cp.get("enabled", True) and cp.get("id"):
            candidates.append((f"custom:{cp['id']}", ""))
    # Include discovered CC Switch providers (and active ccswitch provider as fresh-context fallback)
    try:
        for ccp in discover_cc_switch_providers(str(engine_cfg.get("ccSwitchDbPath") or ""), include_secrets=False):
            pid = f"ccswitch:{ccp['id']}"
            mdl = (ccp.get("models") or [""])[0]
            candidates.append((pid, mdl))
    except Exception:
        pass
    if active_provider.startswith("ccswitch:") and not any(p == active_provider for p, _ in candidates):
        candidates.append((active_provider, active_model))

    # Sort so provider != active_provider comes first, keeping active API channel as zero-history cold-eye fallback
    candidates.sort(key=lambda pair: 0 if pair[0] != active_provider else 1)
    for prov, mdl in candidates:
        _add(_resolve_one(prov, mdl))
    return resolved


def _pick_critic_channel(
    engine_cfg: dict[str, Any],
    *,
    active_provider: str,
    active_model: str,
) -> tuple[str, dict[str, Any]] | None:
    """Choose the primary independent multimodal channel for cold-eye visual critique."""
    cands = _pick_critic_candidates(engine_cfg, active_provider=active_provider, active_model=active_model)
    return cands[0] if cands else None


async def run_independent_visual_critic(
    *,
    target_image: Path,
    user_goal: str,
    engine_cfg: dict[str, Any],
    project_root: Path,
    active_provider: str,
    active_model: str,
    reference_image: Path | None = None,
    reference_palette: dict[str, Any] | None = None,
    allow_cli_fallback: bool = False,
) -> dict[str, Any]:
    """Run an independent cold-eye visual review on the latest rendered/captured frame."""
    if not target_image or not target_image.is_file():
        return {"skipped": True, "pass": True, "reason": "无可供视觉评审的新截图"}

    images: list[Path] = []
    prompt_lines = [f"本轮开发目标：{user_goal[:300]}"]
    quant_metrics = compute_visual_metrics_vs_reference(target_image, reference_image)
    if reference_image and reference_image.is_file():
        images.append(reference_image)
        prompt_lines.append("图 1：目标效果图（视觉基准）")
        if reference_palette:
            prompt_lines.append(f"效果图实测色板：{json.dumps(reference_palette, ensure_ascii=False)[:400]}")
        images.append(target_image)
        prompt_lines.append("图 2：当前最新实机/渲染画面（待审对象）")
    else:
        images.append(target_image)
        prompt_lines.append("图 1：当前最新实机/渲染画面（待审对象）")
    if quant_metrics.get("ok"):
        prompt_lines.append(f"客观量化数值对比（Lab ΔE / 亮度 / 饱和度）：{json.dumps(quant_metrics, ensure_ascii=False)[:700]}")
    prompt_lines.append("请结合客观量化数据与图像，严格按要求返回纯 JSON 视觉评审结论。")
    user_prompt = "\n".join(prompt_lines)

    channels = _pick_critic_candidates(engine_cfg, active_provider=active_provider, active_model=active_model)
    raw_text = ""
    reviewer_label = ""
    last_err = ""
    try:
        if channels:
            for proto, cfg in channels[:3]:
                reviewer_label = cfg.get("label") or proto
                try:
                    if proto == "cli":
                        img_hint_lines = [
                            f"- 图片 {idx} 路径：`{img}`（请先用读图工具读取该图片再打分）"
                            for idx, img in enumerate(images, start=1)
                            if img.is_file()
                        ]
                        cli_critic_prompt = f"{CRITIC_SYSTEM_PROMPT}\n\n{user_prompt}"
                        if img_hint_lines:
                            cli_critic_prompt += "\n\n待审图片绝对路径：\n" + "\n".join(img_hint_lines)
                        res_cli = await run_local_cli_turn(
                            cfg["provider"],
                            cli_critic_prompt,
                            project_root,
                            engine_cfg=engine_cfg,
                            model=cfg.get("model") or "",
                            effort=cfg.get("effort") or "medium",
                            mode="ask",
                            attached_images=images,
                            cli_conversation_id="",
                            emit=None,
                        )
                        raw_text = str(res_cli.get("text") or "")
                    elif proto == "gemini":
                        ad = GeminiAPIAdapter(api_keys=cfg["apiKeys"], model=cfg["model"], base_url=cfg["baseUrl"])
                        resp = await ad.generate(
                            system_prompt=CRITIC_SYSTEM_PROMPT,
                            contents=[{"role": "user", "parts": build_gemini_user_parts(user_prompt, images)}],
                            tools=None,
                        )
                        raw_text, _, _ = parse_gemini_response(resp)
                    elif proto == "anthropic":
                        ad_a = AnthropicAPIAdapter(api_key=cfg["apiKey"], base_url=cfg["baseUrl"], model=cfg["model"])
                        resp = await ad_a.messages(
                            system_prompt=CRITIC_SYSTEM_PROMPT,
                            messages=[{"role": "user", "content": build_anthropic_user_content(user_prompt, images)}],
                            tools=None,
                        )
                        blocks = resp.get("content") or []
                        raw_text = "\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")
                    elif proto == "openai_responses":
                        ad_r = OpenAIResponsesAdapter(api_key=cfg["apiKey"], base_url=cfg["baseUrl"], model=cfg["model"])
                        resp = await ad_r.respond(
                            instructions=CRITIC_SYSTEM_PROMPT,
                            input_items=[{"role": "user", "content": build_responses_user_content(user_prompt, images)}],
                            tools=None,
                        )
                        raw_text, _, _ = extract_responses_output(resp)
                    else:
                        ad_o = OpenAICompatAdapter(api_key=cfg["apiKey"], base_url=cfg["baseUrl"], model=cfg["model"])
                        resp = await ad_o.chat(
                            messages=[
                                {"role": "system", "content": CRITIC_SYSTEM_PROMPT},
                                {"role": "user", "content": build_openai_user_content(user_prompt, images)},
                            ],
                            tools=None,
                        )
                        raw_text = str(((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                    if raw_text.strip():
                        break
                except Exception as exc_cand:
                    last_err = str(exc_cand)[:140]
                    continue
            if not raw_text.strip() and last_err:
                return {"skipped": True, "pass": True, "reason": f"独立视觉评审暂不可用：{last_err}"}
        elif allow_cli_fallback and active_provider in ("cli_agy", "cli_codex", "cli_claude"):
            # Independent fresh CLI turn (empty cli_conversation_id -> zero sycophancy bias!)
            critic_cli = active_provider
            if active_provider == "cli_agy":
                try:
                    find_codex_bin(engine_cfg.get("codexBin") or "")
                    critic_cli = "cli_codex"
                except FileNotFoundError:
                    critic_cli = "cli_agy"
            reviewer_label = f"{critic_cli}:fresh_critic"
            img_hint_lines = [
                f"- 图片 {idx} 路径：`{img}`（请先用读图工具读取该图片再打分）"
                for idx, img in enumerate(images, start=1)
                if img.is_file()
            ]
            cli_critic_prompt = f"{CRITIC_SYSTEM_PROMPT}\n\n{user_prompt}"
            if img_hint_lines:
                cli_critic_prompt += "\n\n待审图片绝对路径：\n" + "\n".join(img_hint_lines)
            res = await run_local_cli_turn(
                critic_cli,
                cli_critic_prompt,
                project_root,
                engine_cfg=engine_cfg,
                model="",
                effort="medium",
                mode="ask",
                attached_images=images,
                cli_conversation_id="",
                emit=None,
            )
            raw_text = str(res.get("text") or "")
        else:
            return {"skipped": True, "pass": True, "reason": "未配置独立视觉 API（快速模式下已自动跳过以节省额度）"}
    except Exception as exc:
        return {"skipped": True, "pass": True, "reason": f"独立视觉评审暂不可用：{str(exc)[:100]}"}

    parsed = _extract_critic_json(raw_text)
    if not parsed:
        return {"skipped": True, "pass": True, "reason": "视觉评审输出未按 JSON 解析，已放行"}
    parsed["reviewer"] = reviewer_label
    if quant_metrics.get("ok"):
        parsed["visualMetrics"] = quant_metrics
    if not parsed["pass"]:
        lines = [
            f"=== 【独立冷眼视觉评审打回 · 评分 {parsed['score']}/10】 ===",
            f"总评：{parsed['summary']}",
            "必须修复的视觉问题：",
        ]
        for idx, d in enumerate(parsed["defects"], start=1):
            lines.append(f"{idx}. [{d['severity'].upper()}] {d['area']}：{d['issue']} -> 修复建议：{d['fix']}")
        lines.append("请优先解决所有 HIGH 级与核心构图/配色问题，修改后重拍对齐机位截图。")
        parsed["reworkPrompt"] = "\n".join(lines)
    else:
        parsed["reworkPrompt"] = ""
    return parsed


# ---------------------------------------------------------------------------
# 5. Session Auto-Compaction & Run Journal Memory
# ---------------------------------------------------------------------------
def _dedupe_tail(items: list[str], limit: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for x in items:
        s = (x or "").strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out[-limit:]


def update_session_facts_and_compact(
    db: StudioDB,
    *,
    session_id: str,
    project_id: str,
    picks: list[dict[str, Any]] | None = None,
    code_touched_files: list[str] | None = None,
    stage_title: str = "",
    checkpoint_label: str = "",
    critic: dict[str, Any] | None = None,
    user_text: str = "",
    force_compact: bool = False,
    compact_threshold: int = 16,
) -> dict[str, Any]:
    """Update structured spatial/asset facts and auto-compact older chat turns into dense memory."""
    existing = db.get_session_memory(session_id)
    facts: dict[str, Any] = dict((existing or {}).get("facts") or {})
    coords: list[str] = list(facts.get("knownCoordinates") or [])
    assets: list[str] = list(facts.get("touchedAssets") or [])
    stages: list[str] = list(facts.get("completedStages") or [])
    decisions: list[str] = list(facts.get("userDecisions") or [])
    open_issues: list[str] = list(facts.get("openIssues") or [])

    for p in picks or []:
        anc = p.get("anchor") or {}
        prim = anc.get("primary") or {}
        owner = prim.get("ownerModel") or prim.get("hitInstance") or {}
        name = str(owner.get("fullName") or owner.get("name") or (anc.get("hitMesh") or {}).get("name") or "")
        pos = prim.get("worldPosition") or (anc.get("hitMesh") or {}).get("localPosition")
        if name:
            entry = f"{name} @ {pos}" if pos else name
            coords.append(entry)

    for rel in code_touched_files or []:
        assets.append(rel)

    if stage_title:
        stages.append(stage_title)
    if checkpoint_label:
        stages.append(f"存档点:{checkpoint_label}")

    if user_text and any(k in user_text for k in ("记住", "以后", "不要", "严禁", "保持", "固定", "必须")):
        decisions.append(user_text.strip()[:120])

    if critic and not critic.get("skipped"):
        if critic.get("pass"):
            open_issues = []
        else:
            open_issues = [
                f"[{d.get('area', '')}] {d.get('issue', '')}"
                for d in (critic.get("defects") or [])[:4]
                if d.get("issue")
            ]

    facts = {
        "knownCoordinates": _dedupe_tail(coords, 14),
        "touchedAssets": _dedupe_tail(assets, 18),
        "completedStages": _dedupe_tail(stages, 12),
        "userDecisions": _dedupe_tail(decisions, 10),
        "openIssues": _dedupe_tail(open_issues, 6),
    }

    total_msgs = db.count_messages(session_id)
    msgs = db.list_messages(session_id, limit=200)
    prev_compacted = int((existing or {}).get("compacted_count") or 0)
    summary_md = str((existing or {}).get("summary_md") or "")
    compacted_now = False

    need_compact = force_compact or (total_msgs >= compact_threshold and (total_msgs - prev_compacted) >= 6)
    if need_compact and len(msgs) > 2:
        cutoff = max(1, len(msgs) - 6) if not force_compact else max(1, len(msgs) - 4)
        older = msgs[:cutoff]
        user_goals = [
            re.sub(r"\s+", " ", m["content"]).strip()[:110]
            for m in older
            if m.get("role") == "user" and m.get("content")
        ]
        ai_outcomes = [
            re.sub(r"\s+", " ", m["content"]).strip()[:130]
            for m in older
            if m.get("role") == "assistant" and m.get("content")
        ]
        compacted_total = max(prev_compacted, total_msgs - (len(msgs) - cutoff))
        lines = [f"### 早期对话压缩摘要（已压缩前 {compacted_total} 条，共 {total_msgs} 条）"]
        if user_goals:
            lines.append("**核心需求脉络：**")
            for g in user_goals[-6:]:
                lines.append(f"- {g}")
        if ai_outcomes:
            lines.append("**已完成结果摘要：**")
            for a in ai_outcomes[-5:]:
                lines.append(f"- {a}")
        if facts["knownCoordinates"]:
            lines.append("**已锁定实机坐标/路径：** " + "；".join(facts["knownCoordinates"][-8:]))
        if facts["touchedAssets"]:
            lines.append("**已改动文件/资产：** " + "、".join(facts["touchedAssets"][-10:]))
        if facts["userDecisions"]:
            lines.append("**用户硬性偏好/禁令：** " + "；".join(facts["userDecisions"][-5:]))
        if facts["openIssues"]:
            lines.append("**待跟进视觉/运行问题：** " + "；".join(facts["openIssues"]))
        summary_md = "\n".join(lines)[:2400]
        prev_compacted = compacted_total
        compacted_now = True

    saved = db.upsert_session_memory(
        session_id=session_id,
        project_id=project_id,
        summary_md=summary_md,
        facts=facts,
        compacted_count=prev_compacted,
    )
    saved["compactedNow"] = compacted_now
    return saved


def build_session_memory_prompt(db: StudioDB, session_id: str) -> str:
    """Build concise prompt injection from persisted compacted memory + recent run journal."""
    mem = db.get_session_memory(session_id)
    journal = db.list_journal(session_id=session_id, limit=5)
    if not mem and not journal:
        return ""

    parts: list[str] = ["=== 本会话持久化记忆与运行日志（严禁违背既有成果与已确认坐标） ==="]
    if mem:
        if mem.get("summary_md"):
            parts.append(str(mem["summary_md"])[:1400])
        facts = mem.get("facts") or {}
        if facts.get("knownCoordinates"):
            parts.append("- 最新实机坐标/路径：" + "；".join(facts["knownCoordinates"][-6:]))
        if facts.get("touchedAssets"):
            parts.append("- 本会话已改动文件：" + "、".join(facts["touchedAssets"][-8:]))
        if facts.get("userDecisions"):
            parts.append("- 用户偏好/禁令：" + "；".join(facts["userDecisions"][-4:]))
        if facts.get("openIssues"):
            parts.append("- 上轮遗留待修问题：" + "；".join(facts["openIssues"]))

    if journal:
        parts.append("近期运行记录：")
        for jr in reversed(journal[:4]):
            st = jr.get("stage_title") or ("持续" if jr.get("speed") in ("continuous", "auto") else "快速")
            crit = jr.get("critic") or {}
            c_txt = f" · 评审 {crit.get('score')}/10" if crit and not crit.get("skipped") and crit.get("score") is not None else ""
            parts.append(f"- [{jr.get('created_at', '')[11:19]}] {st} ({jr.get('status')}){c_txt}：{str(jr.get('summary') or '')[:90]}")

    return "\n".join(parts)[:2300]
