import asyncio
import json
import math
import re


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
        if index == "new":
            updated.append({**base, **fields})
        else:
            updated[index] = {**base, **fields}
    result = [part for part in updated if part is not None]
    if not 1 <= len(result) <= 256 or result == parts:
        raise ValueError("未生成有效变化，模型保持原状。")
    return result


async def execute_forest_task(orchestrator, session, editor, bridge, *, option, denser, **transaction):
    expected = {"choice": option["key"], "maxItems": 10 if denser else option["treeCount"],
                "minSpacing": 6 if denser else option["spacing"]}
    prompt = ("根据已选择的地图方案编译种植参数。仅返回 JSON，字段 choice（方案字母）、maxItems（最多棵数）、"
              "minSpacing（最小间距）。补种时固定为最多 10 棵、间距 6。不得改选、扩大范围或更改数量。\n"
              + json.dumps({"option": option, "补种": denser}, ensure_ascii=False))
    try:
        plan = _response(await orchestrator.plan_editor_task(session, prompt))
    except Exception:
        return {"ok": False, "error": "后台 Agent 未能生成种植计划，未修改地图。"}
    if plan != expected or not transaction["context_ok"]():
        return {"ok": False, "error": "后台方案与确认内容或目标不符，未种植。"}
    return await editor.plant_forest(bridge, option=option, denser=denser, **transaction)


async def stage_command(control, action, payload):
    if not control:
        raise ValueError("建模编辑器未连接，未执行。")
    response = await control.dispatch_command(action, payload, source="editor_agent", wait_ack=True)
    result = response.get("result") or {}
    if response.get("ok") is not True or result.get("ok") is not True or response.get("ackTimeout"):
        raise ValueError(result.get("error") or "未收到工作台画面回执，请检查当前预览。")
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
        if not isinstance(parts, list) or not 1 <= len(parts) <= 256:
            raise ValueError("模型为空或超过 256 个部件。")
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
    if values.get("Health", 0) > values.get("MaxHealth", float("inf")):
        raise ValueError("生命值不能超过上限。")
    if values == snapshot["values"] and not (editor == "map" and not snapshot.get("placements")):
        raise ValueError("没有可应用的变化。")
    return values


def _compile(editor, snapshot, plan, map_editor):
    if editor == "workbench":
        return {"parts": apply_part_edits(snapshot["parts"], plan)}
    if set(plan) != {"patch"}:
        raise ValueError("编辑方案格式不正确。")
    values = _checked_values(editor, snapshot, plan["patch"])
    result = {"values": values}
    if editor == "map":
        layout = map_editor.estimate_scatter(region=[-40, -40, 40, 40], asset_ids=values["assetIds"],
                                             seed=values["seed"], min_spacing=values["minSpacing"],
                                             max_items=values["maxItems"], density=0.02)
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
    from ..engines.intent_resolution import extract_constraints, resolve_intent

    editor = snapshot.get("editor", "workbench")
    label = EDITORS[editor]
    locked_target_oid = str(snapshot.get("targetObjectId") or snapshot.get("objectId") or "").strip()
    locked_target_path = str(snapshot.get("targetPath") or snapshot.get("path") or "").strip()

    if editor == "workbench":
        unsupported = check_unsupported_workbench_request(snapshot, instruction, steering.get("notes"))
        if unsupported:
            raise ValueError(unsupported)

    # Deterministic intent gate before any LLM planning call
    sel_part = str(snapshot.get("selectedPartName") or snapshot.get("selectedPart") or "").strip()
    entry_intent = resolve_intent(
        instruction,
        workbench_ctx={"open": True, "activeEditor": editor, "selectedPart": sel_part},
    )
    entry_strategy = str(entry_intent.get("strategy") or "")
    user_confirmed = bool((steering or {}).get("user_confirmed"))
    if entry_strategy == "clarify_target" or (
        entry_strategy in ("confirm_high_risk", "confirm_constraint_conflict") and not user_confirmed
    ):
        raise ValueError(str(entry_intent.get("spokenPlan") or "意图校验未通过，请先确认或明确目标后再执行。"))
    rules = {
        "workbench": '每步格式 {"edits":[{"index":0,"name":"原部件名","size":[1,2,1]}]}。索引从0开始，必须和原名匹配，每步每个部件至多一次。支持 size/pos/rot 三维数组（旋转用弧度）、color (#RRGGBB)、transparency (0-1)、shape (block/ball/cylinder/cone/wedge)。删除用 remove:true。新增用 index:"new" 并给出唯一 name、shape、pos、size、color。',
        "vfx": '每步格式 {"patch":{"core.color":"#55aaff"}}。颜色为 #RRGGBB，enabled 为布尔值。数值范围：' + str(VFX_LIMITS),
        "entity": '每步格式 {"patch":{"WalkSpeed":24}}。只修改 fields 中现有属性并遵守其范围；不得将试测体当成指定实机角色。',
        "map": '每步格式 {"patch":{"assetIds":["camp_pine_tree"],"maxItems":30,"minSpacing":6,"seed":42}}。只用 assets 中素材，在80×80区域布局，不支持地形雕刻/水体/多区域精确分块；超出能力请返回 {"error":"说明原因"}。数量与种子为整数。范围：' + str(MAP_LIMITS),
    }
    while True:
        if steering.get("cancelled"):
            raise asyncio.CancelledError("stage_edit_cancelled")
        turn = len(steering["notes"])
        await progress({"type": "stage", "text": f"后台 Agent 正在{'调整' if turn else '设计'}{label}预览"})
        model = {key: value for key, value in snapshot.items() if key not in ("placements", "project", "session", "revision")}
        prompt = (f"修改当前{label}预览，只输出 JSON。简单任务直接返回一步；多项修改按制作顺序返回 "
                  '{"steps":[第一步,第二步]}，最多6步，逐步基于上一步结果，只列变化。追加要求优先，不重复已完成的修改。'
                  + rules[editor] + ' 无法表达则返回 {"error":"原因"}。\n'
                  + json.dumps({"instruction": instruction, "adjustments": steering["notes"], "model": model},
                               ensure_ascii=False, allow_nan=False))
        if steering.get("cancelled"):
            raise asyncio.CancelledError("stage_edit_cancelled")
        if len(steering["notes"]) != turn:
            continue
        steering["planning"] = asyncio.create_task(orchestrator.plan_editor_task(snapshot["session"], prompt))
        try:
            response = await steering["planning"]
        except asyncio.CancelledError:
            if steering.get("cancelled") or asyncio.current_task().cancelling() or len(steering["notes"]) == turn:
                raise
            continue
        finally:
            steering.pop("planning", None)
        if steering.get("cancelled"):
            raise asyncio.CancelledError("stage_edit_cancelled")
        if len(steering["notes"]) != turn:
            continue
        plan = _response(response, editor=editor)
        steps = plan.get("steps", [plan])
        if not isinstance(steps, list) or not 1 <= len(steps) <= 6 or not all(isinstance(step, dict) for step in steps):
            raise ValueError("预览步骤无效。")
        combined_text = "；".join([str(instruction or ""), *[str(n) for n in (steering.get("notes") or [])]])
        active_constraints = extract_constraints(combined_text)
        compiled = []
        state = snapshot
        for step in steps:
            update = _compile(editor, state, step, map_editor)
            if editor == "workbench" and active_constraints and "parts" in update:
                violation = _validate_workbench_constraints_before_apply(
                    state.get("parts") or [],
                    update.get("parts") or [],
                    active_constraints,
                )
                if violation:
                    raise ValueError(violation)
            elif editor in ("vfx", "entity", "map") and active_constraints and "values" in update:
                violation = _validate_values_constraints_before_apply(
                    editor,
                    state.get("values") or {},
                    update.get("values") or {},
                    active_constraints,
                )
                if violation:
                    raise ValueError(violation)
            compiled.append(update)
            state = {**state, **update}
        if active_constraints:
            if editor == "workbench":
                final_violation = _validate_workbench_constraints_before_apply(
                    snapshot.get("parts") or [],
                    state.get("parts") or [],
                    active_constraints,
                )
            elif editor in ("vfx", "entity", "map"):
                final_violation = _validate_values_constraints_before_apply(
                    editor,
                    snapshot.get("values") or {},
                    state.get("values") or {},
                    active_constraints,
                )
            else:
                final_violation = None
            if final_violation:
                raise ValueError(final_violation)
        for number, update in enumerate(compiled, 1):
            if steering.get("cancelled"):
                raise asyncio.CancelledError("stage_edit_cancelled")
            await progress({"type": "stage", "text": f"{label} · 正在渲染并核对 {number}/{len(steps)}"})
            if steering.get("cancelled"):
                raise asyncio.CancelledError("stage_edit_cancelled")
            if len(steering["notes"]) != turn:
                break
            if current_context() != [snapshot["project"], snapshot["session"]]:
                raise ValueError("工程或会话已切换，已丢弃旧方案。")
            apply_payload = {"revision": snapshot["revision"], "editor": editor, **update}
            if locked_target_oid:
                apply_payload["targetObjectId"] = locked_target_oid
            if locked_target_path:
                apply_payload["targetPath"] = locked_target_path
            if job_id:
                apply_payload["jobId"] = job_id
            result = await stage_command(control, "agent.stage_apply", apply_payload)
            if steering.get("cancelled"):
                raise asyncio.CancelledError("stage_edit_cancelled")
            res_oid = str(result.get("targetObjectId") or result.get("objectId") or "").strip()
            res_path = str(result.get("targetPath") or result.get("path") or "").strip()
            if (not result.get("revision") or result["revision"] == snapshot["revision"]
                    or result.get("editor", "workbench") != editor
                    or [result.get("project"), result.get("session")] != current_context()
                    or (locked_target_oid and res_oid != locked_target_oid)
                    or (locked_target_path and res_path != locked_target_path)
                    or any(result.get(key) != value for key, value in update.items())):
                raise ValueError("预览回读与方案不符或目标已切换，已停止后续步骤，请检查画面。")
            snapshot = result
            steering["revision"] = snapshot["revision"]
            if number < len(steps):
                await asyncio.sleep(0.35)
        if steering.get("cancelled"):
            raise asyncio.CancelledError("stage_edit_cancelled")
        if len(steering["notes"]) == turn:
            break
    return {"reply": f"后台 Agent 已更新「{snapshot['title']}」预览，未写入实机。"}
