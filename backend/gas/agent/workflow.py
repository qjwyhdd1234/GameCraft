"""GameCraft Dual-Speed Agent Workflow Engine.

Implements 5 core mechanisms on top of GameCraft's spatial-anchor foundation:
1. Hard Finish Gate (code-level verification & bounded auto-rework)
2. Staged Autopilot + Automatic Save-Points (non-destructive Git/file/Studio checkpoints)
3. Live Mid-Run Steering Broker (real-time instruction injection without aborting)
4. Independent Cold-Eye Visual Critic (fresh-context visual defect scoring & rework trigger)
5. Bounded Conversation Summaries + Structured Run Journal
"""

from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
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
from .domain_workflows import (
    build_domain_stage_plan,
    classify_workflow_domain,
    is_followup_confirmation_text,
    list_workflow_domains,
)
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
    r"(建模|模型|白模|贴图|材质|倒角|glb|sculta|forma|blender|建筑|道具|树木|角色|装备|四视图|头盔|肩甲|胸甲|护喉|精雕)",
    re.IGNORECASE,
)
_PART_SCULPT_RE = re.compile(
    r"(分部件|分件|逐件|一个一个做|一个部件一个部件|单独精雕|精雕|母版锁定|头盔|肩甲|护喉|护颈|胸甲|臂铠|腿甲|骑士|角色模型|boss|敌人模型|重甲|盔甲|英雄资产)",
    re.IGNORECASE,
)
_SINGLE_PART_FOCUS_RE = re.compile(
    r"(先把.{0,12}(头|头盔|肩|胸|手|腿|武器|盾|底座|塔顶)|再精修|弧度.{0,8}没做出来|做旧一点|战损|单独改|只改.{0,8}(部件|头盔|肩甲|胸甲)|Part\s*[1-9][ABab]?)",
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
    r"(删掉|删除|移除|去掉|干掉|清掉|隐藏|藏起来|显示|取消隐藏|移动|移到|移一下|挪一下|挪动|挪高|挪低|挪到|往左|往右|往前|往后|往上|往下|平移|旋转|转一下|放大|缩小|缩放|改色|改颜色|改个颜色|换个颜色|改透明|改材质|重命名|改名|复制一个|贴地|落位|调大|调小|调暖|调冷|调亮|调暗)",
    re.IGNORECASE,
)
_MICRO_BLOCKER_RE = re.compile(
    r"(建图|搭建|整张|全图|批量|从零|从头|重做|新建|生成|制作|打造|编写|实现|开发|设计一个|做一个|做一棵|做一只|建一辆|建一个|造一个|脚本|系统|UI|HUD|玩法|Playtest|动画|动作|特效|粒子|效果图|概念图|精修|精雕|建模|角色|载具|越野车|车轮|镜头|相机|手感|转身|按钮|弹窗|弹出|提示|回弹|按下|松开|界面|背包|商店|血条|音效|音乐|bgm|调色|泛光|地下城|关卡|跑酷|战斗|连招|技能|存档|联机|怪物|敌人|寻路|布娃娃|骨骼|权重|绑骨|重构|全流程|所有板块|全部|视角|多角度|多视角|截图|截屏|实机|联拍|补拍|板块|对比|审计|体检|质检|安全|防外挂)",
    re.IGNORECASE,
)
_MICRO_MULTI_CLAUSE_RE = re.compile(r"[，,；;。]")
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
    if len(_MICRO_MULTI_CLAUSE_RE.findall(txt)) >= 2:
        return False
    if _MICRO_OP_RE.search(txt):
        return True
    return False


_QUICK_QA_CUE_RE = re.compile(
    r"(为什么|为啥|怎么回事|怎么做|如何|是什么|区别|原理|解释|能不能|是不是|有没有|可不可以|哪里|哪个|什么意思|帮我看|查一下|看看|检查一下|问一下|\?|？)",
    re.IGNORECASE,
)
_IMPERATIVE_MUTATE_BLOCK_RE = re.compile(
    r"(开始做|开始建|开始修|直接修|全部修|帮我修|帮我改|帮我做|帮我写|帮我建|生成.*(效果图|概念图|视图)|出.*视角|制作|精雕|建模|搭建|重做|重构|删除|删掉|移除|移到|替换|写入|布置|撒树|贴地|实现.*系统|开发.*功能)",
    re.IGNORECASE,
)


def is_quick_qa_task(
    user_text: str,
    *,
    requested_speed: str = "auto",
    mode: str = "agent",
    has_picks: bool = False,
) -> bool:
    """Detect pure Q&A / explanation / read-only inspection queries that benefit from low-latency low-effort lane."""
    if mode == "ask":
        return True
    if requested_speed == "continuous" or mode == "plan":
        return False
    txt = (user_text or "").strip()
    if not txt or len(txt) > 180 or has_picks:
        return False
    if _CONTINUOUS_EXPLICIT_RE.search(txt) or _MULTI_STEP_LIST_RE.search(txt) or _IMPERATIVE_MUTATE_BLOCK_RE.search(txt):
        return False
    return bool(_QUICK_QA_CUE_RE.search(txt))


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
    quick_qa = is_quick_qa_task(user_text, requested_speed=req, mode=mode, has_picks=has_picks)
    if mode in ("plan", "ask"):
        return {
            "requested": req,
            "resolved": "fast",
            "microFast": micro,
            "quickQa": quick_qa,
            "autoRouted": False,
            "reason": "只读问答走极速低延迟通道" if quick_qa else "只读模式走快速通道",
        }
    if req == "fast":
        return {
            "requested": "fast",
            "resolved": "fast",
            "microFast": micro,
            "quickQa": quick_qa and not micro,
            "autoRouted": False,
            "reason": (
                "极速微操通道（低延迟直达）"
                if micro
                else ("极速问答通道（跳过重型建图上下文）" if quick_qa else "已固定为「快速」模式")
            ),
        }
    if req == "continuous":
        return {"requested": "continuous", "resolved": "continuous", "microFast": False, "quickQa": False, "autoRouted": False, "reason": "已固定为「持续」多阶段模式"}

    # Smart 'auto' mode routing
    txt = (user_text or "").strip()
    if _CONTINUOUS_EXPLICIT_RE.search(txt):
        return {
            "requested": "auto",
            "resolved": "continuous",
            "microFast": False,
            "quickQa": False,
            "autoRouted": True,
            "reason": "检测到大型全流程/多阶段任务，自动切入「持续」模式",
        }
    if micro:
        return {
            "requested": "auto",
            "resolved": "fast",
            "microFast": True,
            "quickQa": False,
            "autoRouted": True,
            "reason": "检测到简单单点微操，自动走「极速微操」通道压缩延迟",
        }
    if quick_qa:
        return {
            "requested": "auto",
            "resolved": "fast",
            "microFast": False,
            "quickQa": True,
            "autoRouted": True,
            "reason": "检测到纯问答/排查咨询，自动走「极速问答」低延迟通道",
        }
    if _QUICK_TWEAK_RE.search(txt) and len(txt) < 120:
        return {
            "requested": "auto",
            "resolved": "fast",
            "microFast": False,
            "autoRouted": True,
            "reason": "检测到单点微调/排查任务，自动走「快速」模式省额度",
        }
    if _SINGLE_PART_FOCUS_RE.search(txt) and not any(k in txt for k in ("全部从头", "整套", "全身", "全流程")):
        return {
            "requested": "auto",
            "resolved": "fast",
            "microFast": False,
            "autoRouted": True,
            "reason": "检测到单部件死磕精雕/做旧精调，自动走「快速」模式聚焦打磨当前部件",
        }
    if _PART_SCULPT_RE.search(txt) and (has_reference or any(k in txt for k in ("分部件", "分件", "逐件", "一个一个", "从头", "整套", "全身", "角色模型", "敌人模型"))) and not has_picks:
        return {
            "requested": "auto",
            "resolved": "continuous",
            "microFast": False,
            "autoRouted": True,
            "reason": "检测到复杂角色/英雄资产分部件精雕任务，自动切入「持续」逐件母版锁定模式",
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

    def push(self, session_id: str, text: str, *, kind: str = "steer") -> dict[str, Any]:
        clean = (text or "").strip()
        if not clean:
            raise ValueError("Steering text cannot be empty")
        entry = {
            "id": f"st_{uuid.uuid4().hex[:8]}",
            "text": clean,
            "kind": str(kind or "steer"),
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
        """Only recognize explicit deterministic cancel control markers.

        Free-text steering notes are never intercepted by stop-word regexes and
        are always forwarded to the model for comprehension.
        """
        return any(
            str(n.get("kind") or "").lower() == "cancel"
            or str(n.get("control") or "").lower() == "cancel"
            or n.get("isCancel") is True
            for n in notes
            if isinstance(n, dict)
        )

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
    domain_info: dict[str, Any] | None = None,
    multi_view_count: int = 0,
    wants_concept_art: bool | None = None,
    wants_angle_expand: bool | None = None,
    is_minor_tweak: bool | None = None,
    legacy_keyword_routing: bool = False,
) -> list[dict[str, Any]]:
    """Legacy explicit workflow planner kept for old reports and fixtures.

    The live Agent does not call this compatibility helper.  New code that
    needs a plan for the live model must call ``build_model_decides_stage_plan``
    so no lexical domain router can silently enter production execution.
    """
    if not legacy_keyword_routing:
        return build_model_decides_stage_plan()
    dom_info = domain_info or classify_workflow_domain(
        user_text,
        has_reference=has_reference,
        has_picks=has_picks,
    )
    return build_domain_stage_plan(
        dom_info,
        user_text,
        has_reference=has_reference,
        has_picks=has_picks,
        multi_view_count=multi_view_count,
        wants_concept_art=wants_concept_art,
        wants_angle_expand=wants_angle_expand,
        is_minor_tweak=is_minor_tweak,
    )


def build_model_decides_stage_plan() -> list[dict[str, Any]]:
    """Return a neutral plan marker for model-owned decomposition."""
    return [{
        "id": "model_decides",
        "title": "模型自主规划",
        "description": "由模型根据用户目标、实时观察和工具回执决定能力组合与执行顺序。",
        "owner": "model",
        "status": "available",
        "verification": "每个写入后由宿主回读验证，冲突和撤销由宿主保护。",
    }]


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
        def _sha256_file(path: Path) -> str:
            h = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            return h.hexdigest()

        def _atomic_copy_file(src: Path, dst: Path) -> None:
            dst.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as out_f, src.open("rb") as in_f:
                    shutil.copyfileobj(in_f, out_f, length=65536)
                    out_f.flush()
                    os.fsync(out_f.fileno())
                try:
                    shutil.copystat(src, tmp_path)
                except OSError:
                    pass
                os.replace(tmp_path, dst)
            except BaseException:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

        cp_id = f"cp_{uuid.uuid4().hex[:10]}"
        cp_dir = self._safe_project_dir(project_id) / cp_id
        git_head = ""
        git_stash_ref = ""
        backed_files: list[str] = []
        manifest: list[dict[str, Any]] = []
        skipped_files: list[dict[str, str]] = []
        skipped_count = 0
        truncated = False
        place_backup = ""
        studio_saved = False
        max_backed_files = 400
        max_file_bytes = 512 * 1024
        max_skipped_recorded = 500

        def _record_skip(rel_path: str, reason: str) -> None:
            nonlocal skipped_count, truncated
            skipped_count += 1
            if reason in ("too_large", "over_limit"):
                truncated = True
            if len(skipped_files) < max_skipped_recorded:
                skipped_files.append({"path": rel_path, "reason": reason})

        ok_repo, _ = await asyncio.to_thread(_run_git, project_root, ["rev-parse", "--is-inside-work-tree"])
        if ok_repo:
            ok_h, head_out = await asyncio.to_thread(_run_git, project_root, ["rev-parse", "HEAD"])
            if ok_h:
                git_head = head_out
            # Non-destructive snapshot of tracked working-tree changes
            ok_s, stash_out = await asyncio.to_thread(
                _run_git, project_root, ["stash", "create", f"gamecraft-{cp_id}"]
            )
            if ok_s and stash_out:
                git_stash_ref = stash_out

            # Copy dirty & recursively enumerated untracked files (-uall) so nested untracked files can also be restored
            ok_st, st_out = await asyncio.to_thread(
                _run_git, project_root, ["-c", "core.quotepath=false", "status", "--porcelain", "-uall"]
            )
            if ok_st and st_out:
                def _copy_dirty_files() -> list[str]:
                    copied: list[str] = []
                    files_dir = cp_dir / "files"
                    root_res = project_root.resolve()
                    for line in st_out.splitlines():
                        if len(line) < 4:
                            continue
                        rel = line[3:].strip().strip('"')
                        if " -> " in rel:
                            rel = rel.split(" -> ", 1)[1].strip().strip('"')
                        raw_src = project_root / rel
                        try:
                            if raw_src.is_symlink():
                                _record_skip(rel, "symlink")
                                continue
                            src_p = raw_src.resolve()
                            if root_res not in src_p.parents:
                                _record_skip(rel, "symlink")
                                continue
                            if not src_p.is_file():
                                continue
                            sz = src_p.stat().st_size
                            if sz > max_file_bytes:
                                _record_skip(rel, "too_large")
                                continue
                            if len(copied) >= max_backed_files:
                                _record_skip(rel, "over_limit")
                                continue
                            dst = files_dir / rel
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src_p, dst)
                            digest = _sha256_file(dst)
                            copied.append(rel)
                            manifest.append({"path": rel, "size": sz, "sha256": digest})
                        except OSError:
                            _record_skip(rel, "read_error")
                    return copied

                backed_files = await asyncio.to_thread(_copy_dirty_files)
        else:
            # Non-Git ("plain") project: back up project files so restore is real and verifiable
            def _copy_plain_project_files() -> list[str]:
                copied: list[str] = []
                files_dir = cp_dir / "files"
                root_res = project_root.resolve()
                skip_dirs = {".git", "node_modules", "__pycache__", ".venv", ".venv-mac", "dist", "build", ".genex-cache"}
                for dirpath, dirnames, filenames in os.walk(root_res, followlinks=False):
                    kept_dirs: list[str] = []
                    for d in sorted(dirnames):
                        if d in skip_dirs:
                            continue
                        dp = Path(dirpath) / d
                        if dp.is_symlink():
                            try:
                                _record_skip(dp.relative_to(root_res).as_posix(), "symlink")
                            except ValueError:
                                pass
                            continue
                        kept_dirs.append(d)
                    dirnames[:] = kept_dirs
                    for fname in sorted(filenames):
                        low = fname.lower()
                        if low.endswith((".rbxl", ".rbxlx")):
                            continue
                        raw_src = Path(dirpath) / fname
                        try:
                            rel = raw_src.relative_to(root_res).as_posix()
                        except ValueError:
                            continue
                        try:
                            if raw_src.is_symlink():
                                _record_skip(rel, "symlink")
                                continue
                            src_p = raw_src.resolve()
                            if root_res not in src_p.parents:
                                _record_skip(rel, "symlink")
                                continue
                            if not src_p.is_file():
                                continue
                            sz = src_p.stat().st_size
                            if sz > max_file_bytes:
                                _record_skip(rel, "too_large")
                                continue
                            if len(copied) >= max_backed_files:
                                _record_skip(rel, "over_limit")
                                continue
                            dst = files_dir / rel
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src_p, dst)
                            digest = _sha256_file(dst)
                            copied.append(rel)
                            manifest.append({"path": rel, "size": sz, "sha256": digest})
                        except OSError:
                            _record_skip(rel, "read_error")
                return copied

            backed_files = await asyncio.to_thread(_copy_plain_project_files)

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
                "manifest": manifest,
                "skippedFiles": skipped_files,
                "skippedFileCount": skipped_count,
                "truncated": truncated,
                "backupMode": "git" if ok_repo else "plain_files",
                "placeBackup": place_backup,
                "isGitRepo": ok_repo,
                "studioSaveError": studio_save_error,
                "projectRoot": str(project_root.resolve()),
                "projectIdentity": str(project_id or "").strip(),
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
        cp_meta = cp.get("meta") if isinstance(cp.get("meta"), dict) else {}
        cp_root = str(cp_meta.get("projectRoot") or "").strip()
        if cp_root and Path(cp_root).resolve() != project_root.resolve():
            raise ValueError(f"checkpoint_project_root_mismatch: {cp_root} != {project_root.resolve()}")
        restored: list[str] = []
        notes: list[str] = []
        git_restored = False

        def _sha256_file(path: Path) -> str:
            h = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            return h.hexdigest()

        def _atomic_copy_file(src: Path, dst: Path) -> None:
            dst.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as out_f, src.open("rb") as in_f:
                    shutil.copyfileobj(in_f, out_f, length=65536)
                    out_f.flush()
                    os.fsync(out_f.fileno())
                try:
                    shutil.copystat(src, tmp_path)
                except OSError:
                    pass
                os.replace(tmp_path, dst)
            except BaseException:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

        bdir = Path(cp["backup_dir"]) if cp.get("backup_dir") else None
        froot = (bdir / "files") if bdir else None
        raw_manifest = cp_meta.get("manifest")
        manifest_entries = [m for m in raw_manifest if isinstance(m, dict) and m.get("path")] if isinstance(raw_manifest, list) else []
        backed_list = [str(p) for p in (cp_meta.get("backedFiles") or []) if p]

        missing_files: list[str] = []
        corrupted_files: list[dict[str, Any]] = []
        verified_pairs: list[tuple[Path, str]] = []

        # Verify ALL backed files against manifest BEFORE mutating project_root
        if manifest_entries:
            froot_res = froot.resolve() if (froot and froot.is_dir()) else None
            for entry in manifest_entries:
                rel = str(entry.get("path") or "")
                expected_size = entry.get("size")
                expected_sha = str(entry.get("sha256") or "")
                if not froot_res or not froot:
                    missing_files.append(rel)
                    continue
                src = froot / rel
                if not src.exists() and not src.is_symlink():
                    missing_files.append(rel)
                    continue
                if src.is_symlink():
                    corrupted_files.append({"path": rel, "reason": "symlink"})
                    continue
                try:
                    src_res = src.resolve()
                except OSError:
                    corrupted_files.append({"path": rel, "reason": "resolve_error"})
                    continue
                if froot_res not in src_res.parents or not src_res.is_file():
                    corrupted_files.append({"path": rel, "reason": "outside_backup_root"})
                    continue
                try:
                    actual_size = src_res.stat().st_size
                    if expected_size is not None and actual_size != int(expected_size):
                        corrupted_files.append({
                            "path": rel,
                            "reason": "size_mismatch",
                            "expectedSize": int(expected_size),
                            "actualSize": actual_size,
                        })
                        continue
                    actual_sha = await asyncio.to_thread(_sha256_file, src_res)
                    if expected_sha and actual_sha != expected_sha:
                        corrupted_files.append({
                            "path": rel,
                            "reason": "sha256_mismatch",
                            "expectedSha256": expected_sha,
                            "actualSha256": actual_sha,
                        })
                        continue
                    verified_pairs.append((src_res, rel))
                except OSError as exc:
                    corrupted_files.append({"path": rel, "reason": "read_error", "detail": str(exc)[:120]})
        elif backed_list:
            froot_res = froot.resolve() if (froot and froot.is_dir()) else None
            for rel in backed_list:
                if not froot_res or not froot:
                    missing_files.append(rel)
                    continue
                src = froot / rel
                if not src.exists() and not src.is_symlink():
                    missing_files.append(rel)
                    continue
                if src.is_symlink():
                    corrupted_files.append({"path": rel, "reason": "symlink"})
                    continue
                src_res = src.resolve()
                if froot_res not in src_res.parents or not src_res.is_file():
                    corrupted_files.append({"path": rel, "reason": "outside_backup_root"})
                    continue
                verified_pairs.append((src_res, rel))
        elif froot and froot.is_dir():
            froot_res = froot.resolve()
            for f in froot.rglob("*"):
                if f.is_symlink():
                    continue
                try:
                    f_res = f.resolve()
                except OSError:
                    continue
                if froot_res not in f_res.parents or not f_res.is_file():
                    continue
                rel = f.relative_to(froot).as_posix()
                verified_pairs.append((f_res, rel))

        if missing_files or corrupted_files:
            integrity_status = "partial" if verified_pairs else ("corrupt" if corrupted_files else "missing")
            err_code = "backup_corrupted" if corrupted_files else "backup_files_missing"
            notes.append(
                f"备份完整性校验失败（{integrity_status}）：缺失 {len(missing_files)} 个，损坏/篡改 {len(corrupted_files)} 个，已中止恢复以免损坏工程。"
            )
            return {
                "ok": False,
                "error": err_code,
                "integrityStatus": integrity_status,
                "detail": f"备份文件校验未通过（缺失 {len(missing_files)}，损坏 {len(corrupted_files)}），已中止恢复。",
                "missingFiles": missing_files,
                "corruptedFiles": corrupted_files,
                "checkpoint": cp,
                "restoredFiles": [],
                "notes": notes,
            }

        ref = str(cp.get("git_stash_ref") or cp.get("git_head") or "").strip()
        if ref:
            ok_chk, out = await asyncio.to_thread(_run_git, project_root, ["checkout", ref, "--", "."], 15.0)
            if ok_chk:
                git_restored = True
                notes.append(f"已将 Git 工作区跟踪文件恢复到存档点 {ref[:8]}")
            else:
                notes.append(f"Git 恢复失败：{out[:160]}")
                return {
                    "ok": False,
                    "error": "git_restore_failed",
                    "detail": out[:200] or "git checkout failed",
                    "checkpoint": cp,
                    "restoredFiles": restored,
                    "notes": notes,
                }

        proj_res = project_root.resolve()
        for src_res, rel in verified_pairs:
            raw_dst = project_root / rel
            if raw_dst.is_symlink():
                notes.append(f"已跳过工程内符号链接目标：{rel}")
                continue
            dst = raw_dst.resolve()
            if proj_res not in dst.parents:
                continue
            await asyncio.to_thread(_atomic_copy_file, src_res, dst)
            restored.append(rel)

        if restore_place and bdir and (bdir / "place").is_dir():
            pdir = bdir / "place"
            pdir_res = pdir.resolve()
            for pf in pdir.iterdir():
                if pf.is_symlink():
                    continue
                pf_res = pf.resolve()
                if pdir_res not in pf_res.parents or not pf_res.is_file():
                    continue
                raw_dst = project_root / pf.name
                if raw_dst.is_symlink():
                    continue
                dst = raw_dst.resolve()
                if proj_res in dst.parents:
                    await asyncio.to_thread(_atomic_copy_file, pf_res, dst)
                    restored.append(pf.name)
                    notes.append(f"已还原场景文件 {pf.name}（请在 Roblox Studio 中重新打开以加载）")

        expected_backed = int(cp_meta.get("backedFileCount") or len(manifest_entries) or len(backed_list))
        if expected_backed > 0 and not restored:
            return {
                "ok": False,
                "error": "backup_files_missing",
                "integrityStatus": "missing",
                "detail": "存档点记录的备份文件目录不存在或已缺失，未能恢复任何文件。",
                "missingFiles": backed_list or [m.get("path", "") for m in manifest_entries],
                "corruptedFiles": [],
                "checkpoint": cp,
                "restoredFiles": [],
                "notes": notes,
            }
        if not git_restored and not restored:
            return {
                "ok": False,
                "error": "no_restorable_backup",
                "integrityStatus": "missing",
                "detail": "该存档点没有可恢复的 Git 快照或文件备份，无法确认恢复成功。",
                "checkpoint": cp,
                "restoredFiles": [],
                "notes": notes,
            }

        return {
            "ok": True,
            "integrityStatus": "complete",
            "truncated": bool(cp_meta.get("truncated")),
            "skippedFiles": list(cp_meta.get("skippedFiles") or []),
            "checkpoint": cp,
            "restoredFiles": restored,
            "gitRestored": git_restored,
            "notes": notes,
        }


# ---------------------------------------------------------------------------
# 1. Hard Finish Gate Evaluator
# ---------------------------------------------------------------------------
_STUDIO_PLACE_INTENT_RE = re.compile(
    r"(放到|放进|放入|摆到|摆进|摆在|摆放|撒点|撒树|撒草|投放|写入|部署|放).*?(地图|场景|关卡|studio|roblox|world|workspace)"
    r"|(?:放进|放入|放到|摆进|摆到)\s*(?:地图|场景|studio|关卡|游戏里?)"
    r"|(?:在地图|在场景|在关卡|在\s*studio)\s*(?:里|中|上)?(?:放|摆|加|建|种|铺|做|生成|创建)",
    re.IGNORECASE,
)
_LOCAL_MODEL_CREATION_RE = re.compile(
    r"(建模|模型|白模|glb|fbx|obj|blend|mesh|树|木屋|房子|建筑|雕塑|武器|道具|角色|怪物|骑士|椅子|桌子|箱子|木箱|木桶|石头|石块|岩石|巨石|山石|路灯|栅栏|篝火|灯笼|提灯|汽车|船|剑|盾)",
    re.IGNORECASE,
)
_PURE_MODEL_ACTION_RE = re.compile(
    r"(做一[个棵栋座把台件只套块堆盏张段]|做[个棵栋座把台件只套]|建一[个棵栋座]|生成一?[个棵栋座]|制作一?[个棵栋座]|捏一?[个只]|雕刻|建模|出个?\s*3d|做一个?\s*模型|模型的?)",
    re.IGNORECASE,
)


def infer_delivery_target(
    user_text: str,
    workflow_domain: str = "",
    has_picks: bool = False,
) -> str:
    """Classify turn deliverable destination: local_model | studio_scene | both | other."""
    txt = str(user_text or "").strip()
    dom = str(workflow_domain or "").strip().lower()
    if has_picks:
        return "studio_scene"
    wants_studio_place = bool(_STUDIO_PLACE_INTENT_RE.search(txt))
    is_model_domain = dom in ("character_outfit", "scene_prop_foliage")
    if wants_studio_place and re.search(
        r"^(?:请|帮我|给我|直接)*(?:把|将)?(?:刚才|已有|现有|选中|这个|这棵|这块|当前|上一个).{0,80}(?:放|摆|投放|写入)", txt
    ):
        return "studio_scene"
    if re.search(r"(?:采集|拾取|掉落|交互)(?:系统|机制|脚本|玩法)|(?:添加|写|实现).{0,8}脚本", txt):
        return "studio_scene"
    wants_model = is_model_domain or bool(_LOCAL_MODEL_CREATION_RE.search(txt) and _PURE_MODEL_ACTION_RE.search(txt))
    if wants_model and re.search(r"(?:并|再|然后|后|需要|开启|启动|进行).{0,4}(?:实机测试|试玩|playtest)", txt, re.I):
        return "both"
    if wants_model and wants_studio_place:
        return "both"
    if wants_model and not wants_studio_place and dom not in ("map_level", "gameplay_system", "ui_hud", "debug_qa_opt"):
        return "local_model"
    if dom == "map_level" or wants_studio_place:
        return "studio_scene"
    if dom in ("gameplay_system", "ui_hud", "animation_vfx", "debug_qa_opt"):
        return "studio_scene"
    return "other"


def infer_verification_contract(
    user_text: str,
    *,
    mode: str,
    studio_touched: bool,
    code_touched_files: list[str],
    model_touched: bool,
    has_picks: bool,
    stage_gate_kind: str = "",
    workflow_domain: str = "",
    prior_workflow_domain: str = "",
    cli_script_changed: bool = False,
) -> dict[str, str]:
    """Determine mandatory verification evidence for the current turn/stage."""
    if mode in ("plan", "ask"):
        return {"required": "none", "reason": "只读模式无需实机验收"}
    # A fallback domain alone is never evidence that playable code changed.
    if (model_touched and not (studio_touched or code_touched_files or has_picks or cli_script_changed)
            and stage_gate_kind in ("", "auto", "gameplay", "visual")
            and workflow_domain in ("", "gameplay_system", "scene_prop_foliage", "character_outfit")
            and not (_GAMEPLAY_RE.search(user_text) or _MOTION_RE.search(user_text)
                     or _STUDIO_PLACE_INTENT_RE.search(user_text)
                     or re.search(r"交互|采集|点击|拾取|掉落|技能树|行为树|试玩|实机|地图|场景|luau", user_text, re.I))):
        return {"required": "visual", "deliveryTarget": "local_model", "reason": "仅生成本地模型，核验本轮模型和预览"}
    if stage_gate_kind in ("none", "visual", "motion", "gameplay", "ui"):
        return {"required": stage_gate_kind, "reason": f"阶段合约指定：{stage_gate_kind}"}

    txt = user_text or ""
    if not workflow_domain and prior_workflow_domain and is_followup_confirmation_text(txt):
        workflow_domain = prior_workflow_domain
    mutated = studio_touched or bool(code_touched_files) or model_touched or has_picks
    if not mutated:
        return {"required": "none", "reason": "本轮未改动场景或代码"}

    if workflow_domain == "animation_vfx" and _MOTION_RE.search(txt):
        return {"required": "motion", "reason": "涉及模型动作/动画/特效，必须输出多帧动态预览"}
    if _MOTION_RE.search(txt) and (studio_touched or model_touched or has_picks):
        # Pure static light/color/lamp edits (e.g. "提灯的光效", "暖光") must NOT force 8-frame motion captures.
        _is_static_light_only = bool(
            re.search(r"(光效|灯光|灯|提灯|暖黄|暖色|冷色|颜色|换色|改色|pointlight|spotlight|brightness|color)", txt, re.IGNORECASE)
            and not re.search(r"(动作|动画|摆动|旋转|飘动|闪烁|粒子|火星|火花|烟雾|刀光|骨骼|走路|跑步|待机|循环|Keyframe|Animation|walk|run|idle|swing|spin|trail|beam)", txt, re.IGNORECASE)
        )
        if not _is_static_light_only:
            return {"required": "motion", "reason": "涉及模型动作/动画/特效，必须输出多帧动态预览"}

    luau_touched = cli_script_changed or any(f.lower().endswith((".luau", ".lua")) for f in code_touched_files)
    if workflow_domain == "ui_hud" and (luau_touched or studio_touched) and not re.search(r"(报错|bug|玩法|服务端|存档)", txt, re.IGNORECASE):
        return {"required": "ui", "reason": "涉及 UI/HUD 响应式布局，必须通过四端多屏越界与触控体检"}

    # Pure appearance / color / material / revert requests must NOT trigger Playtest & Remote security audits!
    _is_pure_appearance_edit = bool(
        not luau_touched
        and re.search(r"(颜色|色彩|改色|换色|改回|恢复原|暖黄|暖色|冷色|蓝色|红色|绿色|黄色|白色|亮度|灯|屋顶|窗户|材质|透明度|位置|移动|缩放)", txt, re.IGNORECASE)
        and not _GAMEPLAY_RE.search(txt)
    )
    if model_touched and re.search(r"(?:并|再|然后|后|需要|开启|启动|进行).{0,4}(?:实机测试|试玩|playtest)", txt, re.I):
        return {"required": "gameplay", "reason": "用户要求在生成模型后执行试玩验收"}
    if (workflow_domain == "gameplay_system" and not _is_pure_appearance_edit) or (_GAMEPLAY_RE.search(txt) and (luau_touched or studio_touched)):
        return {"required": "gameplay", "reason": "涉及玩法/UI/交互脚本，必须执行 Playtest 实机验收与 0 报错检查"}

    if studio_touched or model_touched or has_picks:
        return {"required": "visual", "reason": "涉及场景/模型改动，必须附带对齐机位实机截图或隔离四视图"}

    return {"required": "none", "reason": "纯文档/配置改动"}


def detect_cli_mutations(tool_events: list[dict[str, Any]], reply_text: str) -> dict[str, bool]:
    """Infer what a CLI provider touched/verified from its recorded tool events & summary.

    CRITICAL: For `studio_touched`, inspect ONLY actual invoked tool/command strings (`tool` + `detail`)
    and ignore `--help` / read-only shell output (`summary`) so `gamecraft --help` NEVER falsely sets
    `studio_mutated=True` or triggers `studio_auto_save`!
    """
    events = tool_events or []
    invoked_chunks: list[str] = []
    studio_touched = False
    script_changed = False
    for e in events:
        tname = str(e.get("tool") or "").strip().lower()
        detail = str(e.get("detail") or "").strip().lower()
        if e.get("ok") is False or e.get("error"):
            continue
        detail = re.sub(r"\bdreamcraft\b", "gamecraft", detail)
        invoked_chunks.append(f"{tname} {detail}")
        # Ignore read-only help / directory listing commands even if stdout lists subcommands
        if "--help" in detail or " -h" in detail or tname in ("read_file", "list_files", "update_steps", "system_message"):
            continue
        if re.search(r"\.luau?\b", detail) and (tname in ("write_file", "edit_file", "apply_patch")
                or re.search(r">|\b(?:write_text|write_bytes|tee|set-content|out-file)\b", detail)):
            script_changed = True
        if tname in (
            "studio_execute_luau",
            "studio_apply_scene_patch",
            "studio_sync_script",
            "studio_delete",
            "studio_move",
            "execute_luau",
        ):
            studio_touched = True
        elif any(
            cmd in detail
            for cmd in (
                "gamecraft execute-luau",
                "gamecraft scene-patch",
                "/api/studio/execute-luau",
                "/api/studio/scene-patch",
                "studio_execute_luau",
                "studio_apply_scene_patch",
            )
        ):
            studio_touched = True

    joined_invoked = " ".join(invoked_chunks)
    joined_all = " ".join(
        f"{e.get('tool', '')} {e.get('detail', '')} {e.get('summary', '')}" for e in events
        if e.get("ok") is not False and not e.get("error")
    ).lower()
    txt = (reply_text or "").lower()

    code_touched = any(k in joined_invoked for k in ("write_file", "edit_file", ".luau", ".py", ".ts", ".tsx"))
    model_touched = any(k in joined_invoked for k in ("sculta", "forma", "blender", ".glb"))
    motion_verified = "motion" in joined_invoked or ("webp" in txt and "帧" in txt)
    gameplay_verified = "verify-gameplay" in joined_invoked or "verify_gameplay" in joined_invoked or "playtest" in joined_invoked
    visual_verified = any(
        k in joined_all for k in ("gamecraft capture", "studio_capture_snapshot", "isolate", "snapshot", "render_png")
    )
    return {
        "studio_touched": studio_touched,
        "code_touched": code_touched,
        "script_changed": script_changed,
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
    delivery_target: str = "",
    deliverable: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Enforce code-level verification gate; auto-run missing checks when Studio is online."""
    req = contract.get("required") or "none"
    eff_delivery = str(delivery_target or "").strip().lower()
    if eff_delivery not in ("local_model", "studio_scene", "both", "other"):
        eff_delivery = infer_delivery_target(
            user_text,
            workflow_domain=str(getattr(executor, "turn_workflow_domain", "") or ""),
            has_picks=bool(picks),
        )
    if contract.get("deliveryTarget") == "local_model" and eff_delivery != "both":
        eff_delivery = "local_model"
    local_visual = req == "visual" and eff_delivery == "local_model"
    if allow_studio and not local_visual and getattr(executor, "studio_disconnected", False):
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
    if allow_studio and not local_visual:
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

    # 0.2) Offline/Online 3D Model Deep Audit Gate (auto-runs deep_audit=True on newly produced 3D models)
    touched_models = list(getattr(executor, "touched_model_paths", None) or [])
    if touched_models and not getattr(executor, "deep_model_audited", False) and project_root and project_root.is_dir():
        try:
            from ..engines.platforms import get_platform_adapter

            adapter = get_platform_adapter(getattr(executor, "project_kind", "roblox"))
            all_models_ok = True
            for mp in touched_models[-2:]:
                await _say(f"硬验收门禁：正在对产出模型 `{mp}` 运行深度拓扑回读质检…")
                mrep = await adapter.check_model(project_root, rel_path=mp, deep_audit=True)
                if not mrep.get("passed", True):
                    all_models_ok = False
                    for merr in (mrep.get("errors") or [])[:5]:
                        msg = merr.get("message") if isinstance(merr, dict) else str(merr)
                        defects.append(f"3D 模型深度质检拦截 `{mp}`: {msg}")
            if all_models_ok and hasattr(executor, "deep_model_audited"):
                executor.deep_model_audited = True
        except Exception:
            pass

    # 0.3) Remote Anti-Cheat Security Gate (auto-runs static + live security check when gameplay/Remotes are touched)
    remote_scripts = list(getattr(executor, "remote_scripts_touched", None) or [])
    should_sec_check = (req == "gameplay" or bool(remote_scripts)) and not getattr(executor, "security_verified", False)
    if should_sec_check and project_root and project_root.is_dir():
        try:
            from ..engines.platforms import get_platform_adapter

            adapter = get_platform_adapter(getattr(executor, "project_kind", "roblox"))
            await _say("硬验收门禁：正在执行防外挂 Remote 安全审计…")
            sec_rep = await adapter.check_security(
                studio_bridge if (allow_studio and studio_online) else None,
                project_root,
                max_remotes=16,
                stop_after=True,
            )
            if not sec_rep.get("passed", True):
                for fnd in (sec_rep.get("findings") or [])[:6]:
                    sev = str(fnd.get("severity") or "").lower()
                    if sev in ("critical", "high"):
                        defects.append(
                            f"防外挂安全门禁拦截 [{fnd.get('target') or fnd.get('file', '')}]: {fnd.get('message', '')}"
                        )
            elif hasattr(executor, "security_verified"):
                executor.security_verified = True
        except Exception:
            pass

    # 0.5) Guard against explicitly-failed Studio mutations & over-mutation violations
    # (ALWAYS checked regardless of require_mutation!) AND empty-mutation continuous stages.
    last_mut_failed = bool(getattr(executor, "studio_last_mutation_failed", False))
    over_mut_defects = [str(x) for x in (getattr(executor, "studio_over_mutation_defects", None) or []) if str(x).strip()]
    for od in over_mut_defects:
        defects.append(f"越界修改/违反保留约束：{od}。请立即将误改部件恢复至原始值并重新回读核验。")
    did_mutate = bool(
        getattr(executor, "studio_mutation_confirmed", False)
        or getattr(executor, "studio_mutated", False)
        or getattr(executor, "code_touched_files", None)
        or getattr(executor, "model_touched", False)
        or sig.get("studio_touched")
        or sig.get("code_touched")
        or sig.get("model_touched")
    )
    if last_mut_failed:
        fail_reasons = ", ".join(str(x) for x in (getattr(executor, "studio_failed_mutations", None) or [])[-3:])
        if not did_mutate:
            defects.append(
                f"本阶段「{stage_title or '构建阶段'}」尝试写入 Studio 但执行明确失败或未确认生效"
                + (f"（原因：{fail_reasons}）" if fail_reasons else "")
                + "。截图证据不能抵消写入失败，请修复目标定位并重新确认真实回读结果。"
            )
        else:
            defects.append(
                f"本阶段「{stage_title or '构建阶段'}」最近一次 Studio 写入未确认生效"
                + (f"（原因：{fail_reasons}）" if fail_reasons else "")
                + "；此前已确认的写入已保留，但须修复最近一次失败或读回确认后方可交卷。"
            )
    elif require_mutation and not did_mutate:
        exhausted_hint = "（工具调用步数已用满仍未落盘改动）" if getattr(executor, "loop_exhausted", False) else ""
        defects.append(
            f"本阶段「{stage_title or '构建阶段'}」仅完成了只读探测或改动前拍照{exhausted_hint}，未对 Studio 场景或项目文件执行任何实际修改。"
            "严禁仅口头承诺「我会做…」，请立刻直接执行实际写入修改，改完后再按对齐机位重新拍改后对比图。"
        )

    if not allow_studio and not local_visual:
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

    elif req == "ui":
        await _say("硬验收门禁：正在运行四端多屏 UI 越界/重叠/触控体检…")
        try:
            from ..engines.platforms import get_platform_adapter

            adapter = get_platform_adapter(getattr(executor, "project_kind", "roblox"))
            ui_rep = await adapter.check_ui(
                studio_bridge if studio_online else None,
                project_root,
                project_id=project_id,
            )
            evidence_kind = "ui_audit"
            if isinstance(ui_rep.get("snapshotPayload"), dict):
                executor.latest_snapshot_payload = ui_rep["snapshotPayload"]
                if hasattr(executor, "latest_visual_kind"):
                    executor.latest_visual_kind = "snapshot"
                executor.visual_verified = True
            if not ui_rep.get("passed", True):
                for fnd in (ui_rep.get("findings") or [])[:6]:
                    if str(fnd.get("severity") or "").lower() in ("critical", "high"):
                        defects.append(
                            f"多屏 UI 体检拦截 [{fnd.get('device', 'all')}] {fnd.get('target', '')}: {fnd.get('message', '')}"
                        )
        except Exception as exc:
            defects.append(f"多屏 UI 门禁执行异常：{exc}")
        # Dual UI gate: also verify live Playtest first-screen 0-error boot when Studio is connected
        if studio_online and not getattr(executor, "gameplay_verified", False) and not sig.get("gameplay_verified"):
            await _say("硬验收门禁：自动运行 Playtest 复核 UI 首屏与控制台 0 报错…")
            try:
                gp_ui = await verify_studio_gameplay(
                    studio_bridge,
                    project_id,
                    project_root,
                    test_goal=f"UI 首屏与交互零报错验效：{user_text[:80]}",
                    capture_motion=False,
                    stop_after=True,
                )
                executor.latest_gameplay_result = gp_ui
                executor.gameplay_verified = True
                executor.gameplay_passed = bool(gp_ui["passed"])
                executor.gameplay_errors = list(gp_ui.get("errors") or [])
                for err in (gp_ui.get("errors") or [])[:5]:
                    defects.append(f"UI Playtest 运行期报错：{err}")
            except Exception as exc:
                defects.append(f"UI Playtest 首屏门禁异常：{exc}")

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
                if getattr(executor, "model_touched", False) and not getattr(executor, "latest_render_path", None):
                    defects.append("离线动作/动画阶段改动了 3D 模型，但未产出多帧 Blender 渲染或关键帧分解预览图，请先渲染多帧分解图再交卷。")
                elif not defects:
                    return {
                        "passed": True,
                        "required": req,
                        "skippedOffline": True,
                        "detail": "Studio 未连接，已完成离线校验并跳过实机动态预览门禁",
                        "defects": [],
                        "reworkPrompt": "",
                    }
        else:
            evidence_kind = "motion_preview"

    elif req == "visual":
        if eff_delivery in ("local_model", "both"):
            deliv = deliverable if isinstance(deliverable, dict) else getattr(executor, "turn_deliverable", None)
            deliv_ok = isinstance(deliv, dict) and deliv.get("status") == "ready"
            has_valid_model = bool(
                deliv_ok and (
                    deliv.get("primaryAsset")
                    or deliv.get("draftId")
                    or int(deliv.get("meshCount") or 0) > 0
                    or int(deliv.get("partCount") or 0) > 0
                )
            )
            has_preview = bool(
                deliv_ok and (
                    deliv.get("previewType") == "interactive_3d"
                    or bool(deliv.get("previewImage"))
                    or bool(deliv.get("previewImageUrl"))
                )
            )
            if not has_valid_model:
                err_detail = str((deliv or {}).get("error") or "").strip() if isinstance(deliv, dict) else ""
                defects.append(
                    "本地建模交付缺少本轮可解析的模型产物（GLB 或参数化草稿）"
                    + (f"：{err_detail}" if err_detail else "")
                    + "，严禁以空白 Studio 视口截图替代模型交付。"
                )
            elif not has_preview:
                defects.append("本地建模产物已生成，但缺少可展示的模型预览图或交互 3D 预览。")
            else:
                evidence_kind = "local_model_deliverable"

            if eff_delivery == "both":
                placed = bool(
                    (isinstance(deliv, dict) and deliv.get("placedInStudio"))
                    or getattr(executor, "studio_mutation_confirmed", False)
                    or getattr(executor, "studio_mutated", False)
                )
                if not placed:
                    defects.append("用户要求同时放入场景/Studio，但本轮尚未确认实机投放成功。")
                else:
                    evidence_kind = "local_model_and_studio"
        elif not executor.visual_verified and not sig.get("visual_verified"):
            if studio_online:
                has_spatial_fallback = bool(
                    getattr(executor, "spatial_readback_verified", False)
                    or getattr(executor, "studio_mutation_confirmed", False)
                )
                capture_known_unavailable = bool(getattr(executor, "capture_unavailable", False))
                if capture_known_unavailable and has_spatial_fallback and not last_mut_failed and not over_mut_defects:
                    evidence_kind = "live_spatial_readback"
                else:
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
                        if has_spatial_fallback and not last_mut_failed and not over_mut_defects:
                            if hasattr(executor, "capture_unavailable"):
                                executor.capture_unavailable = True
                            evidence_kind = "live_spatial_readback"
                        else:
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
        "deliveryTarget": eff_delivery,
        "evidenceKind": evidence_kind,
        "criticDisplayStatus": "not_run",
        "visualReviewed": False,
        "detail": "硬验收通过" if passed else f"门禁拦截（{len(defects)} 项待修复）",
        "defects": defects,
        "reworkPrompt": rework_prompt,
    }


# ---------------------------------------------------------------------------
# 4. Independent Cold-Eye Visual Critic
# ---------------------------------------------------------------------------
CRITIC_SYSTEM_PROMPT = """你是独立的游戏技术美术总监（冷眼视觉评审员）。你完全独立于执行者，不相信任何口头“已完成”声明，只以眼前实拍画面和效果图为准。

请按 4 维 10 分制严格审视画面，必须输出纯 JSON（不要 markdown 代码块或额外解释）：
{
  "score": 0.0 到 10.0 的总分（应等于 breakdown 四项之和）,
  "breakdown": {
    "composition_silhouette": 0.0 到 3.0（构图、比例、大剪影辨识度与形体节奏）,
    "lighting_readability": 0.0 到 3.0（光影层次、夜景可读性、防死黑/过曝与局域光防溢染）,
    "materials_pbr": 0.0 到 3.0（粗糙度反差、边缘磨损/积灰自然度、UV 清晰度、杜绝塑料/发霉噪点）,
    "details_joints": 0.0 到 1.0（物理承托接缝、关节嵌套、武器握持贴合与无穿模漏底）
  },
  "pass": true 或 false (score >= 8.0 且无 high 级硬伤才为 true；若仅为常规场景微调可放宽至 >= 7.5 且无 high 级硬伤),
  "summary": "一句客观精炼的总评（中文，40字内）",
  "defects": [
    {"severity": "high|medium|low", "area": "具体区域/部件", "issue": "肉眼可见的具体问题", "fix": "可直接落地的修改动作"}
  ]
}

评审硬标准（以下任意一项出现必须判 high 级缺陷并打回）：
1. 至少给出 3 条具体观察/缺陷（即便高分也给出可提升项）。
2. 若提供了「目标效果图」，逐项核对：天空光影色调、地面草色与色彩饱和度、地形层次与主地标构图、植被疏密。
3. 严查场景硬伤：悬空穿模、大块未上材质灰白模、塑料盒感无倒角、镜头被树冠/墙体遮挡、画面过暗/过曝、近光源溢染角色衣着。
4. 严查 3D 资产硬伤：圆柱/球体偷懒堆砌（如圆球手掌、平板硬纸板衣摆、橡皮泥软装）、兜帽/面罩/长裙低角度空壳透空、法线反转导致纯黑或半灰半黑、断肢/浮空重复挂件、握柄脱离手掌、UV 糊成马赛克或粗噪点发霉。"""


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
        raw_bd = data.get("breakdown") if isinstance(data.get("breakdown"), dict) else None
        breakdown: dict[str, float] | None = None
        if raw_bd:
            cs = max(0.0, min(3.0, round(float(raw_bd.get("composition_silhouette", 0.0)), 1)))
            lr = max(0.0, min(3.0, round(float(raw_bd.get("lighting_readability", 0.0)), 1)))
            mp = max(0.0, min(3.0, round(float(raw_bd.get("materials_pbr", 0.0)), 1)))
            dj = max(0.0, min(1.0, round(float(raw_bd.get("details_joints", 0.0)), 1)))
            breakdown = {
                "composition_silhouette": cs,
                "lighting_readability": lr,
                "materials_pbr": mp,
                "details_joints": dj,
            }
        if "score" in data and data.get("score") is not None:
            score = float(data.get("score", 7.0))
        elif breakdown is not None:
            score = sum(breakdown.values())
        else:
            score = 7.0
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
        out: dict[str, Any] = {
            "skipped": False,
            "score": score,
            "pass": passed,
            "summary": str(data.get("summary") or "视觉评审完成")[:140],
            "defects": defects,
        }
        if breakdown is not None:
            out["breakdown"] = breakdown
        return out
    except Exception:
        return None


def evaluate_critic_stall(
    prior_history: list[dict[str, Any]],
    current_verdict: dict[str, Any],
) -> dict[str, Any]:
    """Detect stagnant visual-refinement loops and enforce architectural pivot or user stop-loss."""
    if not current_verdict or current_verdict.get("skipped") or current_verdict.get("pass"):
        return {"status": "ok", "delta": None, "repeatedAreas": [], "escalateInstruction": ""}

    valid_prev = [
        h for h in (prior_history or [])
        if isinstance(h, dict) and h.get("score") is not None and not h.get("passed", False)
    ]
    if not valid_prev:
        return {"status": "ok", "delta": None, "repeatedAreas": [], "escalateInstruction": ""}

    prev = valid_prev[-1]
    prev_score = float(prev.get("score", 0.0))
    curr_score = float(current_verdict.get("score", 0.0))
    delta = round(curr_score - prev_score, 2)

    generic_areas = {"画面", "整体", "全局", "模型", "场景", ""}
    prev_areas = {
        str(a).strip().lower()
        for a in (prev.get("areas") or [])
        if str(a).strip().lower() not in generic_areas
    }
    curr_areas = {
        str(d.get("area") or "").strip().lower()
        for d in (current_verdict.get("defects") or [])
        if isinstance(d, dict) and str(d.get("severity") or "").lower() in ("high", "medium")
        and str(d.get("area") or "").strip().lower() not in generic_areas
    }
    repeated = sorted(prev_areas & curr_areas)

    if bool(prev.get("escalated")) and delta < 1.0:
        return {
            "status": "stalled",
            "delta": delta,
            "repeatedAreas": repeated,
            "escalateInstruction": "",
        }

    if delta < 1.0 or bool(repeated):
        rep_txt = f"；重复未愈缺陷区域：{'、'.join(repeated[:4])}" if repeated else ""
        return {
            "status": "stall_approaching",
            "delta": delta,
            "repeatedAreas": repeated,
            "escalateInstruction": (
                f"=== 【停滞止损预警 · 评分涨幅 {delta:+.1f} < 1.0{rep_txt}】 ===\n"
                "严禁继续微调噪点、色值或小位移敷衍！本轮必须执行**架构级重构**，例如：\n"
                "1. 3D 资产：停止单脚本硬凑整个人物，改用「分件锁定」先修好核心主件，或改用真实 Blender 栈（Subdivision+Edge Crease+Solidify / 高度图 Displace / Exact Boolean / Cloth Sim），拆分独立 PBR UV 套；\n"
                "2. 场景布局：先用 `studio_scene_graph` 重查精确地形高度与占位 AABB，用批量射线贴地和重构光影预设一次到位。"
            ),
        }

    return {"status": "ok", "delta": delta, "repeatedAreas": [], "escalateInstruction": ""}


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
        if prov in ("cli_agy", "cli_codex", "cli_claude", "cli_gemini"):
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
        candidates.append(("openai_compat", "gpt-4.1-mini"))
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
    metrics_acc: Any | None = None,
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
                            timeout=45.0,
                        )
                        if metrics_acc is not None:
                            metrics_acc.add_usage(resp.get("usageMetadata"), source="gemini_critic", model=cfg["model"])
                        raw_text, _, _ = parse_gemini_response(resp)
                    elif proto == "anthropic":
                        ad_a = AnthropicAPIAdapter(api_key=cfg["apiKey"], base_url=cfg["baseUrl"], model=cfg["model"])
                        resp = await ad_a.messages(
                            system_prompt=CRITIC_SYSTEM_PROMPT,
                            messages=[{"role": "user", "content": build_anthropic_user_content(user_prompt, images)}],
                            tools=None,
                            timeout=45.0,
                        )
                        if metrics_acc is not None:
                            metrics_acc.add_usage(resp.get("usage"), source="anthropic_critic", model=cfg["model"])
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
        elif allow_cli_fallback and active_provider in ("cli_agy", "cli_codex", "cli_claude", "cli_gemini"):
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
    critic_history: list[dict[str, Any]] = [
        h for h in (facts.get("criticHistory") or []) if isinstance(h, dict)
    ]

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

    # Retain the legacy user_text parameter for compatibility. Free text is
    # history, never a typed request to promote a phrase to a durable decision.

    if critic and not critic.get("skipped"):
        if critic.get("pass"):
            open_issues = []
            critic_history = []
        else:
            open_issues = [
                f"[{d.get('area', '')}] {d.get('issue', '')}"
                for d in (critic.get("defects") or [])[:4]
                if d.get("issue")
            ]
            areas = [
                str(d.get("area") or "").strip()
                for d in (critic.get("defects") or [])[:6]
                if isinstance(d, dict) and str(d.get("severity") or "").lower() in ("high", "medium")
            ]
            critic_history.append(
                {
                    "score": float(critic.get("score") or 0.0),
                    "passed": False,
                    "areas": areas,
                    "escalated": bool(critic.get("escalated") or (critic.get("stall") or {}).get("status") == "stall_approaching"),
                }
            )
            critic_history = critic_history[-6:]

    facts = {
        "knownCoordinates": _dedupe_tail(coords, 14),
        "touchedAssets": _dedupe_tail(assets, 18),
        "completedStages": _dedupe_tail(stages, 12),
        "userDecisions": _dedupe_tail(decisions, 10),
        "openIssues": _dedupe_tail(open_issues, 6),
        "criticHistory": critic_history,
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
        # list_messages reads only the newest 200 rows. Query one bounded
        # excerpt from the omitted prefix instead of loading the entire chat.
        anchor = user_goals[0] if len(user_goals) > 6 else ""
        if total_msgs > len(msgs):
            with closing(db._connect()) as con:
                first = con.execute(
                    """SELECT substr(content,1,520) FROM (
                        SELECT role,content FROM messages WHERE session_id=?
                        ORDER BY created_at,rowid LIMIT ?
                    ) WHERE role='user' AND length(trim(content))>0 LIMIT 1""",
                    (session_id, total_msgs - len(msgs)),
                ).fetchone()
            if first:
                anchor = re.sub(r"\s+", " ", first[0]).strip()[:110]
        if anchor:
            lines.append("早期需求片段（以之后修正为准） " + anchor)
        if user_goals:
            lines.append("**核心需求脉络：**")
            for g in user_goals[-6:]:
                lines.append(f"- {g}")
        if ai_outcomes:
            lines.append("**助手历史回复片段（未经核实）**")
            for a in ai_outcomes[-5:]:
                lines.append(f"- {a}")
        if facts["knownCoordinates"]:
            lines.append("**已锁定实机坐标/路径：** " + "；".join(facts["knownCoordinates"][-8:]))
        if facts["touchedAssets"]:
            lines.append("**已改动文件/资产：** " + "、".join(facts["touchedAssets"][-10:]))
        if facts["userDecisions"]:
            lines.append("**历史偏好记录（以最新要求为准）** " + "；".join(facts["userDecisions"][-5:]))
        if facts["openIssues"]:
            lines.append("**待跟进视觉/运行问题：** " + "；".join(facts["openIssues"]))
        from ..memory.store import _sanitize_memory_text

        summary_md = _sanitize_memory_text("\n".join(lines))[:2400]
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
        summary_s = str(mem.get("summary_md") or "")[:1400]
        if summary_s:
            parts.append(summary_s)
        facts = mem.get("facts") or {}
        # Deduplicate against summary_md so coordinates/assets/decisions aren't billed twice in the same prompt!
        new_coords = [c for c in (facts.get("knownCoordinates") or [])[-6:] if c and c not in summary_s]
        if new_coords:
            parts.append("- 最新实机坐标/路径：" + "；".join(new_coords))
        new_assets = [a for a in (facts.get("touchedAssets") or [])[-8:] if a and a not in summary_s]
        if new_assets:
            parts.append("- 本会话已改动文件：" + "、".join(new_assets))
        new_decs = [d for d in (facts.get("userDecisions") or [])[-4:] if d and d not in summary_s]
        if new_decs:
            parts.append("- 用户偏好/禁令：" + "；".join(new_decs))
        new_issues = [i for i in (facts.get("openIssues") or []) if i and i not in summary_s]
        if new_issues:
            parts.append("- 上轮遗留待修问题：" + "；".join(new_issues))

    if journal:
        parts.append("近期运行记录：")
        for jr in reversed(journal[:4]):
            st = jr.get("stage_title") or ("持续" if jr.get("speed") in ("continuous", "auto") else "快速")
            crit = jr.get("critic") or {}
            c_txt = f" · 评审 {crit.get('score')}/10" if crit and not crit.get("skipped") and crit.get("score") is not None else ""
            parts.append(f"- [{jr.get('created_at', '')[11:19]}] {st} ({jr.get('status')}){c_txt}：{str(jr.get('summary') or '')[:90]}")

    return "\n".join(parts)[:2300]
