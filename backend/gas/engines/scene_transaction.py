"""Engine-agnostic Scene Transaction Protocol (Batch 1 · M2 Reliability Closure)."""
from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from .live_tuning import (
    _hex_to_rgb,
    build_apply_studio_object_luau,
    build_list_studio_objects_luau,
)

_ORDINAL_MAP: dict[str, int] = {
    "第一": 1, "第1": 1, "1号": 1, "一号": 1, "最左": 1, "左一": 1, "first": 1,
    "第二": 2, "第2": 2, "2号": 2, "二号": 2, "左二": 2, "second": 2,
    "第三": 3, "第3": 3, "3号": 3, "三号": 3, "左三": 3, "third": 3,
    "第四": 4, "第4": 4, "4号": 4, "四号": 4, "fourth": 4,
    "第五": 5, "第5": 5, "5号": 5, "五号": 5, "fifth": 5,
    "最右": -1, "右一": -1, "最后一": -1, "last": -1,
    "右数第二": -2, "倒数第二": -2, "右二": -2,
}
_MIDDLE_TOKENS = ("中间", "正中", "居中", "middle", "center")
_LAMP_KW = ("灯", "lamp", "light", "吊灯", "台灯", "路灯", "壁灯", "射灯")
_BAR_KW = ("吧台", "bar", "酒台", "柜台")


def parse_ordinal_index(text: str) -> int | None:
    low = (text or "").strip().lower()
    if not low:
        return None
    for token, idx in sorted(_ORDINAL_MAP.items(), key=lambda pair: -len(pair[0])):
        if token in low:
            return idx
    m = re.search(r"(?:lamp|light|obj|item|灯)[_\-\s#]*(\d+)", low)
    if m:
        return int(m.group(1))
    m2 = re.search(r"第\s*(\d+)\s*[盏个座把台块棵张]", low)
    return int(m2.group(1)) if m2 else None


def is_middle_selector(text: str) -> bool:
    low = (text or "").strip().lower()
    return bool(low) and any(tok in low for tok in _MIDDLE_TOKENS)


def _natural_sort_key(obj: dict[str, Any]) -> tuple[Any, ...]:
    vp = obj.get("viewport")
    if isinstance(vp, list) and len(vp) >= 3 and vp[2] is True:
        return (0, round(float(vp[0]), 4), round(float(vp[1]), 4), str(obj.get("name") or ""))
    pos = obj.get("pos")
    if isinstance(pos, list) and len(pos) >= 3:
        return (1, round(float(pos[0]), 3), round(float(pos[2]), 3), str(obj.get("name") or ""))
    name = str(obj.get("name") or "")
    return (2, 0.0, 0.0, [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)])


def resolve_scene_target(
    objects: list[dict[str, Any]],
    query: str = "",
    *,
    target_object_id: str = "",
    target_path: str = "",
) -> dict[str, Any]:
    oid = (target_object_id or "").strip()
    if oid:
        m = [o for o in objects if str(o.get("objectId") or "").strip() == oid]
        if len(m) == 1:
            return {"ok": True, "target": m[0], "matchedBy": "objectId"}
        return {"ok": False, "ambiguous": False, "error": f"ObjectId not found: {oid}", "candidates": [o.get("path") for o in objects[:8]]}

    tpath = (target_path or "").strip()
    if tpath:
        m = [o for o in objects if str(o.get("path") or "") == tpath]
        if len(m) == 1:
            return {"ok": True, "target": m[0], "matchedBy": "path"}
        return {"ok": False, "ambiguous": False, "error": f"Path not found: {tpath}", "candidates": [o.get("path") for o in objects[:8]]}

    q = (query or "").strip()
    if not q:
        return {"ok": False, "ambiguous": True, "error": "Empty target query", "candidates": []}

    low = q.lower()
    pool = list(objects)
    exact = [o for o in pool if str(o.get("name") or "").lower() == low or str(o.get("path") or "").lower() == low]
    if len(exact) == 1:
        return {"ok": True, "target": exact[0], "matchedBy": "exactName"}

    if any(k in low for k in _BAR_KW):
        hits = [o for o in pool if any(k in str(o.get("path") or "").lower() or k in str(o.get("name") or "").lower() for k in _BAR_KW)]
        pool = hits
    if any(k in low for k in _LAMP_KW):
        # A Studio scan reports the same Light on its emitting part, the
        # enclosing fixture and ancestor models. Count each emitter once.
        lights = {}
        for obj in pool:
            light = obj.get("light")
            named = any(k in str(obj.get("name") or "").lower() for k in _LAMP_KW)
            if not isinstance(light, dict):
                continue
            emitter = light.get("path") or obj.get("objectId") or obj.get("path")
            rank = (named, obj.get("className") == "Model", len(str(obj.get("path", ""))))
            if emitter not in lights or lights[emitter][0] < rank:
                lights[emitter] = (rank, obj)
        pool = [obj for _, obj in lights.values()] or [
            obj for obj in pool if any(k in str(obj.get("name") or "").lower() for k in _LAMP_KW)
        ]
    if len(pool) == len(objects) and not any(k in low for k in (*_LAMP_KW, *_BAR_KW)):
        sub = [o for o in pool if low in str(o.get("name") or "").lower() or low in str(o.get("path") or "").lower()]
        pool = sub

    if not pool:
        return {"ok": False, "ambiguous": False, "error": f"No objects matched '{q}'", "candidates": []}
    ordinal = parse_ordinal_index(q)
    wants_middle = is_middle_selector(q)
    if len(pool) == 1 and ordinal is None and not wants_middle:
        return {"ok": True, "target": pool[0], "matchedBy": "semanticUnique"}

    ordered = sorted(pool, key=_natural_sort_key)
    if ordinal is not None or wants_middle:
        if any(isinstance(o.get("viewport"), list) and len(o["viewport"]) >= 3 and not o["viewport"][2] for o in ordered):
            return {"ok": False, "ambiguous": True, "error": "部分候选不在画面内，请先点选目标。"}
        if not all(isinstance(o.get("viewport"), list) or isinstance(o.get("pos"), list) for o in ordered):
            return {"ok": False, "ambiguous": True, "error": f"Spatial coordinates missing for ordinal '{q}'", "candidates": [o.get("path") for o in ordered]}
        if ordinal is not None:
            if 1 <= ordinal <= len(ordered):
                return {"ok": True, "target": ordered[ordinal - 1], "matchedBy": "spatialOrdinal", "orderedPaths": [o.get("path") for o in ordered]}
            if ordinal < 0 and abs(ordinal) <= len(ordered):
                return {"ok": True, "target": ordered[ordinal], "matchedBy": "spatialOrdinal", "orderedPaths": [o.get("path") for o in ordered]}
            return {"ok": False, "ambiguous": False, "error": f"Ordinal {ordinal} out of range ({len(ordered)})", "candidates": [o.get("path") for o in ordered]}
        if len(ordered) >= 3 and len(ordered) % 2 == 1:
            return {"ok": True, "target": ordered[len(ordered) // 2], "matchedBy": "spatialMiddle", "orderedPaths": [o.get("path") for o in ordered]}
        return {"ok": False, "ambiguous": True, "error": f"候选数量为 {len(ordered)}，没有唯一正中目标，请先点选或说明第几个。", "candidates": [o.get("path") for o in ordered]}
    return {"ok": False, "ambiguous": True, "error": f"Ambiguous target '{q}' ({len(ordered)})", "candidates": [o.get("path") for o in ordered]}


def parse_spoken_object_light_tweaks(tweaks: str, base_light: dict[str, Any] | None = None) -> dict[str, Any]:
    text = (tweaks or "").strip().lower()
    if not text:
        return {}
    base = base_light or {}
    cur_br = float(base.get("brightness") if base.get("brightness") is not None else 2.0)
    cur_rng = float(base.get("range") if base.get("range") is not None else 18.0)
    patch: dict[str, Any] = {}

    if any(k in text for k in ("关灯", "熄灭", "turn off", "disable")):
        patch["lightEnabled"] = False
    elif any(k in text for k in ("开灯", "点亮", "turn on", "enable")):
        patch["lightEnabled"] = True

    if any(k in text for k in ("烛光", "暖橘", "橘黄", "很暖", "更暖", "warmer", "candle")):
        patch["lightColor"] = "#ff9e4a"
        patch["lightBrightness"] = round(max(0.4, min(12.0, cur_br * 1.05)), 2)
    elif any(k in text for k in ("琥珀", "微醺", "amber")):
        patch["lightColor"] = "#ffb86c"
        patch["lightBrightness"] = round(max(0.4, min(12.0, cur_br * 1.1)), 2)
    elif any(k in text for k in ("暖一点", "偏暖", "暖光", "暖色", "暖白", "warm")):
        patch["lightColor"] = "#ffd29d"
        patch["lightBrightness"] = round(max(0.4, min(12.0, cur_br * 1.05)), 2)
    elif any(k in text for k in ("冷一点", "偏冷", "冷白", "蓝白", "cool", "cold")):
        patch["lightColor"] = "#cfe6ff"
    elif any(k in text for k in ("纯白", "白光", "日光", "white", "neutral")):
        patch["lightColor"] = "#ffffff"

    if any(k in text for k in ("亮一点", "更亮", "提亮", "brighter")):
        patch["lightBrightness"] = round(max(0.2, min(20.0, cur_br * 1.25)), 2)
    elif any(k in text for k in ("暗一点", "柔和", "低调", "dimmer", "softer")):
        patch["lightBrightness"] = round(max(0.1, min(20.0, cur_br * 0.75)), 2)

    if any(k in text for k in ("范围大", "照远", "wider", "bigger range")):
        patch["lightRange"] = round(max(4.0, min(80.0, cur_rng * 1.25)), 1)
    elif any(k in text for k in ("范围小", "聚光", "聚焦", "tighter")):
        patch["lightRange"] = round(max(4.0, min(80.0, cur_rng * 0.78)), 1)
    return patch


def build_object_warm_lamp_options(target_snapshot: dict[str, Any], utterance: str = "") -> list[dict[str, Any]]:
    light = target_snapshot.get("light") if isinstance(target_snapshot.get("light"), dict) else {}
    base_br = float(light.get("brightness") if light.get("brightness") is not None else 2.0)
    base_rng = float(light.get("range") if light.get("range") is not None else 18.0)
    name = str(target_snapshot.get("name") or "目标灯具")
    return [
        {"key": "A", "title": "暖白柔光", "tagline": f"给「{name}」换成柔和暖白（3200K），自然提暖", "canLivePreview": True,
         "objectPatch": {"lightColor": "#ffe2bd", "lightBrightness": round(max(0.4, min(15.0, base_br * 1.05)), 2), "lightRange": round(max(6.0, min(60.0, base_rng)), 1), "lightEnabled": True}},
        {"key": "B", "title": "琥珀微醺", "tagline": f"给「{name}」调成吧台琥珀暖金（2700K），氛围更聚焦", "canLivePreview": True,
         "objectPatch": {"lightColor": "#ffb86c", "lightBrightness": round(max(0.4, min(15.0, base_br * 1.15)), 2), "lightRange": round(max(6.0, min(60.0, base_rng * 1.08)), 1), "lightEnabled": True}},
        {"key": "C", "title": "烛光暖橘", "tagline": f"给「{name}」调成浓郁烛光暖橘（2200K），明暗反差更强", "canLivePreview": True,
         "objectPatch": {"lightColor": "#ff9248", "lightBrightness": round(max(0.4, min(15.0, base_br * 1.25)), 2), "lightRange": round(max(6.0, min(60.0, base_rng * 0.92)), 1), "lightEnabled": True}},
    ]


def extract_verifiable_props(snapshot: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not isinstance(snapshot, dict):
        return out
    for k in ("color", "transparency", "scale", "pos"):
        if snapshot.get(k) is not None:
            out[k] = snapshot[k]
    if isinstance(snapshot.get("rotDeg"), list) and len(snapshot["rotDeg"]) == 3:
        out["yawDeg"] = snapshot["rotDeg"][1]
    light = snapshot.get("light")
    if isinstance(light, dict):
        if light.get("color") is not None:
            out["lightColor"] = str(light["color"]).lower()
        if light.get("brightness") is not None:
            out["lightBrightness"] = round(float(light["brightness"]), 3)
        if light.get("range") is not None:
            out["lightRange"] = round(float(light["range"]), 2)
        if light.get("enabled") is not None:
            out["lightEnabled"] = bool(light["enabled"])
        if light.get("shadows") is not None:
            out["lightShadows"] = bool(light["shadows"])
    return out


def _color_close(a: Any, b: Any, tol: int = 3) -> bool:
    try:
        ra, ga, ba = _hex_to_rgb(str(a))
        rb, gb, bb = _hex_to_rgb(str(b))
        return abs(ra - rb) <= tol and abs(ga - gb) <= tol and abs(ba - bb) <= tol
    except Exception:
        return str(a).strip().lower() == str(b).strip().lower()


def _prop_matches(key: str, expected: Any, actual: Any) -> bool:
    if expected is None or actual is None:
        return expected == actual
    if key in ("color", "lightColor"):
        return _color_close(expected, actual, tol=3)
    if key in ("lightEnabled", "lightShadows"):
        return bool(expected) == bool(actual)
    if key == "yawDeg":
        return abs((float(actual) - float(expected) + 180) % 360 - 180) <= 0.11
    if key == "pos":
        if not (isinstance(expected, list) and isinstance(actual, list) and len(expected) == 3 and len(actual) == 3):
            return False
        return all(abs(float(expected[i]) - float(actual[i])) <= 0.12 for i in range(3))
    if key in ("lightBrightness", "lightRange", "transparency", "scale"):
        try:
            return abs(float(expected) - float(actual)) <= (0.08 if key == "lightRange" else 0.05)
        except Exception:
            return False
    return expected == actual


def verify_object_readback(patch: dict[str, Any], before_snapshot: dict[str, Any], after_snapshot: dict[str, Any] | None) -> tuple[bool, list[dict[str, Any]]]:
    if not isinstance(after_snapshot, dict):
        return False, [{"field": "*", "expected": patch, "actual": None, "reason": "empty_readback"}]
    if before_snapshot.get("objectId") and before_snapshot["objectId"] != after_snapshot.get("objectId"):
        return False, [{"field": "objectId", "reason": "object_id_mismatch"}]
    after_props = extract_verifiable_props(after_snapshot)
    before_props = extract_verifiable_props(before_snapshot)
    mismatches: list[dict[str, Any]] = []
    for key, expected in (patch or {}).items():
        if key in ("focusCamera", "snapToGround"):
            continue
        if key == "deltaPos":
            bpos, apos = before_props.get("pos"), after_props.get("pos")
            if isinstance(bpos, list) and isinstance(apos, list) and isinstance(expected, list) and len(expected) == 3:
                exp_pos = [float(bpos[i]) + float(expected[i]) for i in range(3)]
                if not _prop_matches("pos", exp_pos, apos):
                    mismatches.append({"field": "pos", "expected": exp_pos, "actual": apos})
            continue
        actual = after_props.get(key)
        if not _prop_matches(key, expected, actual):
            mismatches.append({"field": key, "expected": expected, "actual": actual})
    return (len(mismatches) == 0), mismatches


def detect_manual_edit_conflicts(committed_props: dict[str, Any], current_props: dict[str, Any], baseline_props: dict[str, Any], touched_fields: list[str] | None = None) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    for field in (touched_fields or list(committed_props.keys())):
        if field not in committed_props:
            continue
        if committed_props.get(field) != current_props.get(field):
            conflicts.append({"field": field, "committed": committed_props.get(field), "current": current_props.get(field), "baseline": baseline_props.get(field)})
    return conflicts


class SceneTransactionManager:
    """Manages verifiable, persistent, conflict-aware 3D scene transactions."""

    def __init__(self, data_dir: Path, max_history: int = 40) -> None:
        self.data_dir = Path(data_dir)
        self.store_path = self.data_dir / "scene_transactions.json"
        self.max_history = max_history
        self._lock = asyncio.Lock()
        self.context = None
        self._state: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            if self.store_path.is_file():
                raw = json.loads(self.store_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("transactions"), list):
                    return raw
        except Exception:
            pass
        return {"transactions": []}

    def _save(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        txs = self._state.get("transactions") or []
        if len(txs) > self.max_history:
            self._state["transactions"] = txs[-self.max_history:]
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.store_path)

    def list_transactions(self, limit: int = 20) -> list[dict[str, Any]]:
        return list((self._state.get("transactions") or [])[-limit:])

    def get_transaction(self, tx_id: str) -> dict[str, Any] | None:
        for tx in reversed(self._state.get("transactions") or []):
            if tx.get("txId") == tx_id:
                return tx
        return None

    def latest_undoable(self) -> dict[str, Any] | None:
        for tx in reversed(self._state.get("transactions") or []):
            if tx.get("status") in ("committed", "previewing"):
                return tx
        return None

    async def _require_studio(self, bridge: Any, expected_studio_id: str = "") -> tuple[str | None, str]:
        studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.05)
        if not isinstance(studios, list) or len(studios) != 1:
            return None, "请先确认唯一连接的 Studio 场景。"
        sid = str(studios[0].get("id") or "")
        if expected_studio_id and sid != expected_studio_id:
            return None, f"当前 Studio 场景（{sid}）与原事务场景（{expected_studio_id}）不一致，已拒绝跨场景操作。"
        return sid, ""

    async def _read_object(self, bridge: Any, studio_id: str, object_id: str, path: str = "") -> dict[str, Any] | None:
        luau = build_list_studio_objects_luau(target_path="" if object_id else path, target_object_id=object_id, limit=1, assign_ids=False)
        res = await bridge.execute_luau(luau, studio_id=studio_id, timeout=8.0)
        if not isinstance(res, dict) or res.get("ok") is not True:
            return None
        focused = res.get("focused")
        if not isinstance(focused, dict):
            return None
        if object_id and str(focused.get("objectId") or "") != object_id:
            return None
        return focused

    def begin_proposal(self, *, studio_id: str, target_snapshot: dict[str, Any], options: list[dict[str, Any]], label: str = "") -> dict[str, Any]:
        now = int(time.time())
        tx = {
            "txId": f"tx_{uuid.uuid4().hex[:10]}",
            "label": label or str(target_snapshot.get("name") or "场景修改"),
            "studioId": str(studio_id),
            "objectId": str(target_snapshot.get("objectId") or ""),
            "path": str(target_snapshot.get("path") or ""),
            "name": str(target_snapshot.get("name") or ""),
            "context": self.context() if self.context else None,
            "baselineSnapshot": copy.deepcopy(target_snapshot),
            "baselineProps": extract_verifiable_props(target_snapshot),
            "options": list(options),
            "status": "proposed",
            "activePreviewKey": None,
            "activePatch": None,
            "committedKey": None,
            "committedProps": None,
            "touchedFields": [],
            "createdAt": now,
            "updatedAt": now,
            "evidence": [],
        }
        tx = copy.deepcopy(tx)
        self._state["transactions"].append(tx)
        self._save()
        return tx

    async def _apply_and_verify(self, bridge: Any, *, studio_id: str, object_id: str, path: str, patch: dict[str, Any], before_snapshot: dict[str, Any]) -> dict[str, Any]:
        before = extract_verifiable_props(before_snapshot)
        expected = {k: before[k] for k in patch if k.startswith("light") and k in before}
        luau = build_apply_studio_object_luau(path, patch, target_object_id=object_id, expected=expected)
        apply_res = await bridge.execute_luau(luau, studio_id=studio_id, timeout=12.0)
        if not isinstance(apply_res, dict) or apply_res.get("ok") is not True:
            err = apply_res.get("error") if isinstance(apply_res, dict) else str(apply_res)
            return {"ok": False, "stage": "apply", "error": err or "apply_failed", "raw": apply_res}
        if object_id and str(apply_res.get("objectId") or "") not in ("", object_id):
            return {"ok": False, "stage": "apply", "error": "object_id_mismatch", "raw": apply_res}
        after = await self._read_object(bridge, studio_id, object_id, path=str(apply_res.get("path") or path))
        verified, mismatches = verify_object_readback(patch, before_snapshot, after)
        return {"ok": verified, "stage": "verified" if verified else "readback_mismatch", "mismatches": mismatches, "after": after, "afterProps": extract_verifiable_props(after) if after else {}, "applyResult": apply_res}

    def _wrong_context(self, tx):
        return bool(self.context and tx.get("context") != self.context())

    async def preview(self, bridge: Any, tx_id: str, option_key: str, extra_tweaks: str = "") -> dict[str, Any]:
        async with self._lock:
            return await self._select(bridge, tx_id, option_key, extra_tweaks, commit=False)

    async def commit(self, bridge: Any, tx_id: str, option_key: str | None = None) -> dict[str, Any]:
        async with self._lock:
            return await self._select(bridge, tx_id, option_key, "", commit=True)

    async def _select(self, bridge, tx_id, option_key, tweaks, *, commit):
        tx = self.get_transaction(tx_id)
        if not tx or self._wrong_context(tx):
            return {"ok": False, "error": "事务不存在或项目、会话已切换。"}
        key = str(option_key or tx.get("activePreviewKey") or tx.get("committedKey") or "A").strip().upper()
        if tx["status"] == "committed" and commit and key == tx["committedKey"]:
            return {"ok": True, "txId": tx_id, "alreadyCommitted": True, "committedKey": key, "committedProps": tx["committedProps"]}
        if tx["status"] not in ("proposed", "previewing"):
            return {"ok": False, "status": tx["status"], "error": "事务已结束或有待核实的写入，不能重复执行。"}
        opt = next((o for o in tx["options"] if o["key"].upper() == key), None)
        if not opt or not opt.get("objectPatch") or not tx["objectId"]:
            return {"ok": False, "error": "缺少有效方案或目标标识。"}
        same = key == tx.get("activePreviewKey")
        patch = dict(tx["activePatch"] if same and (commit or tweaks) else opt["objectPatch"])
        if tweaks:
            patch.update(parse_spoken_object_light_tweaks(tweaks, base_light={
                "brightness": patch.get("lightBrightness"), "range": patch.get("lightRange")}))
        base = tx["baselineProps"]
        if "deltaPos" in patch and "pos" in base:
            delta = patch.pop("deltaPos")
            patch["pos"] = [a + b for a, b in zip(base["pos"], delta)]
        fields = sorted(set(tx["touchedFields"]) | set(patch))
        if any(f not in base for f in fields):
            return {"ok": False, "error": "属性缺少可回读、可撤销的原值，未执行。"}
        sid, err = await self._require_studio(bridge, tx["studioId"])
        if not sid:
            return {"ok": False, "error": err}
        current = await self._read_object(bridge, sid, tx["objectId"], tx["path"])
        if not current or self._wrong_context(tx):
            return {"ok": False, "error": "无法确认当前项目和目标，未修改。"}
        actual = extract_verifiable_props(current)
        expected = {f: (tx["committedProps"][f] if f in tx["touchedFields"] else base[f]) for f in fields}
        conflicts = detect_manual_edit_conflicts(expected, actual, base, fields)
        if conflicts:
            tx["evidence"].append({"action": "conflict", "conflicts": conflicts, "at": int(time.time())})
            self._save()
            return {"ok": False, "status": "conflict", "conflicts": conflicts, "error": "检测到手动修改，已保留新值。请重新选择或预览。"}
        # A confirmed preview is already visible. Do not write it a second time.
        if commit and same:
            res = {"ok": True, "after": current, "afterProps": actual}
        else:
            patch = {**{f: base[f] for f in fields}, **patch}
            tx.update(status="unverified", pendingPatch=patch, touchedFields=fields)
            self._save()
            res = await self._apply_and_verify(bridge, studio_id=sid, object_id=tx["objectId"],
                                                path=tx["path"], patch=patch, before_snapshot=current)
        tx["updatedAt"] = int(time.time())
        tx["evidence"].append({"action": "commit" if commit else "preview", "option": key,
                               "ok": res["ok"], "at": tx["updatedAt"], "mismatches": res.get("mismatches")})
        if not res["ok"]:
            self._save()
            return {"ok": False, "status": "unverified", "txId": tx_id,
                    "error": res.get("error") or "readback_mismatch", "mismatches": res.get("mismatches")}
        tx.pop("pendingPatch", None)
        tx.update(status="committed" if commit else "previewing", activePreviewKey=key, activePatch=patch,
                  committedProps=res["afterProps"], touchedFields=fields, path=res["after"].get("path") or tx["path"])
        if commit:
            tx["committedKey"] = key
        self._save()
        return {"ok": True, "txId": tx_id, "optionKey": key, "patch": patch, "readback": res["after"],
                "afterProps": res["afterProps"], "committedProps": res["afterProps"],
                "committedKey": tx["committedKey"], "alreadyCommitted": False}

    async def apply_direct(self, bridge: Any, *, studio_id: str, target_snapshot: dict[str, Any], patch: dict[str, Any], label: str = "") -> dict[str, Any]:
        tx = self.begin_proposal(studio_id=studio_id, target_snapshot=target_snapshot, options=[{"key": "DIRECT", "title": label or "直接调整", "objectPatch": dict(patch)}], label=label)
        return await self.commit(bridge, tx["txId"], option_key="DIRECT")

    async def undo(self, bridge: Any, tx_id: str | None = None, *, force: bool = False) -> dict[str, Any]:
        async with self._lock:
            return await self._undo(bridge, tx_id, force)

    async def _undo(self, bridge, tx_id, force=False):
        tx = self.get_transaction(tx_id) if tx_id else self.latest_undoable()
        if not tx:
            return {"ok": False, "status": "none", "error": "没有可撤销的场景修改记录。"}
        if self._wrong_context(tx) or tx["status"] in ("cancelled", "proposed"):
            return {"ok": False, "error": "当前事务不可撤销。"}
        if tx.get("status") == "undone":
            return {"ok": True, "status": "already_undone", "txId": tx["txId"]}
        sid, err = await self._require_studio(bridge, tx["studioId"])
        if not sid:
            return {"ok": False, "status": "wrong_studio", "txId": tx["txId"], "error": err}
        current_snap = await self._read_object(bridge, sid, tx["objectId"], path=tx["path"])
        if not current_snap:
            return {"ok": False, "status": "missing_target", "txId": tx["txId"], "error": "未能从实机读取目标对象，已取消撤销。"}
        current_props = extract_verifiable_props(current_snap)
        baseline_props = tx.get("baselineProps") or {}
        committed_props = tx.get("committedProps") or {}
        touched = list(tx.get("touchedFields") or [])
        if self._wrong_context(tx):
            return {"ok": False, "error": "项目已切换。"}
        if tx["status"] == "unverified":
            if all(current_props.get(f) == baseline_props.get(f) for f in touched):
                tx["status"] = "undone"
                self._save()
                return {"ok": True, "status": "undone", "txId": tx["txId"]}
            return {"ok": False, "status": "unverified", "error": "上次写入结果未确认，已保留现场，请核对后重新选择。"}
        if not force and committed_props:
            conflicts = detect_manual_edit_conflicts(committed_props, current_props, baseline_props, touched)
            if conflicts:
                tx["evidence"].append({"action": "undo_conflict", "conflicts": conflicts, "at": int(time.time())})
                tx["updatedAt"] = int(time.time())
                self._save()
                return {"ok": False, "status": "conflict", "txId": tx["txId"], "conflicts": conflicts, "error": "检测到你后来手动修改了该对象的同一属性，已保留你的新值并停止自动覆盖。"}
        restore_patch = {k: baseline_props[k] for k in touched if k in baseline_props}
        if not restore_patch:
            return {"ok": False, "status": "empty_baseline", "txId": tx["txId"], "error": "缺少可恢复的基线属性。"}
        res = await self._apply_and_verify(bridge, studio_id=sid, object_id=tx["objectId"], path=str(current_snap.get("path") or tx["path"]), patch=restore_patch, before_snapshot=current_snap)
        tx["evidence"].append({"action": "undo", "ok": res["ok"], "at": int(time.time()), "mismatches": res.get("mismatches")})
        if not res["ok"]:
            tx["updatedAt"] = int(time.time())
            self._save()
            return {"ok": False, "status": "verify_failed", "txId": tx["txId"], "error": res.get("error") or "undo_readback_mismatch", "mismatches": res.get("mismatches")}
        tx["status"] = "undone"
        tx["updatedAt"] = int(time.time())
        self._save()
        return {"ok": True, "status": "undone", "txId": tx["txId"], "restoredPatch": restore_patch, "readback": res["after"]}

    async def cancel(self, bridge: Any, tx_id: str) -> dict[str, Any]:
        async with self._lock:
            return await self._cancel(bridge, tx_id)

    async def _cancel(self, bridge, tx_id):
        tx = self.get_transaction(tx_id)
        if not tx or self._wrong_context(tx) or tx["status"] not in ("proposed", "previewing", "unverified"):
            return {"ok": False, "error": "无法取消已结束或其他项目的事务。"}
        if tx.get("status") == "proposed":
            tx["status"] = "cancelled"
            tx["updatedAt"] = int(time.time())
            self._save()
            return {"ok": True, "status": "cancelled", "txId": tx_id}
        res = await self._undo(bridge, tx_id)
        if res.get("ok"):
            tx["status"] = "cancelled"
            tx["updatedAt"] = int(time.time())
            self._save()
            res["status"] = "cancelled"
        return res


def build_three_lamps_fixture_luau() -> str:
    """Build only when absent. Fixture Workspace.__GAS_THREE_LAMPS_TEST__ for M2 10-round live acceptance."""
    return r"""
local HttpService = game:GetService("HttpService")
local ws = workspace
local rootName = "__GAS_THREE_LAMPS_TEST__"
local old = ws:FindFirstChild(rootName)
if old then return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "fixture_exists"}) .. "@@END_GAS_JSON@@" end

local root = Instance.new("Folder")
root.Name = rootName
root.Parent = ws

local bar = Instance.new("Model")
bar.Name = "Bar"
bar.Parent = root

local counter = Instance.new("Part")
counter.Name = "BarCounter"
counter.Anchored = true
counter.Size = Vector3.new(18, 3.6, 3.2)
counter.Position = Vector3.new(0, 1.8, 0)
counter.Color = Color3.fromRGB(92, 62, 42)
counter.Material = Enum.Material.WoodPlanks
counter:SetAttribute("GameCraftObjectId", "gc_test_bar_counter")
counter.Parent = bar

local lamps = {}
for i, x in ipairs({-5, 0, 5}) do
    local lamp = Instance.new("Model")
    lamp.Name = "Lamp" .. tostring(i)
    lamp:SetAttribute("GameCraftObjectId", "gc_test_bar_lamp_" .. tostring(i))
    lamp.Parent = bar

    local shade = Instance.new("Part")
    shade.Name = "Shade"
    shade.Anchored = true
    shade.Shape = Enum.PartType.Cylinder
    shade.Size = Vector3.new(1.2, 1.6, 1.6)
    shade.CFrame = CFrame.new(x, 8.5, 0) * CFrame.Angles(0, 0, math.rad(90))
    shade.Color = Color3.fromRGB(235, 235, 240)
    shade.Material = Enum.Material.SmoothPlastic
    shade.Parent = lamp

    local pl = Instance.new("PointLight")
    pl.Name = "LampLight"
    pl.Color = Color3.fromRGB(220, 230, 255)
    pl.Brightness = 2.0
    pl.Range = 18
    pl.Enabled = true
    pl.Shadows = true
    pl.Parent = shade
    lamp.PrimaryPart = shade
    table.insert(lamps, {name = lamp.Name, path = lamp:GetFullName(), objectId = lamp:GetAttribute("GameCraftObjectId"), pos = {x, 8.5, 0}})
end

local sideTable = Instance.new("Part")
sideTable.Name = "SideTable"
sideTable.Anchored = true
sideTable.Size = Vector3.new(4, 2.6, 4)
sideTable.Position = Vector3.new(12, 1.3, 4)
sideTable.Color = Color3.fromRGB(140, 120, 100)
sideTable.Material = Enum.Material.Wood
sideTable:SetAttribute("GameCraftObjectId", "gc_test_side_table")
sideTable.Parent = root

local cam = ws.CurrentCamera
if cam then
    cam.CameraType = Enum.CameraType.Scriptable
    cam.CFrame = CFrame.lookAt(Vector3.new(0, 7.5, 16), Vector3.new(0, 6.2, 0))
    task.wait(0.05)
    cam.CameraType = Enum.CameraType.Custom
end

return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, fixtureRoot = root:GetFullName(), lamps = lamps, sideTableId = "gc_test_side_table"}) .. "@@END_GAS_JSON@@"
"""
