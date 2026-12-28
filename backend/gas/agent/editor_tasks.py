import json
import math
import re
import time


STEER_DISPATCH_PRE_ABORTED = "pre_dispatch_aborted"
STEER_DISPATCH_UNKNOWN = "dispatched_unknown"
STEER_DISPATCH_COMMITTED = "committed_verified"

OUTCOME_ABORTED_PRE_DISPATCH = "aborted_pre_dispatch"
OUTCOME_DISPATCHED_UNKNOWN = "dispatched_unknown"
OUTCOME_COMMITTED_VERIFIED = "committed_verified"


def classify_steer_dispatch_outcome(
    *,
    dispatched: bool,
    verified_committed: bool,
    interrupted_by_steer: bool,
    latest_version: str | None = None,
    steering_seq: int | None = None,
    initial_steering_seq: int | None = None,
) -> dict:
    """Classify the 3-state outcome when steering/disconnect interacts with a mutating step."""
    if verified_committed:
        out = {
            "interruptedBySteer": bool(interrupted_by_steer),
            "steerDispatchState": STEER_DISPATCH_COMMITTED,
            "outcomeState": OUTCOME_COMMITTED_VERIFIED,
            "outcomeUnknown": False,
            "requiresReconcile": False,
            "retryAllowed": False,
            "verified": True,
        }
        if latest_version is not None and str(latest_version).strip():
            out["latestVersion"] = str(latest_version).strip()
    elif dispatched:
        out = {
            "interruptedBySteer": bool(interrupted_by_steer),
            "steerDispatchState": STEER_DISPATCH_UNKNOWN,
            "outcomeState": OUTCOME_DISPATCHED_UNKNOWN,
            "outcomeUnknown": True,
            "requiresReconcile": True,
            "retryAllowed": False,
            "verified": False,
        }
    else:
        out = {
            "interruptedBySteer": bool(interrupted_by_steer),
            "steerDispatchState": STEER_DISPATCH_PRE_ABORTED,
            "outcomeState": OUTCOME_ABORTED_PRE_DISPATCH,
            "outcomeUnknown": False,
            "requiresReconcile": False,
            "retryAllowed": True,
            "mutated": False,
            "verified": False,
        }
    if steering_seq is not None:
        out["steeringSeq"] = steering_seq
    if initial_steering_seq is not None:
        out["initialSteeringSeq"] = initial_steering_seq
    return out


class StageOutcomeUnknownError(ValueError):
    """Raised when a mutating stage command was dispatched but ACK/read-back is ambiguous or timed out."""

    def __init__(
        self,
        message: str,
        *,
        action: str = "",
        code: str = "OUTCOME_UNKNOWN",
        interrupted_by_steer: bool = False,
        steer_dispatch_state: str = STEER_DISPATCH_UNKNOWN,
        outcome_state: str = OUTCOME_DISPATCHED_UNKNOWN,
        retry_allowed: bool = False,
        reconcile_action: str = "",
    ) -> None:
        super().__init__(message)
        self.action = action
        self.code = code
        self.outcome_unknown = True
        self.requires_reconcile = True
        self.interrupted_by_steer = bool(interrupted_by_steer)
        self.steer_dispatch_state = str(steer_dispatch_state or STEER_DISPATCH_UNKNOWN)
        self.outcome_state = str(outcome_state or OUTCOME_DISPATCHED_UNKNOWN)
        self.retry_allowed = bool(retry_allowed)
        self.reconcile_action = str(reconcile_action or "")

    def to_dict(self) -> dict:
        out = {
            "ok": False,
            "status": "unknown",
            "code": self.code,
            "action": self.action,
            "summary": str(self),
            "interruptedBySteer": self.interrupted_by_steer,
            "steerDispatchState": self.steer_dispatch_state,
            "outcomeState": self.outcome_state,
            "outcomeUnknown": True,
            "requiresReconcile": True,
            "retryAllowed": False,
        }
        if self.reconcile_action:
            out["reconcileAction"] = self.reconcile_action
        return out


_UNSET = object()


def read_steering_seq(ctx: dict | None) -> int | None:
    """Read current steering sequence number from ctx without inspecting natural language."""
    if not isinstance(ctx, dict):
        return None
    getter = ctx.get("getSteeringSeq")
    raw = None
    if callable(getter):
        try:
            raw = getter()
        except Exception:
            raw = None
    if raw is None:
        raw = ctx.get("steeringSeq")
    if raw is None:
        raw = ctx.get("steering_seq")
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def is_cancel_requested(ctx: dict | None) -> bool:
    """Check explicit cancelToken / cancelled state (never inspects free-text wording)."""
    if not isinstance(ctx, dict):
        return False
    if ctx.get("cancelled") is True or ctx.get("cancelRequested") is True:
        return True
    tok = ctx.get("cancelToken")
    if tok is None:
        tok = ctx.get("cancel_token")
    if tok is None:
        return False
    if isinstance(tok, bool):
        return tok
    if callable(tok):
        try:
            return bool(tok())
        except Exception:
            return False
    is_set = getattr(tok, "is_set", None)
    if callable(is_set):
        try:
            return bool(is_set())
        except Exception:
            return False
    if getattr(tok, "cancelled", False) is True:
        return True
    return False


def check_task_guard(
    ctx: dict | None,
    stage: str = "",
    *,
    initial_steering_seq: int | None = None,
    initial_selection=_UNSET,
    initial_selected_part=_UNSET,
) -> dict | None:
    """Deterministic pre-dispatch / pre-commit guard for stop, steeringSeq, selection, and scope."""
    if not isinstance(ctx, dict):
        return None
    if is_cancel_requested(ctx):
        return {
            "ok": False,
            "code": "CANCELLED_BY_STOP",
            "status": "cancelled",
            "stage": stage,
            "mutated": False,
            "verified": False,
            "outcomeUnknown": False,
            "requiresReconcile": False,
            "summary": "已收到停止指令，已冻结新派发并取消未提交修改。",
        }
    cur_steer = read_steering_seq(ctx)
    if initial_steering_seq is not None and cur_steer is not None and cur_steer > initial_steering_seq:
        return {
            "ok": False,
            "code": "USER_STEER_PENDING",
            "status": "stale_target",
            "stage": stage,
            "steeringSeq": cur_steer,
            "initialSteeringSeq": initial_steering_seq,
            **classify_steer_dispatch_outcome(
                dispatched=False,
                verified_committed=False,
                interrupted_by_steer=True,
                steering_seq=cur_steer,
                initial_steering_seq=initial_steering_seq,
            ),
            "summary": f"检测到新的用户纠偏（steeringSeq {initial_steering_seq} -> {cur_steer}），已拦截旧决策写入。",
        }
    if initial_selection is not _UNSET and ctx.get("selection") != initial_selection:
        return {
            "ok": False,
            "code": "SELECTION_CHANGED",
            "status": "stale_target",
            "stage": stage,
            "mutated": False,
            "verified": False,
            "outcomeUnknown": False,
            "requiresReconcile": False,
            "summary": "当前选区已变化，已拦截针对旧选区的写入。",
        }
    if initial_selected_part is not _UNSET:
        cur_part = (ctx.get("modelContext") or {}).get("selectedPartName") if isinstance(ctx.get("modelContext"), dict) else None
        if cur_part != initial_selected_part:
            return {
                "ok": False,
                "code": "SELECTION_CHANGED",
                "status": "stale_target",
                "stage": stage,
                "mutated": False,
                "verified": False,
                "outcomeUnknown": False,
                "requiresReconcile": False,
                "summary": "当前选中部件已变化，已拦截针对旧部件的写入。",
            }
    boundary_cb = ctx.get("_checkCommitBoundary")
    if callable(boundary_cb):
        abort = boundary_cb()
        if isinstance(abort, dict) and abort.get("ok") is False:
            res = {
                "ok": False,
                "code": str(abort.get("code") or abort.get("error") or "SCOPE_CHANGED").upper(),
                "status": str(abort.get("status") or "stale_target"),
                "stage": stage,
                "mutated": False,
                "verified": False,
                "summary": str(abort.get("summary") or abort.get("message") or "提交边界校验未通过，已放弃本次写入。"),
            }
            for passthrough_key in (
                "interruptedBySteer",
                "steerDispatchState",
                "outcomeState",
                "outcomeUnknown",
                "requiresReconcile",
                "retryAllowed",
                "steeringSeq",
                "initialSteeringSeq",
            ):
                if passthrough_key in abort:
                    res[passthrough_key] = abort[passthrough_key]
            return res
    ctx_ok = ctx.get("context_ok")
    if callable(ctx_ok) and not ctx_ok():
        return {
            "ok": False,
            "code": "SCOPE_CHANGED",
            "status": "rejected",
            "stage": stage,
            "mutated": False,
            "verified": False,
            "outcomeUnknown": False,
            "requiresReconcile": False,
            "summary": "工程、会话或场景已变化，停止操作。",
        }
    return None


def _response(text, editor="workbench"):
    try:
        data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I))
    except (AttributeError, ValueError, TypeError):
        raise ValueError("后台 Agent 未返回有效编辑方案，未修改。") from None
    if not isinstance(data, dict) or "error" in data:
        reason = str(data.get("error") or "").strip() if isinstance(data, dict) else ""
        if reason:
            if editor == "map":
                raise ValueError(
                    f"地图编辑器暂不支持该请求：{reason}（当前支持基于现有素材清单调整资产组合、数量、间距和随机种子）"
                )
            raise ValueError(f"后台 Agent 无法在{EDITORS.get(editor, '当前')}编辑器中完成该请求：{reason}")
        fallback = {
            "map": "地图编辑器未能生成有效布局方案，请说明要使用的素材、数量、间距或随机种子。",
            "vfx": "特效编辑器未能确认要调整的粒子层参数，请说明要修改哪一层特效及目标效果。",
            "entity": "实体角色配置器未能确认要修改的属性，请说明具体角色属性及目标数值。",
            "workbench": "后台 Agent 未能确认目标，请选中部件并说明修改要求。",
        }
        raise ValueError(fallback.get(editor, fallback["workbench"]))
    return data


def _valid_field(key, value):
    if key in ("pos", "size", "rot"):
        return isinstance(value, list) and len(value) == 3 and all(
            type(coord) in (int, float) and math.isfinite(coord) and abs(coord) <= 10000
            and (key != "size" or coord > 0) for coord in value)
    if key == "color":
        return isinstance(value, str) and bool(re.fullmatch(r"#[0-9a-fA-F]{6}", value))
    if key == "shape":
        return value in ("block", "ball", "sphere", "cylinder", "wedge", "cone")
    if key == "transparency":
        return type(value) in (int, float) and 0 <= value <= 1
    return False


def apply_part_edits(parts, plan):
    edits = plan.get("edits")
    if set(plan) != {"edits"} or not isinstance(edits, list) or not 1 <= len(edits) <= 256:
        raise ValueError("没有有效的部件修改清单。")
    updated = list(parts)
    seen = set()
    for edit in edits:
        if not isinstance(edit, dict):
            raise ValueError("部件格式不正确。")
        fields = dict(edit)
        index = fields.pop("index", None)
        name = fields.pop("name", None)
        if index == "new":
            if (not isinstance(name, str) or not name.strip() or len(name) > 80
                    or any(part and part["name"] == name for part in updated)
                    or not {"shape", "size", "pos", "color"} <= fields.keys()):
                raise ValueError("新增部件重名或数据不完整。")
            base = {"name": name}
        else:
            if (type(index) is not int or not 0 <= index < len(parts) or index in seen
                    or parts[index]["name"] != name):
                raise ValueError("部件名称与编号不匹配，未修改。")
            seen.add(index)
            if set(fields) == {"remove"} and fields["remove"] is True:
                updated[index] = None
                continue
            base = parts[index]
        if not fields or not all(_valid_field(key, value) for key, value in fields.items()):
            raise ValueError("部件参数无效，未修改。")
        # Static pose only. Validate incoming edits, never reinterpret an existing draft.
        if "rot" in fields and any(abs(angle) > math.tau for angle in fields["rot"]):
            raise ValueError(f"部件 {name} 的 rot 需要 XYZ 弧度，每轴限 ±2π（90° = 1.570796）。请换算后重试，未修改。")
        if index == "new":
            updated.append({**base, **fields})
        else:
            updated[index] = {**base, **fields}
    result = [part for part in updated if part is not None]
    if not 1 <= len(result) <= 256 or result == parts:
        raise ValueError("未生成有效变化，模型保持原状。")
    return result


def _generated_asset(raw, name, *, glowing=None):
    """Validate model geometry without saving a library entry during preview."""
    from ..engines.map_editor import AssetLibraryStore

    if not isinstance(raw, list) or not 1 <= len(raw) <= 32 or not all(isinstance(p, dict) for p in raw):
        raise ValueError("缺少模型生成的有效部件。")
    parts = apply_part_edits([], {"edits": [{**p, "index": "new"} for p in raw]})
    if any(p.get("transparency", 0) >= 1 or min(p["size"]) < 0.05 or
           any(abs(x) + size / 2 > 32 for x, size in zip(p["pos"], p["size"])) for p in parts):
        raise ValueError("素材包含不可见或超出范围的部件。")
    by_name = {p["name"]: p for p in parts}
    if glowing is not None:
        trunk = by_name.get("Trunk")
        if not trunk or "Crown" not in by_name or (glowing != ("Glow" in by_name)):
            raise ValueError("缺少方案要求的树干、树冠或发光部件。")
        if (trunk["shape"] not in ("block", "cylinder") or any(trunk.get("rot", [])) or
                abs(trunk["pos"][0]) > 0.01 or abs(trunk["pos"][2]) > 0.01 or
                abs(trunk["pos"][1] - trunk["size"][1] / 2) > 0.02):
            raise ValueError("树干未直立在地面原点。")
        if "Glow" in by_name:
            by_name["Glow"]["material"] = "Neon"
        parts = [trunk] + [p for p in parts if p is not trunk]
    footprint = [max(abs(p["pos"][i]) + p["size"][i] / 2 for p in parts) * (1 if i == 1 else 2)
                 for i in range(3)]
    asset = {"name": name, "parts": parts, "footprint": footprint, "triangles": 100 * len(parts),
             "color": by_name.get("Crown", parts[0])["color"], "material": "SmoothPlastic"}
    asset["assetId"] = "generated_" + AssetLibraryStore._compute_asset_version_id(asset)
    return AssetLibraryStore._ensure_asset_version_fields(asset)


_PART_SCHEMA = ("parts 为原创部件数组，1 到 32 项，每项含唯一 name、shape (block/ball/cylinder/wedge)、"
                "pos 中心坐标、size 尺寸（三维数组）、color (#RRGGBB)。Y 向上，地面 y=0，单轴范围 ±32。")


async def execute_forest_task(orchestrator, session, editor, bridge, *, option, denser, instruction="", **transaction):
    """Retired legacy entry. Only the host runtime may commit a model decision."""
    raise RuntimeError("旧执行入口已停用，请通过 AgentOrchestrator.run_turn 提交。")


async def stage_command(control, action, payload, *, pre_dispatch_check=None, post_dispatch_steer_check=None):
    if callable(pre_dispatch_check):
        abort = pre_dispatch_check()
        if isinstance(abort, dict) and abort.get("ok") is False:
            raise ValueError(str(abort.get("summary") or abort.get("error") or "操作已因状态变化中止。"))
    if not control:
        raise ValueError("建模编辑器未连接，未执行。")
    mutating = action in ("agent.stage_apply", "agent.restore_build", "agent.bind_draft")
    response = await control.dispatch_command(action, payload, source="editor_agent", wait_ack=True,timeout=15 if payload.get("refineId") else 6)
    result = response.get("result") or {}
    steer_interrupted = False
    if mutating and callable(post_dispatch_steer_check):
        try:
            steer_interrupted = bool(post_dispatch_steer_check())
        except Exception:
            steer_interrupted = False
    if isinstance(response, dict) and response.get("interruptedBySteer") is True:
        steer_interrupted = True
    if response.get("ackTimeout"):
        msg = result.get("error") or "未收到工作台画面回执，请检查当前预览。"
        if mutating:
            raise StageOutcomeUnknownError(
                msg,
                action=action,
                code="ACK_TIMEOUT",
                interrupted_by_steer=steer_interrupted,
                steer_dispatch_state=STEER_DISPATCH_UNKNOWN,
                outcome_state=OUTCOME_DISPATCHED_UNKNOWN,
            )
        raise ValueError(msg)
    if response.get("ok") is not True or result.get("ok") is not True:
        msg = result.get("error") or "未收到工作台画面回执，请检查当前预览。"
        if mutating and not result and response.get("dispatched") is True:
            raise StageOutcomeUnknownError(
                msg,
                action=action,
                code="OUTCOME_UNKNOWN",
                interrupted_by_steer=steer_interrupted,
                steer_dispatch_state=STEER_DISPATCH_UNKNOWN,
                outcome_state=OUTCOME_DISPATCHED_UNKNOWN,
            )
        raise ValueError(msg)
    return result


EDITORS = {"workbench": "建模", "map": "地图", "entity": "实体角色", "vfx": "特效"}
VFX_LIMITS = {"core.intensity": (0.4, 2), "sparks.rate": (8, 70), "smoke.opacity": (0.05, 1), "light.range": (4, 32)}
MAP_LIMITS = {"maxItems": (1, 120), "minSpacing": (1, 40), "seed": (0, 999999)}


async def read_stage(control, context, editor="workbench"):
    snapshot = await stage_command(control, "agent.stage_snapshot", {"editor": editor})
    if snapshot.get("loading"):
        raise ValueError("目标模型正在载入中，请稍候完成后再编辑。")
    if snapshot.get("ok") is False:
        raise ValueError(str(snapshot.get("error") or "目标模型载入失败，请重新选择目标。").strip())
    if ([snapshot.get("project"), snapshot.get("session")] != context or not snapshot.get("revision")
            or snapshot.get("editor", "workbench") != editor):
        raise ValueError("工程、会话或编辑器已切换，请重新选择。")
    if editor == "workbench":
        if snapshot.get("truncated"):
            raise ValueError("当前模型部件超过 64 个已被截断，为避免覆盖未载入部件已禁止编辑。")
        parts = snapshot.get("parts")
        if not isinstance(parts, list) or len(parts) > 256:
            raise ValueError("模型部件格式有误或超过 256 个部件。")
    elif editor not in EDITORS or not isinstance(snapshot.get("values"), dict) or not snapshot["values"]:
        raise ValueError("未取得可编辑的草稿。")
    return snapshot


def _checked_values(editor, snapshot, patch):
    values = dict(snapshot["values"])
    if not isinstance(patch, dict) or not patch or not patch.keys() <= values.keys():
        raise ValueError("后台方案含未知字段，未应用。")
    for key, value in patch.items():
        if editor == "vfx":
            layer, _, field = key.partition(".")
            if layer in ("core", "sparks", "smoke", "light"):
                if (field == "enabled" and type(value) is bool) or (field == "color" and _valid_field("color", value)):
                    continue
            bounds = VFX_LIMITS.get(key)
        elif editor == "map":
            if key == "assetIds" and isinstance(value, list) and 1 <= len(value) <= 12 and all(
                    isinstance(item, str) and item in snapshot["assets"] for item in value):
                continue
            bounds = MAP_LIMITS.get(key)
            if key in ("seed", "maxItems") and type(value) is not int:
                bounds = None
        else:
            field = snapshot["fields"][key]
            if type(values[key]) is bool and type(value) is bool:
                continue
            bounds = (field.get("min", -1000000), field.get("max", 1000000)) if type(values[key]) in (int, float) else None
        if not bounds or type(value) not in (int, float) or not bounds[0] <= value <= bounds[1]:
            raise ValueError("后台方案字段类型或范围不正确。")
    values.update(patch)
    if editor == "vfx":
        for layer in ("core", "sparks", "smoke", "light"):
            enabled = layer + ".enabled"
            if values.get(enabled) is False and any(k.startswith(layer + ".") and k != enabled for k in patch):
                raise ValueError("调整未启用的特效层时，后台方案须明确启用该层。")
            if values.get(enabled) is True and snapshot["values"].get(enabled) is False:
                if any(k.startswith(layer + ".") and k not in patch for k in values):
                    raise ValueError("请提供新特效层的颜色和参数，未套用默认效果。")
    if values.get("Health", 0) > values.get("MaxHealth", float("inf")):
        raise ValueError("生命值不能超过上限。")
    if values == snapshot["values"] and not (editor == "map" and not snapshot.get("placements")):
        raise ValueError("没有可应用的变化。")
    return values


def _compile(editor, snapshot, plan, map_editor):
    if editor == "workbench":
        return {"parts": apply_part_edits(snapshot["parts"], plan)}
    generated = None
    if editor == "map" and "parts" in plan:
        generated = _generated_asset(plan["parts"], "原创地图素材")
        plan = {k: v for k, v in plan.items() if k != "parts"}
        if not isinstance(plan.get("patch"), dict) or "assetIds" in plan["patch"]:
            raise ValueError("生成新素材时不能混用已有资产编号。")
        plan["patch"] = {**plan["patch"], "assetIds": [generated["assetId"]]}
        snapshot = {**snapshot, "assets": {generated["assetId"]: generated["name"]}}
    if set(plan) != {"patch"}:
        raise ValueError("编辑方案格式不正确。")
    values = _checked_values(editor, snapshot, plan["patch"])
    result = {"values": values}
    if editor == "map":
        from .creator_workbench_tools import _BUILTIN_ASSET_IDS
        ids = values["assetIds"]
        if not ids or any(a in _BUILTIN_ASSET_IDS for a in ids):
            raise ValueError("请生成原创部件或选择已入库的作品。")
        if not generated and len(ids) == 1 and ids[0].startswith("generated_"):
            previous = next((item for item in snapshot.get("placements", []) if item["assetId"] == ids[0]), None)
            if previous:
                generated = _generated_asset(previous.get("parts"), "原创地图素材")
        layout = map_editor.estimate_scatter(region=[-40, -40, 40, 40], asset_ids=values["assetIds"],
                                             seed=values["seed"], min_spacing=values["minSpacing"],
                                             max_items=values["maxItems"], density=0.02, generated_asset=generated)
        if not layout.get("ok") or not layout.get("placements"):
            raise ValueError("当前范围内没有可用落点。")
        result["placements"] = layout["placements"]
    return result


_UNSUPPORTED_UV_BAKE = re.compile(
    r"(?:展|展开|编辑|重排|拆|修|改|重画|绘制)?\s*uv|uv\s*(?:展开|贴图|映射|unwrap|map)|"
    r"手绘贴图|贴图绘制|贴图重画|画贴图|贴图烘焙|法线烘焙|烘焙法线|烘焙贴图|pbr\s*贴图|bake\s*(?:normal|texture|ao)",
    re.I,
)
_SINGLE_MESH_SPLIT_RE = re.compile(
    r"拆分|拆开|分离|分开|单独(?:改|修|调|换|变|拉|缩)|只(?:改|修|调|换|变)|局部(?:改|修|拆)|"
    r"灯罩|底座|灯柱|灯柄|树冠|树干|把手|扶手",
    re.I,
)


_UNSUPPORTED_SCENE_CLEAR_RE = re.compile(r"(?:清空|重置|删除全部|全部删除).{0,6}(?:整个)?(?:场景|地图|世界|工程)", re.I)


def check_unsupported_workbench_request(snapshot, instruction, adjustments=None):
    combined = " ".join([str(instruction or ""), *[str(x) for x in (adjustments or [])]]).strip()
    if not combined:
        return None
    if _UNSUPPORTED_SCENE_CLEAR_RE.search(combined):
        return "当前建模编辑器仅修改单个模型预览，不支持清空整个场景；如需清理场景请关闭建模预览或在主对话中操作。"
    if _UNSUPPORTED_UV_BAKE.search(combined):
        return (
            "当前建模编辑器暂不支持 UV 展开/编辑、手绘贴图或法线/PBR 贴图烘焙；"
            "目前支持多部件的尺寸、位置、旋转、基础形状、颜色与透明度精修，并准确放回 Studio 原位。"
        )
    if snapshot.get("isSingleMesh") and _SINGLE_MESH_SPLIT_RE.search(combined):
        return (
            "当前对象是单个 MeshPart 整体网格，暂不支持拆分或单独修改其中的局部子部件（也不支持 UV/贴图烘焙）；"
            "目前可对整体做缩放、染色或透明度调整，如需精修局部请先使用多部件 Model 或在外部建模软件拆分后再导入。"
        )
    return None


_BILINGUAL_PART_ALIASES: dict[str, tuple[str, ...]] = {
    "树干": ("trunk", "stem", "bark", "log"),
    "树冠": ("canopy", "foliage", "crown", "leaves", "leaf"),
    "树枝": ("branch", "limb", "twig"),
    "灯笼": ("lantern", "lamp", "light"),
    "灯罩": ("shade", "lampshade", "hood"),
    "灯杆": ("pole", "post", "pillar"),
    "底座": ("base", "stand", "pedestal", "foot"),
    "屋顶": ("roof", "gable", "eave"),
    "墙": ("wall",),
    "门": ("door", "gate"),
    "窗": ("window",),
    "房子": ("house", "cabin", "building", "hut"),
    "火焰": ("flame", "fire", "core"),
    "火星": ("spark", "sparks", "ember"),
    "烟雾": ("smoke",),
}


def _part_matches_constraint(part_name: str, constraint_target: str) -> bool:
    pname = str(part_name or "").strip().lower()
    ct = str(constraint_target or "").strip().lower()
    if not pname or not ct:
        return False
    if ct in pname or pname in ct:
        return True
    for zh_key, en_aliases in _BILINGUAL_PART_ALIASES.items():
        if zh_key in ct or ct in zh_key:
            if any(alias in pname for alias in en_aliases):
                return True
        if any(alias == ct or alias in ct for alias in en_aliases):
            if zh_key in pname or any(alias in pname for alias in en_aliases):
                return True
    return False


def _validate_workbench_constraints_before_apply(
    old_parts: list,
    new_parts: list,
    constraints: list,
) -> str | None:
    if not constraints or not isinstance(old_parts, list):
        return None
    preserve_constraints = [
        c for c in constraints
        if isinstance(c, dict) and c.get("kind") in ("preserve", "forbid_modify", "forbid_delete", "locked") and str(c.get("target") or "").strip()
    ]
    only_targets = [
        str(c.get("target") or "").strip()
        for c in constraints
        if isinstance(c, dict) and c.get("kind") == "only_modify" and str(c.get("target") or "").strip()
    ]
    new_by_name = {
        str(p.get("name") or "").strip(): p
        for p in (new_parts if isinstance(new_parts, list) else [])
        if isinstance(p, dict) and str(p.get("name") or "").strip()
    }
    compare_fields = ("size", "pos", "rot", "color", "transparency", "shape")
    for op in old_parts:
        if not isinstance(op, dict):
            continue
        pname = str(op.get("name") or "").strip()
        if not pname:
            continue
        matched_target = next(
            (c["target"] for c in preserve_constraints if _part_matches_constraint(pname, c.get("target", ""))),
            None,
        )
        blocked_reason = f"约束：保留「{matched_target}」" if matched_target else ""
        if not matched_target and only_targets:
            if not any(_part_matches_constraint(pname, ot) for ot in only_targets):
                blocked_reason = f"约束：仅修改「{'、'.join(only_targets)}」"
        if not blocked_reason:
            continue
        np = new_by_name.get(pname)
        if np is None:
            return f"规划方案试图删除受保护部件「{pname}」（{blocked_reason}），已拦截写回。"
        for field in compare_fields:
            ov = op.get(field)
            nv = np.get(field)
            if field == "color":
                if str(ov or "").lower() != str(nv or "").lower():
                    return f"规划方案改动了受保护部件「{pname}」的 {field}（{blocked_reason}），已拦截写回。"
            elif ov != nv:
                return f"规划方案改动了受保护部件「{pname}」的 {field}（{blocked_reason}），已拦截写回。"
    return None


_VFX_PROTECT_PREFIXES = (
    (("烟雾", "烟雾层", "smoke"), "smoke."),
    (("火星", "火花", "spark", "sparks"), "sparks."),
    (("核心", "焰心", "火焰", "火芯", "core"), "core."),
    (("灯光", "火光", "光源", "光晕", "light"), "light."),
)

_ENTITY_PROTECT_KEYS = (
    (("跳跃高度", "跳高", "跳跃", "jumpheight", "jumppower", "jump"), ("JumpHeight", "JumpPower")),
    (("移速", "移动速度", "跑速", "速度", "walkspeed", "speed"), ("WalkSpeed",)),
    (("生命上限", "最大生命", "血量上限", "maxhealth"), ("MaxHealth",)),
    (("血量", "生命值", "当前生命", "health"), ("Health",)),
)

_MAP_PROTECT_KEYS = (
    (("种子", "随机种子", "seed"), ("seed",)),
    (("间距", "最小间距", "minspacing", "spacing"), ("minSpacing",)),
    (("数量", "棵数", "最大数量", "maxitems", "count"), ("maxItems",)),
    (("素材", "资产", "assetids", "assets"), ("assetIds",)),
)


def _norm_val(val):
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("#"):
            return s.lower()
        return s
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return round(float(val), 4)
    return val


def _resolve_editor_keys_for_target(editor: str, target: str, all_keys: list) -> list:
    tlow = str(target or "").strip().lower()
    if not tlow:
        return []
    matched: list = []
    if editor == "vfx":
        for aliases, prefix in _VFX_PROTECT_PREFIXES:
            if any(a in tlow for a in aliases):
                matched.extend(k for k in all_keys if str(k).startswith(prefix))
        if not matched:
            matched.extend(k for k in all_keys if tlow in str(k).lower())
    elif editor == "entity":
        for aliases, keys in _ENTITY_PROTECT_KEYS:
            if any(a in tlow for a in aliases):
                matched.extend(k for k in keys if k in all_keys)
        if not matched:
            matched.extend(k for k in all_keys if tlow in str(k).lower())
    elif editor == "map":
        for aliases, keys in _MAP_PROTECT_KEYS:
            if any(a in tlow for a in aliases):
                matched.extend(k for k in keys if k in all_keys)
        if not matched:
            matched.extend(k for k in all_keys if tlow in str(k).lower())
    return list(dict.fromkeys(matched))


def _validate_values_constraints_before_apply(
    editor: str,
    old_values: dict,
    new_values: dict,
    constraints: list,
) -> str | None:
    if not constraints or not isinstance(old_values, dict) or not isinstance(new_values, dict):
        return None
    preserve_targets = [
        str(c.get("target") or "").strip()
        for c in constraints
        if isinstance(c, dict) and c.get("kind") in ("preserve", "forbid_modify", "forbid_delete", "locked") and str(c.get("target") or "").strip()
    ]
    only_targets = [
        str(c.get("target") or "").strip()
        for c in constraints
        if isinstance(c, dict) and c.get("kind") == "only_modify" and str(c.get("target") or "").strip()
    ]
    if not preserve_targets and not only_targets:
        return None
    all_keys = list(dict.fromkeys([*old_values.keys(), *new_values.keys()]))
    for target in preserve_targets:
        for key in _resolve_editor_keys_for_target(editor, target, all_keys):
            ov = _norm_val(old_values.get(key))
            nv = _norm_val(new_values.get(key))
            if ov != nv:
                return f"规划方案改动了受保护参数「{key}」（约束：保留「{target}」），已拦截写回。"
    if only_targets:
        allowed_keys: set = set()
        for target in only_targets:
            allowed_keys.update(_resolve_editor_keys_for_target(editor, target, all_keys))
        for key in all_keys:
            if key in allowed_keys:
                continue
            ov = _norm_val(old_values.get(key))
            nv = _norm_val(new_values.get(key))
            if ov != nv:
                return f"规划方案改动了白名单外受保护参数「{key}」（约束：仅修改「{'、'.join(only_targets)}」），已拦截写回。"
    return None


async def edit_stage(orchestrator, control, snapshot, instruction, current_context, *, progress, steering, map_editor, job_id=""):
    """Retired legacy entry. Only the host runtime may commit a model decision."""
    raise RuntimeError("旧执行入口已停用，请通过 AgentOrchestrator.run_turn 提交。")
