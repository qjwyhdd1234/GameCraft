"""End-to-End Feature Build Pipeline (`docs/design/.genex-builds.json` compatible).

Provides:
- Atomic read/write of `docs/design/.genex-builds.json` (preserving completed history)
- Smart feature goal decomposition into verifiable build steps
- Automatic step status lifecycle (`pending` -> `in_progress` -> `done`/`failed`) with proof archiving
- Breakpoint resume from the exact next unfinished build step across sessions
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import threading
from typing import Any
import uuid

_BUILDS_LOCK = threading.RLock()


VALID_STEP_STATUSES = {"pending", "in_progress", "done", "failed", "skipped"}

_FX_RE = re.compile(r"(特效|粒子|vfx|手感|动画|动作|震动|音效|shader|光效|拖尾)", re.IGNORECASE)
_MAP_BUILD_RE = re.compile(r"(地图|地形|板块|主岛|场景|植被|草地|建筑群|光照|氛围|效果图)", re.IGNORECASE)
_MODEL_BUILD_RE = re.compile(r"(建模|模型|道具|装备模型|角色模型|套装|武器|家具|glb|blender|sculta)", re.IGNORECASE)
_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*•]|\d+[\.、\)])\s+(.+)$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def builds_file_path(project_root: Path) -> Path:
    return project_root / "docs" / "design" / ".genex-builds.json"


def _slug_id(text: str, suffix: str = "") -> str:
    ascii_part = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:24]
    digest = hashlib.sha1((text or "step").encode("utf-8")).hexdigest()[:6]
    base = ascii_part if len(ascii_part) >= 4 else f"feat-{digest}"
    return f"{base}-{suffix}" if suffix else base


def load_builds(project_root: Path) -> dict[str, Any]:
    p = builds_file_path(project_root)
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                raw.setdefault("schemaVersion", 1)
                raw.setdefault("summary", "")
                raw.setdefault("updatedAt", _now_iso())
                if not isinstance(raw.get("steps"), list):
                    raw["steps"] = []
                return raw
        except (OSError, ValueError):
            pass
    return {
        "schemaVersion": 1,
        "summary": "",
        "updatedAt": _now_iso(),
        "steps": [],
    }


def save_builds(project_root: Path, data: dict[str, Any]) -> dict[str, Any]:
    with _BUILDS_LOCK:
        p = builds_file_path(project_root)
        p.parent.mkdir(parents=True, exist_ok=True)
        out = dict(data)
        out["schemaVersion"] = int(out.get("schemaVersion") or 1)
        out["updatedAt"] = _now_iso()
        if not isinstance(out.get("steps"), list):
            out["steps"] = []
        tmp = p.with_name(f"{p.name}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(p)
        return out


def builds_stats(data: dict[str, Any]) -> dict[str, int]:
    steps = data.get("steps") or []
    done = sum(1 for s in steps if s.get("status") == "done")
    in_prog = sum(1 for s in steps if s.get("status") == "in_progress")
    pending = sum(1 for s in steps if s.get("status") == "pending")
    failed = sum(1 for s in steps if s.get("status") == "failed")
    return {
        "total": len(steps),
        "done": done,
        "inProgress": in_prog,
        "pending": pending,
        "failed": failed,
    }


def get_next_resumable_step(project_root: Path) -> dict[str, Any] | None:
    """Return the first `in_progress`, `failed`, or `pending` build step for breakpoint resume."""
    data = load_builds(project_root)
    steps = data.get("steps") or []
    for preferred in ("in_progress", "failed", "pending"):
        for st in steps:
            if st.get("status") == preferred:
                return st
    return None


def get_resumable_steps(project_root: Path, *, step_id: str = "") -> list[dict[str, Any]]:
    data = load_builds(project_root)
    steps = data.get("steps") or []
    if step_id:
        return [s for s in steps if s.get("id") == step_id]
    return [s for s in steps if s.get("status") in ("in_progress", "pending", "failed")]


def decompose_feature_steps(feature_goal: str) -> list[dict[str, Any]]:
    """Decompose a feature request into verifiable, ordered build steps."""
    goal = (feature_goal or "").strip()
    if not goal:
        return []

    # 1) If user already supplied an explicit bulleted/numbered list (2+ items), honor it directly!
    explicit_items: list[str] = []
    for line in goal.splitlines():
        m = _BULLET_LINE_RE.match(line)
        if m:
            item = m.group(1).strip()
            if len(item) >= 3:
                explicit_items.append(item)
    if len(explicit_items) >= 2:
        out: list[dict[str, Any]] = []
        for idx, item in enumerate(explicit_items[:8], start=1):
            vk = "gameplay"
            if _FX_RE.search(item):
                vk = "motion"
            elif _MAP_BUILD_RE.search(item) or _MODEL_BUILD_RE.search(item):
                vk = "visual"
            out.append(
                {
                    "id": _slug_id(item, f"s{idx}"),
                    "title": item[:72],
                    "status": "pending",
                    "note": f"功能构建拆解第 {idx} 项",
                    "verifyKind": vk,
                    "focus": f"完成功能构建项「{item}」的代码/资产实现并验证通过。",
                }
            )
        return out

    short_name = re.sub(r"^(请|帮我|给我|现在|开始|做一个|制作|构建|实现|开发)\s*", "", goal)
    short_name = re.split(r"[。！？\n]", short_name)[0].strip()[:26] or "新功能"
    prefix = _slug_id(short_name)

    if _FX_RE.search(goal):
        raw = [
            (
                f"{prefix}-assets",
                f"{short_name} · 视觉素材与参数配置",
                "visual",
                f"准备或生成「{short_name}」所需贴图/粒子参数与配置表，确认风格统一。",
            ),
            (
                f"{prefix}-fx-impl",
                f"{short_name} · 触发逻辑与动态手感实现",
                "none",
                f"编写「{short_name}」客户端触发、缓动/反馈曲线与服务端同步脚本并写入 Studio。",
            ),
            (
                f"{prefix}-motion-qa",
                f"{short_name} · 多帧动效预览与 Playtest 0 报错验收",
                "motion",
                f"采集「{short_name}」多帧循环动态预览并运行 Playtest 验证控制台 0 运行期报错。",
            ),
        ]
    elif _MAP_BUILD_RE.search(goal):
        raw = [
            (
                f"{prefix}-lighting",
                f"{short_name} · 光影氛围与色板校准",
                "visual",
                f"按目标氛围/效果图校准「{short_name}」Lighting、Atmosphere 与基准色调。",
            ),
            (
                f"{prefix}-layout",
                f"{short_name} · 地形动线与主地标搭建",
                "visual",
                f"完成「{short_name}」地形起伏、动线与主建筑贴地落位，防止悬空与穿模。",
            ),
            (
                f"{prefix}-dressing",
                f"{short_name} · 分区植被装饰与细节丰满",
                "visual",
                f"分层布置「{short_name}」基础地被、灌木乔木与局域灯光点缀。",
            ),
            (
                f"{prefix}-audit",
                f"{short_name} · 全图体检与对齐机位终验",
                "visual",
                f"运行全图悬空/白模体检，按对齐机位拍终验图对比效果图并保存场景。",
            ),
        ]
    elif _MODEL_BUILD_RE.search(goal):
        raw = [
            (
                f"{prefix}-blockout",
                f"{short_name} · 主体比例与封闭白模",
                "visual",
                f"按硬表面(Sculta)/有机(Blender)分工构建「{short_name}」封闭比例主体（对照 5.5 studs 尺度）。",
            ),
            (
                f"{prefix}-detail-pbr",
                f"{short_name} · 倒角细节与 PBR 材质贴图",
                "visual",
                f"精修「{short_name}」结构倒角、层次细节与 4 通道 PBR 材质并登记资产目录。",
            ),
            (
                f"{prefix}-iso-qa",
                f"{short_name} · 隔离四视图棚拍与实机导入验收",
                "visual",
                f"导入 Studio 并做无损隔离四视图渲染，核验无穿模破面与光照表现。",
            ),
        ]
    else:
        # Default Gameplay / Feature System Build Pipeline (4 concrete milestones)
        raw = [
            (
                f"{prefix}-contract",
                f"{short_name} · 现状盘点与数据协议定义",
                "none",
                f"先读取相关既有脚本，明确「{short_name}」的数据模型、服务端权威校验边界与 Remote 通信契约，严禁破坏既有功能。",
            ),
            (
                f"{prefix}-server",
                f"{short_name} · 服务端与核心逻辑模块实现",
                "none",
                f"编写「{short_name}」核心业务模块与服务端权威处理脚本，做好边界校验、并发防重与错误兜底。",
            ),
            (
                f"{prefix}-client-ui",
                f"{short_name} · 客户端交互、UI 接线与 Studio 同步",
                "visual",
                f"实现「{short_name}」客户端交互控制、反馈与 HUD/UI 绑定，并将全部新改脚本同步进 Roblox Studio。",
            ),
            (
                f"{prefix}-playtest-qa",
                f"{short_name} · Playtest 实机跑测与 0 报错验收",
                "gameplay",
                f"启动真实 Playtest 触发「{short_name}」核心操作链路，抓动态交互图并确认控制台 0 运行期报错，最后保存场景。",
            ),
        ]

    return [
        {
            "id": sid,
            "title": title,
            "status": "pending",
            "note": focus,
            "verifyKind": vkind,
            "focus": focus,
        }
        for sid, title, vkind, focus in raw
    ]


def upsert_feature_plan(
    project_root: Path,
    *,
    goal: str = "",
    summary: str = "",
    steps: list[dict[str, Any]] | None = None,
    mode: str = "append",
    legacy_keyword_decomposition: bool = False,
) -> dict[str, Any]:
    """Create or merge model-authored build steps without losing done history.

    A live Agent must decide task decomposition. The old keyword decomposer is
    available only for explicit migration callers and is disabled by default.
    """
    with _BUILDS_LOCK:
        data = load_builds(project_root)
        existing: list[dict[str, Any]] = list(data.get("steps") or [])

        if steps:
            incoming_raw = steps
        elif legacy_keyword_decomposition:
            incoming_raw = decompose_feature_steps(goal)
        else:
            incoming_raw = [{
                "id": _slug_id(goal, "model-plan") if goal.strip() else "model-plan",
                "title": "模型自主规划（待模型提交步骤）",
                "status": "pending",
                "note": goal.strip()[:400],
                "verifyKind": "none",
                "focus": "由后台模型根据目标、观察和工具回执决定拆解、顺序与验证方式。",
            }]
        if not incoming_raw:
            raise ValueError("请提供功能需求描述或具体的 steps 列表")

        normalized: list[dict[str, Any]] = []
        for idx, st in enumerate(incoming_raw, start=1):
            title = str(st.get("title") or f"构建步骤 {idx}").strip()[:120]
            sid = str(st.get("id") or _slug_id(title, f"s{idx}")).strip()
            status = str(st.get("status") or "pending").strip()
            if status not in VALID_STEP_STATUSES:
                status = "pending"
            entry: dict[str, Any] = {
                "id": sid,
                "title": title,
                "status": status,
                "note": str(st.get("note") or st.get("focus") or "").strip()[:400],
            }
            if st.get("verifyKind"):
                entry["verifyKind"] = str(st["verifyKind"])
            if st.get("focus"):
                entry["focus"] = str(st["focus"])[:400]
            if st.get("proofPath"):
                entry["proofPath"] = str(st["proofPath"])
            normalized.append(entry)

        if mode == "replace_pending":
            kept = [s for s in existing if s.get("status") == "done"]
            seen_ids = {s.get("id") for s in kept}
            for st in normalized:
                if st["id"] in seen_ids:
                    st["id"] = f"{st['id']}-{len(kept) + 1}"
                kept.append(st)
                seen_ids.add(st["id"])
            data["steps"] = kept
        else:
            by_id = {str(s.get("id") or ""): i for i, s in enumerate(existing)}
            for st in normalized:
                if st["id"] in by_id:
                    idx_old = by_id[st["id"]]
                    merged = dict(existing[idx_old])
                    merged.update({k: v for k, v in st.items() if v != ""})
                    existing[idx_old] = merged
                else:
                    by_id[st["id"]] = len(existing)
                    existing.append(st)
            data["steps"] = existing

        if summary.strip():
            data["summary"] = summary.strip()[:500]
        elif goal.strip():
            stats = builds_stats(data)
            data["summary"] = f"功能构建：{goal.strip()[:120]}（已完成 {stats['done']}/{stats['total']} 项）"

        saved = save_builds(project_root, data)
        return {
            "ok": True,
            "addedSteps": normalized,
            "builds": saved,
            "stats": builds_stats(saved),
        }


def update_build_step(
    project_root: Path,
    *,
    step_id: str,
    status: str | None = None,
    title: str | None = None,
    note: str | None = None,
    proof_path: str | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    """Update (or upsert) one build step status/note/proof in `docs/design/.genex-builds.json`."""
    sid = (step_id or "").strip()
    if not sid:
        raise ValueError("step_id is required")
    if status is not None and status not in VALID_STEP_STATUSES:
        raise ValueError(f"Invalid build step status: {status}")

    with _BUILDS_LOCK:
        data = load_builds(project_root)
        steps: list[dict[str, Any]] = list(data.get("steps") or [])
        target: dict[str, Any] | None = None
        for st in steps:
            if st.get("id") == sid:
                target = st
                break

        if target is None:
            target = {
                "id": sid,
                "title": (title or sid).strip()[:120],
                "status": status or "pending",
                "note": (note or "").strip()[:400],
            }
            steps.append(target)
        else:
            if title is not None and title.strip():
                target["title"] = title.strip()[:120]
            if status is not None:
                target["status"] = status
            if note is not None:
                target["note"] = note.strip()[:400]
        if proof_path is not None and proof_path.strip():
            target["proofPath"] = proof_path.strip()

        data["steps"] = steps
        if summary is not None and summary.strip():
            data["summary"] = summary.strip()[:500]

        saved = save_builds(project_root, data)
        return {
            "ok": True,
            "step": target,
            "builds": saved,
            "stats": builds_stats(saved),
        }


def delete_build_step(project_root: Path, step_id: str) -> dict[str, Any]:
    with _BUILDS_LOCK:
        data = load_builds(project_root)
        before = len(data.get("steps") or [])
        data["steps"] = [s for s in (data.get("steps") or []) if s.get("id") != step_id]
        saved = save_builds(project_root, data)
        return {
            "ok": True,
            "removed": before - len(saved["steps"]),
            "builds": saved,
            "stats": builds_stats(saved),
        }


def archive_step_proof(project_root: Path, step_id: str, source_image: Path | None) -> str:
    """Copy a verified snapshot into `docs/proof/build_<step_id>.<ext>` and return relative POSIX path."""
    if not source_image or not source_image.is_file():
        return ""
    try:
        proof_dir = project_root / "docs" / "proof"
        proof_dir.mkdir(parents=True, exist_ok=True)
        safe_id = re.sub(r"[^a-zA-Z0-9_-]+", "_", step_id)[:48] or "step"
        ext = source_image.suffix.lower() if source_image.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else ".png"
        dst = proof_dir / f"build_{safe_id}{ext}"
        shutil.copy2(source_image, dst)
        return dst.relative_to(project_root).as_posix()
    except OSError:
        return ""


def build_steps_to_workflow_stages(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert `.genex-builds.json` steps into executable workflow stage descriptors."""
    stages: list[dict[str, Any]] = []
    for idx, st in enumerate(steps, start=1):
        title = str(st.get("title") or f"构建步骤 {idx}")
        focus = str(st.get("focus") or st.get("note") or f"实现并验证「{title}」")
        vkind = str(st.get("verifyKind") or "")
        if vkind not in ("none", "visual", "motion", "gameplay"):
            if _FX_RE.search(title + " " + focus):
                vkind = "motion"
            elif any(k in (title + " " + focus).lower() for k in ("playtest", "验收", "测试", "交互", "玩法", "hud", "ui", "脚本")):
                vkind = "gameplay"
            elif _MAP_BUILD_RE.search(title) or _MODEL_BUILD_RE.search(title):
                vkind = "visual"
            else:
                vkind = "auto"
        stages.append(
            {
                "index": idx,
                "id": str(st.get("id") or f"build-{idx}"),
                "buildStepId": str(st.get("id") or f"build-{idx}"),
                "title": title,
                "focus": focus,
                "gateKind": vkind,
                "shouldCritic": vkind == "visual",
                "status": "pending",
            }
        )
    return stages
