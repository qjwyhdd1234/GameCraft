"""Flexible Non-Linear Creation Flow Engine (全场景非强制线性创作流).

Connects all 5 entry points into a single bidirectional lossless state graph:
  1. concept_first         - 效果图先行（可选）
  2. direct_3d_map         - 免示意图直出 3D 地图场景
  3. standalone_prop_asset - 单件部件 / 道具 / 植被独立切入
  4. standalone_character  - 角色 / 装备 / 怪物独立切入
  5. local_refinement      - 已有地图局部改造与反向精修

All entry points share one Asset Library + Recipe/Seed ledger + Bidirectional Link Graph
(conceptUrls <-> draftIds <-> assetIds <-> mapObjectIds <-> vfxIds).
"""
from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


CREATION_ENTRY_MODES: Dict[str, Dict[str, Any]] = {
    "concept_first": {
        "id": "concept_first",
        "label": "效果图先行",
        "shortLabel": "效果图先行",
        "defaultTab": "map",
        "skipStage0": False,
        "description": "先出多角度效果图/概念图定调风格，拍板后再切入建图、建模或特效。",
    },
    "direct_3d_map": {
        "id": "direct_3d_map",
        "label": "直出 3D 地图",
        "shortLabel": "直出 3D 地图",
        "defaultTab": "map",
        "skipStage0": True,
        "description": "跳过前置效果图门禁，直接用地形、光影与资产库快速搭建可看可改的 3D 初版场景。",
    },
    "standalone_prop_asset": {
        "id": "standalone_prop_asset",
        "label": "单件部件切入",
        "shortLabel": "单件部件",
        "defaultTab": "workbench",
        "skipStage0": True,
        "description": "无需先有地图，独立制作单棵树、建筑、道具或灯具 3D 资产，做好后一键入库并投放/撒播进任意地图。",
    },
    "standalone_character": {
        "id": "standalone_character",
        "label": "角色/生物切入",
        "shortLabel": "角色模型",
        "defaultTab": "workbench",
        "skipStage0": True,
        "description": "无需先有地图，独立制作角色、装备或怪物模型与骨骼挂点，随时入库或投放进场景。",
    },
    "local_refinement": {
        "id": "local_refinement",
        "label": "地图局部精修",
        "shortLabel": "局部精修",
        "defaultTab": "workbench",
        "skipStage0": True,
        "description": "直接从已有地图选中或点名物件拉进建模工作台精修材质/部件/挂点，再无损原位写回地图。",
    },
}


class CreationFlowManager:
    """Manages active creation flows, recipe+seed state, and bidirectional cross-workbench handoffs."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / "creation_flows.json"
        self._state: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        if self.state_path.is_file():
            try:
                raw = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw.setdefault("activeFlowId", "")
                    raw.setdefault("flows", {})
                    raw.setdefault("draftToAsset", {})
                    raw.setdefault("draftToMapObjects", {})
                    raw.setdefault("mapObjectToDraft", {})
                    return raw
            except Exception:
                pass
        return {
            "activeFlowId": "",
            "flows": {},
            "draftToAsset": {},
            "draftToMapObjects": {},
            "mapObjectToDraft": {},
        }

    def _save(self) -> None:
        self.state_path.write_text(
            json.dumps(self._state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get_catalog(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "entryModes": list(CREATION_ENTRY_MODES.values()),
            "activeFlowId": self._state.get("activeFlowId") or "",
        }

    def _ensure_active_flow(self, entry_mode: str = "direct_3d_map") -> Dict[str, Any]:
        fid = str(self._state.get("activeFlowId") or "")
        flows = self._state.setdefault("flows", {})
        if fid and fid in flows:
            return flows[fid]
        created = self.start_flow(entry_mode=entry_mode, prompt="")
        return flows[created["flow"]["flowId"]]

    def start_flow(
        self,
        *,
        entry_mode: str = "direct_3d_map",
        prompt: str = "",
        domain: str = "",
        recipe: Optional[Dict[str, Any]] = None,
        seed: Optional[int] = None,
        reference_images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        mode = str(entry_mode or "direct_3d_map").strip()
        if mode not in CREATION_ENTRY_MODES:
            return {
                "ok": False,
                "error": f"invalid entry_mode: {mode}",
                "valid": sorted(CREATION_ENTRY_MODES.keys()),
            }
        if recipe is not None and not isinstance(recipe, dict):
            return {"ok": False, "error": "recipe must be an object"}
        try:
            seed_val = int(seed) if seed is not None else 42
        except (TypeError, ValueError):
            return {"ok": False, "error": "seed must be an integer"}

        meta = CREATION_ENTRY_MODES[mode]
        fid = f"flow_{uuid.uuid4().hex[:8]}"
        flow = {
            "flowId": fid,
            "entryMode": mode,
            "entryLabel": meta["label"],
            "defaultTab": meta["defaultTab"],
            "skipStage0": meta["skipStage0"],
            "domain": str(domain or ""),
            "prompt": str(prompt or ""),
            "recipe": copy.deepcopy(recipe or {}),
            "seed": seed_val,
            "links": {
                "conceptUrls": list(reference_images or []),
                "draftIds": [],
                "assetIds": [],
                "mapObjectIds": [],
                "vfxIds": [],
            },
            "history": [
                {"action": "start_flow", "entryMode": mode, "at": _now_iso()},
            ],
            "createdAt": _now_iso(),
            "updatedAt": _now_iso(),
        }
        self._state.setdefault("flows", {})[fid] = flow
        self._state["activeFlowId"] = fid
        self._save()
        return {"ok": True, "flow": copy.deepcopy(flow)}

    def get_state(self, flow_id: str = "") -> Dict[str, Any]:
        flows = self._state.get("flows") or {}
        fid = str(flow_id or self._state.get("activeFlowId") or "")
        active = copy.deepcopy(flows.get(fid)) if fid in flows else None
        recent = sorted(
            (copy.deepcopy(f) for f in flows.values()),
            key=lambda x: str(x.get("updatedAt") or ""),
            reverse=True,
        )[:12]
        return {
            "ok": True,
            "activeFlowId": fid if active else "",
            "activeFlow": active,
            "recentFlows": recent,
            "entryModes": list(CREATION_ENTRY_MODES.values()),
            "links": {
                "draftToAsset": copy.deepcopy(self._state.get("draftToAsset") or {}),
                "draftToMapObjects": copy.deepcopy(self._state.get("draftToMapObjects") or {}),
                "mapObjectToDraft": copy.deepcopy(self._state.get("mapObjectToDraft") or {}),
            },
        }

    def bind_concept_to_flow(
        self,
        *,
        flow_id: str = "",
        concept_urls: Optional[List[str]] = None,
        target_draft_id: str = "",
        target_map_zone: str = "",
    ) -> Dict[str, Any]:
        flows = self._state.setdefault("flows", {})
        fid = str(flow_id or self._state.get("activeFlowId") or "")
        flow = flows.get(fid) if fid else None
        if flow is None:
            flow = self._ensure_active_flow("concept_first")
        urls = [str(u).strip() for u in (concept_urls or []) if str(u).strip()]
        existing = flow["links"].setdefault("conceptUrls", [])
        for u in urls:
            if u not in existing:
                existing.append(u)
        if target_draft_id and target_draft_id not in flow["links"]["draftIds"]:
            flow["links"]["draftIds"].append(target_draft_id)
        if target_map_zone:
            flow.setdefault("recipe", {})["targetMapZone"] = str(target_map_zone)
        flow["history"].append({
            "action": "bind_concept",
            "count": len(urls),
            "targetDraftId": target_draft_id,
            "targetMapZone": target_map_zone,
            "at": _now_iso(),
        })
        flow["updatedAt"] = _now_iso()
        self._save()
        return {"ok": True, "flow": copy.deepcopy(flow)}

    async def promote_asset_to_map(
        self,
        *,
        draft_id: str,
        map_editor: Any,
        asset_wb: Any,
        bridge: Any = None,
        mode: str = "place",
        position: Optional[List[float]] = None,
        region: Optional[List[float]] = None,
        max_items: int = 12,
        min_spacing: float = 6.0,
        seed: int = 42,
        layer: str = "default",
        recipe: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Promote a standalone modeling draft into the shared Asset Library and place/scatter it on the map."""
        draft = asset_wb.get_draft(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}

        asset_id = f"wb_{draft_id}"
        merged_recipe = copy.deepcopy(recipe or draft.get("treeRecipe") or {})
        effective_seed = int(merged_recipe.get("seed", seed)) if isinstance(merged_recipe, dict) else int(seed)
        asset_record = {
            "id": asset_id,
            "assetId": asset_id,
            "name": draft.get("name") or draft_id,
            "category": draft.get("category") or "props",
            "source": "asset_workbench",
            "draftId": draft_id,
            "proceduralType": draft.get("proceduralType") or "",
            "dimensions": copy.deepcopy(draft.get("dimensions") or [2.0, 2.0, 2.0]),
            "footprint": copy.deepcopy(draft.get("dimensions") or [2.0, 2.0, 2.0]),
            "size": copy.deepcopy(draft.get("dimensions") or [2.0, 2.0, 2.0]),
            "triangles": int((draft.get("activeLod") or {}).get("actualPreviewTris") or (draft.get("activeLod") or {}).get("estimatedTris") or draft.get("triangles") or 200),
            "color": draft.get("colorHex") or "#c8a97e",
            "colorHex": draft.get("colorHex") or "#c8a97e",
            "originAnchor": draft.get("originAnchor") or "bottom_center",
            "vfxSockets": copy.deepcopy(draft.get("vfxSockets") or []),
            "parts": copy.deepcopy(draft.get("parts") or []),
            "lodSummary": copy.deepcopy(draft.get("lodSummary") or []),
            "tags": list(dict.fromkeys([*(draft.get("tags") or []), "workbench", "promoted"])),
            "recipe": merged_recipe,
            "treeRecipe": copy.deepcopy(draft.get("treeRecipe")) if draft.get("treeRecipe") else None,
            "seed": effective_seed,
        }
        registered = map_editor.library.register_asset(asset_record)
        self._state.setdefault("draftToAsset", {})[draft_id] = asset_id

        mode_norm = str(mode or "place").strip().lower()
        placed_ids: List[str] = []
        map_result: Dict[str, Any] = {}

        if mode_norm == "register":
            map_result = {"ok": True, "mode": "register", "assetId": asset_id}
        elif mode_norm == "scatter":
            reg = region if (isinstance(region, list) and len(region) == 4) else [-30.0, -30.0, 30.0, 30.0]
            if bridge is not None:
                map_result = await map_editor.scatter_region(
                    bridge,
                    region=[float(x) for x in reg],
                    asset_ids=[asset_id],
                    min_spacing=float(min_spacing),
                    seed=int(seed),
                    max_items=int(max_items),
                    layer=str(layer or "foliage"),
                )
                for item in (
                    map_result.get("objects")
                    or map_result.get("placed")
                    or map_result.get("items")
                    or []
                ):
                    oid = str(item.get("objectId") or item.get("id") or "")
                    if oid and oid not in placed_ids:
                        placed_ids.append(oid)
                for oid in map_result.get("objectIds") or []:
                    soid = str(oid or "")
                    if soid and soid not in placed_ids:
                        placed_ids.append(soid)
            else:
                # Offline deterministic scatter preview + state tracking
                est = map_editor.estimate_scatter(
                    region=[float(x) for x in reg],
                    asset_ids=[asset_id],
                    min_spacing=float(min_spacing),
                    seed=int(seed),
                    max_items=int(max_items),
                    layer=str(layer or "foliage"),
                )
                placements = est.get("placements") or est.get("items") or est.get("candidates") or []
                for idx, pl in enumerate(placements):
                    oid = f"obj_{draft_id}_{idx + 1}"
                    pos_val = pl.get("pos") or [0.0, 0.0, 0.0]
                    map_editor._state.setdefault("objects", {})[oid] = {
                        "objectId": oid,
                        "name": f"{asset_record['name']}_{idx + 1}",
                        "assetId": asset_id,
                        "draftId": draft_id,
                        "pos": pos_val,
                        "rotY": float(pl.get("rotY", 0.0)),
                        "scale": float(pl.get("scale", 1.0)),
                        "layer": str(layer or "foliage"),
                        "locked": False,
                    }
                    placed_ids.append(oid)
                map_editor._save()
                map_result = {"ok": True, "mode": "offline_scatter", "placedCount": len(placed_ids), "estimate": est}
        else:
            pos = position if (isinstance(position, list) and len(position) == 3) else [0.0, 0.0, 0.0]
            if bridge is not None:
                map_result = await map_editor.place_asset(
                    bridge,
                    asset_id=asset_id,
                    pos=[float(x) for x in pos],
                    layer=str(layer or "default"),
                    name=str(asset_record["name"]),
                )
                for cand in (
                    map_result.get("objectId"),
                    (map_result.get("object") or {}).get("objectId"),
                ):
                    soid = str(cand or "")
                    if soid and soid not in placed_ids:
                        placed_ids.append(soid)
                for item in map_result.get("objects") or map_result.get("placed") or []:
                    soid = str(item.get("objectId") or item.get("id") or "")
                    if soid and soid not in placed_ids:
                        placed_ids.append(soid)
                for oid in map_result.get("objectIds") or []:
                    soid = str(oid or "")
                    if soid and soid not in placed_ids:
                        placed_ids.append(soid)
            else:
                oid = f"obj_{uuid.uuid4().hex[:8]}"
                map_editor._state.setdefault("objects", {})[oid] = {
                    "objectId": oid,
                    "name": str(asset_record["name"]),
                    "assetId": asset_id,
                    "draftId": draft_id,
                    "pos": [float(x) for x in pos],
                    "rotY": 0.0,
                    "scale": 1.0,
                    "layer": str(layer or "default"),
                    "locked": False,
                }
                map_editor._save()
                placed_ids.append(oid)
                map_result = {"ok": True, "mode": "offline_place", "objectId": oid, "pos": [float(x) for x in pos]}

        # Record bidirectional links + full instanceRefs with studio/version identity
        bound_studio_id = str((map_result.get("batch") or {}).get("studioId") or map_result.get("studioId") or "")
        d2m = self._state.setdefault("draftToMapObjects", {}).setdefault(draft_id, [])
        m2d = self._state.setdefault("mapObjectToDraft", {})
        irefs = self._state.setdefault("instanceRefs", {})
        for oid in placed_ids:
            if oid not in d2m:
                d2m.append(oid)
            m2d[oid] = draft_id
            irefs[oid] = {
                "objectId": oid,
                "draftId": draft_id,
                "assetId": asset_id,
                "assetVersionId": str(draft.get("versionId") or ""),
                "studioId": bound_studio_id,
                "projectId": str((map_result.get("batch") or {}).get("meta", {}).get("projectId") or ""),
            }

        flow = self._ensure_active_flow("standalone_prop_asset")
        if draft_id not in flow["links"]["draftIds"]:
            flow["links"]["draftIds"].append(draft_id)
        if asset_id not in flow["links"]["assetIds"]:
            flow["links"]["assetIds"].append(asset_id)
        for oid in placed_ids:
            if oid not in flow["links"]["mapObjectIds"]:
                flow["links"]["mapObjectIds"].append(oid)
        flow["history"].append({
            "action": "promote_to_map",
            "mode": mode_norm,
            "draftId": draft_id,
            "assetId": asset_id,
            "placedCount": len(placed_ids),
            "at": _now_iso(),
        })
        flow["updatedAt"] = _now_iso()
        self._save()

        return {
            "ok": bool(map_result.get("ok", True)),
            "draftId": draft_id,
            "assetId": asset_id,
            "registeredAsset": registered,
            "placedObjectIds": placed_ids,
            "mapResult": map_result,
            "flowId": flow["flowId"],
        }

    def extract_map_object_to_workbench(
        self,
        *,
        object_id: str,
        map_editor: Any,
        asset_wb: Any,
    ) -> Dict[str, Any]:
        """Pull an existing placed map object into the modeling workbench for lossless refinement."""
        snap = map_editor.snapshot_state()
        raw_state = getattr(map_editor, "_state", {}) or {}
        objs = dict(snap.get("objects") or raw_state.get("objects") or {})
        for b in raw_state.get("batches") or []:
            if b.get("status") == "undone":
                continue
            for b_oid, b_obj in (b.get("committedObjects") or {}).items():
                if b_oid not in objs and isinstance(b_obj, dict):
                    objs[b_oid] = b_obj
        obj = objs.get(object_id)
        if not obj:
            # Allow lookup by display name as fallback
            for cand in objs.values():
                if str(cand.get("name") or "").strip().lower() == str(object_id or "").strip().lower():
                    obj = cand
                    object_id = str(cand.get("objectId") or object_id)
                    break
        if not obj:
            return {"ok": False, "error": f"map object not found: {object_id}"}

        # If already linked to an existing draft, reuse it instead of duplicating
        existing_draft_id = self._state.get("mapObjectToDraft", {}).get(object_id) or obj.get("draftId") or ""
        if existing_draft_id and asset_wb.get_draft(existing_draft_id):
            draft = asset_wb.get_draft(existing_draft_id)
            reused = True
        else:
            asset_id = str(obj.get("assetId") or "")
            lib_asset = map_editor.library.get_asset(asset_id) if hasattr(map_editor.library, "get_asset") and asset_id else None
            dims = (lib_asset or {}).get("dimensions") or [2.0, 3.0, 2.0]
            color = (lib_asset or {}).get("colorHex") or "#c8a97e"
            sockets = (lib_asset or {}).get("vfxSockets") or []
            created = asset_wb.create_asset_draft(
                name=str(obj.get("name") or object_id),
                category=str((lib_asset or {}).get("category") or "props"),
                dimensions=[float(x) for x in dims] if len(dims) == 3 else [2.0, 3.0, 2.0],
                color_hex=str(color),
                vfx_sockets=copy.deepcopy(sockets),
                tags=["extracted_from_map", str(obj.get("layer") or "default")],
                loaded_target={
                    "objectId": object_id,
                    "name": str(obj.get("name") or object_id),
                    "pos": copy.deepcopy(obj.get("pos") or [0.0, 0.0, 0.0]),
                    "rotY": float(obj.get("rotY", 0.0)),
                    "scale": float(obj.get("scale", 1.0)),
                    "assetId": asset_id,
                },
            )
            existing_draft_id = created["draftId"]
            draft = asset_wb.get_draft(existing_draft_id)
            reused = False

        self._state.setdefault("mapObjectToDraft", {})[object_id] = existing_draft_id
        d2m = self._state.setdefault("draftToMapObjects", {}).setdefault(existing_draft_id, [])
        if object_id not in d2m:
            d2m.append(object_id)

        flow = self._ensure_active_flow("local_refinement")
        if existing_draft_id not in flow["links"]["draftIds"]:
            flow["links"]["draftIds"].append(existing_draft_id)
        if object_id not in flow["links"]["mapObjectIds"]:
            flow["links"]["mapObjectIds"].append(object_id)
        flow["history"].append({
            "action": "extract_from_map",
            "objectId": object_id,
            "draftId": existing_draft_id,
            "reused": reused,
            "at": _now_iso(),
        })
        flow["updatedAt"] = _now_iso()
        self._save()

        return {
            "ok": True,
            "objectId": object_id,
            "draftId": existing_draft_id,
            "reused": reused,
            "draft": copy.deepcopy(draft),
            "flowId": flow["flowId"],
        }

    async def writeback_draft_to_map(
        self,
        *,
        draft_id: str,
        map_editor: Any,
        asset_wb: Any,
        bridge: Any = None,
        scope: str = "single",
        target_object_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Write a refined workbench draft back to its linked map instance(s) in-place, honoring locks."""
        draft = asset_wb.get_draft(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}

        linked = list(target_object_ids or self._state.get("draftToMapObjects", {}).get(draft_id) or [])
        if not linked and isinstance(draft.get("loadedTarget"), dict):
            lt_oid = str(draft["loadedTarget"].get("objectId") or "")
            if lt_oid:
                linked = [lt_oid]
        if not linked:
            return {"ok": False, "error": f"no linked map objects for draft: {draft_id}"}

        # Respect map object lock protection (both lockedObjects registry and object flag)
        snap = map_editor.snapshot_state()
        objs = snap.get("objects") or getattr(map_editor, "_state", {}).get("objects") or {}
        locked_registry = snap.get("lockedObjects") or getattr(map_editor, "_state", {}).get("lockedObjects") or {}
        locked_ids = [
            oid for oid in linked
            if oid in locked_registry or (objs.get(oid) or {}).get("locked")
        ]
        if locked_ids:
            return {
                "ok": False,
                "error": "map_object_locked",
                "lockedObjectIds": locked_ids,
                "message": "目标地图物件处于锁定状态，请先解锁再写回。",
            }

        scope_map = {
            "single": "instance_only",
            "instance_only": "instance_only",
            "selected": "selected_references",
            "selected_references": "selected_references",
            "all": "selected_references",
            "all_instances": "selected_references",
        }
        wb_scope = scope_map.get(str(scope or "single").lower(), "instance_only")
        targets = linked[:1] if wb_scope == "instance_only" else linked

        if bridge is not None:
            # Guard against cross-project copy writeback (same objectId in Studio B copied from A)
            irefs = self._state.get("instanceRefs") or {}
            studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
            live_sid = str(studios[0]["id"]) if len(studios) == 1 else ""
            if not live_sid:
                return {"ok": False, "error": "请先连接唯一的 Studio。", "targetObjectIds": targets}
            for oid in targets:
                ref = irefs.get(oid) or {}
                expected_sid = str(ref.get("studioId") or "")
                if expected_sid and expected_sid != live_sid:
                    return {
                        "ok": False,
                        "error": f"物件 {oid} 属于工程 {expected_sid}，当前连接工程为 {live_sid}，已阻止跨工程写回。",
                        "targetObjectIds": targets,
                        "expectedStudioId": expected_sid,
                        "liveStudioId": live_sid,
                    }
            res = await asset_wb.replace_in_place(
                bridge,
                target_object_ids=targets,
                draft_id=draft_id,
                scope=wb_scope,
                register_to_library=True,
                library=map_editor.library,
                expected_studio_id=live_sid,
            )
        else:
            # Offline in-place writeback preserving map transform (pos/rotY/scale)
            updated: List[str] = []
            for oid in targets:
                cur = map_editor._state.setdefault("objects", {}).get(oid)
                if cur is not None:
                    cur["name"] = draft.get("name") or cur.get("name")
                    cur["colorHex"] = draft.get("colorHex") or cur.get("colorHex")
                    cur["draftId"] = draft_id
                    cur["draftVersionId"] = draft.get("versionId") or ""
                    cur["updatedAt"] = _now_iso()
                    updated.append(oid)
            map_editor._save()
            if not updated:
                res = {
                    "ok": False,
                    "mode": "offline_disconnected",
                    "error": "当前未连接 Studio，且没有可离线更新的目标物件。",
                    "updatedObjectIds": [],
                    "preservedTransforms": True,
                }
            else:
                res = {
                    "ok": True,
                    "mode": "offline_writeback",
                    "updatedObjectIds": updated,
                    "preservedTransforms": True,
                }

        flow = self._ensure_active_flow("local_refinement")
        flow["history"].append({
            "action": "writeback_to_map",
            "draftId": draft_id,
            "scope": wb_scope,
            "targetObjectIds": targets,
            "at": _now_iso(),
        })
        flow["updatedAt"] = _now_iso()
        self._save()

        return {
            "ok": bool(res.get("ok", True)),
            "draftId": draft_id,
            "scope": wb_scope,
            "targetObjectIds": targets,
            "result": res,
            "flowId": flow["flowId"],
        }

    async def attach_vfx_and_sync(
        self,
        *,
        vfx_id: str,
        draft_id: str,
        socket_name: str = "Socket_VFX",
        propagate_to_map: bool = True,
        vfx_wb: Any,
        asset_wb: Any,
        map_editor: Any,
        bridge: Any = None,
    ) -> Dict[str, Any]:
        """Attach a VFX preset to a draft's socket and optionally sync it to linked map instances."""
        draft = asset_wb.get_draft(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        preset = vfx_wb.get_preset(vfx_id)
        if not preset:
            return {"ok": False, "error": f"vfx preset not found: {vfx_id}"}

        # Ensure socket exists on draft
        sockets = list(draft.get("vfxSockets") or [])
        if not any(str(s.get("name") or "") == socket_name for s in sockets):
            sockets.append({"name": socket_name, "offset": [0.0, 1.0, 0.0], "attachedVfxId": vfx_id})
        else:
            for s in sockets:
                if str(s.get("name") or "") == socket_name:
                    s["attachedVfxId"] = vfx_id
        res_cfg = asset_wb.configure_rig_and_sockets(draft_id, sockets=sockets)
        if not res_cfg.get("ok"):
            return res_cfg

        linked_oids = list(self._state.get("draftToMapObjects", {}).get(draft_id) or [])
        synced_oids: List[str] = []
        planned_oids: List[str] = []
        batch_res: Dict[str, Any] = {"ok": True, "studioApplied": False, "results": []}
        if propagate_to_map and linked_oids:
            targets = [{"objectId": oid, "socketName": socket_name} for oid in linked_oids]
            batch_res = await vfx_wb.batch_attach_vfx(vfx_id, targets, studio=bridge, library=map_editor.library)
            for item in batch_res.get("results") or []:
                oid = str(item.get("objectId") or "")
                if not oid or not item.get("ok"):
                    continue
                if item.get("studioApplied"):
                    synced_oids.append(oid)
                else:
                    planned_oids.append(oid)

        flow = self._ensure_active_flow("standalone_prop_asset")
        if vfx_id not in flow["links"]["vfxIds"]:
            flow["links"]["vfxIds"].append(vfx_id)
        if draft_id not in flow["links"]["draftIds"]:
            flow["links"]["draftIds"].append(draft_id)
        flow["history"].append({
            "action": "attach_vfx_sync",
            "vfxId": vfx_id,
            "draftId": draft_id,
            "socketName": socket_name,
            "syncedMapObjects": synced_oids,
            "plannedMapObjects": planned_oids,
            "studioApplied": bool(batch_res.get("studioApplied", False)),
            "at": _now_iso(),
        })
        flow["updatedAt"] = _now_iso()
        self._save()

        return {
            "ok": bool(batch_res.get("ok", True)),
            "studioApplied": bool(batch_res.get("studioApplied", False)),
            "vfxId": vfx_id,
            "draftId": draft_id,
            "socketName": socket_name,
            "syncedMapObjectIds": synced_oids,
            "plannedMapObjectIds": planned_oids,
            "batchResult": batch_res,
            "flowId": flow["flowId"],
        }


def link_placed_map_objects(
    creation_flow: "CreationFlowManager",
    map_editor: Any,
    result: Dict[str, Any],
    *,
    project_id: str = "",
) -> int:
    """Shared helper linking placed/scattered map objects back to their source draft & studio identity."""
    if not isinstance(result, dict) or not result.get("ok"):
        return 0
    batch = result.get("batch") or {}
    bound_studio_id = str(batch.get("studioId") or result.get("studioId") or "")
    bound_project_id = str(project_id or (batch.get("meta") or {}).get("projectId") or "")
    linked_count = 0
    for obj in (result.get("objects") or []):
        if not isinstance(obj, dict):
            continue
        oid = str(obj.get("objectId") or "")
        aid = str(obj.get("assetId") or "")
        if not oid or not aid:
            continue
        lib_asset = map_editor.library.get_asset(aid)
        if not lib_asset:
            continue
        draft_id = str(lib_asset.get("draftId") or (lib_asset.get("metadata") or {}).get("draftId") or "")
        if draft_id:
            d_list = creation_flow._state.setdefault("draftToMapObjects", {}).setdefault(draft_id, [])
            if oid not in d_list:
                d_list.append(oid)
            creation_flow._state.setdefault("mapObjectToDraft", {})[oid] = draft_id
            creation_flow._state.setdefault("instanceRefs", {})[oid] = {
                "objectId": oid,
                "draftId": draft_id,
                "assetId": aid,
                "assetVersionId": str(lib_asset.get("versionId") or ""),
                "studioId": bound_studio_id,
                "projectId": bound_project_id,
            }
            linked_count += 1
    if linked_count:
        creation_flow._save()
    return linked_count
