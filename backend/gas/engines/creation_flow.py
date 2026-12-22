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
import math
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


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
        self._state_sig: tuple[int, int] = (0, 0)
        self._state: Dict[str, Any] = self._load()

    def _file_sig(self) -> tuple[int, int]:
        try:
            st = self.state_path.stat()
            return (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return (0, 0)

    def _reload_if_changed(self) -> None:
        sig = self._file_sig()
        if sig != (0, 0) and sig != self._state_sig:
            self._state = self._load()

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
                    raw.setdefault("instanceRefs", {})
                    self._state_sig = self._file_sig()
                    return raw
            except Exception:
                pass
        self._state_sig = (0, 0)
        return {
            "activeFlowId": "",
            "flows": {},
            "draftToAsset": {},
            "draftToMapObjects": {},
            "mapObjectToDraft": {},
            "instanceRefs": {},
        }

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(self._state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.state_path)
        self._state_sig = self._file_sig()

    def mark_instances_status(
        self,
        object_ids: List[str],
        status: str,
        *,
        batch_id: str = "",
    ) -> int:
        """Update lifecycle status (active / removed / restored) on instanceRefs without deleting history."""
        if status not in ("active", "removed", "restored"):
            raise ValueError(f"invalid instanceRef status: {status!r}")
        self._reload_if_changed()
        irefs = self._state.setdefault("instanceRefs", {})
        changed = 0
        now_s = _now_iso()
        for raw_oid in object_ids or []:
            oid = str(raw_oid or "").strip()
            if not oid:
                continue
            ref = irefs.get(oid)
            if not isinstance(ref, dict):
                draft_id = str((self._state.get("mapObjectToDraft") or {}).get(oid) or "")
                if not draft_id:
                    continue
                ref = {"objectId": oid, "draftId": draft_id}
                irefs[oid] = ref
            ref["status"] = status
            ref["statusUpdatedAt"] = now_s
            if batch_id:
                ref["lastBatchId"] = str(batch_id)
            changed += 1
        if changed:
            self._save()
        return changed

    def get_active_object_ids(
        self,
        draft_id: str = "",
        object_ids: Optional[List[str]] = None,
    ) -> List[str]:
        """Return only object IDs whose lifecycle status is active or restored (excludes removed)."""
        self._reload_if_changed()
        irefs = self._state.get("instanceRefs") or {}
        if object_ids is not None:
            candidates = list(object_ids)
        elif draft_id:
            candidates = list((self._state.get("draftToMapObjects") or {}).get(draft_id) or [])
        else:
            candidates = list(irefs.keys())
        out: List[str] = []
        for raw_oid in candidates:
            oid = str(raw_oid or "").strip()
            if not oid:
                continue
            ref = irefs.get(oid)
            if isinstance(ref, dict) and ref.get("status") == "removed":
                continue
            if oid not in out:
                out.append(oid)
        return out

    def active_instance_refs(self, draft_id: str = "") -> Dict[str, Dict[str, Any]]:
        """Return deep copy of active/restored instanceRefs (optionally scoped to a draftId)."""
        self._reload_if_changed()
        irefs = self._state.get("instanceRefs") or {}
        out: Dict[str, Dict[str, Any]] = {}
        for oid, ref in irefs.items():
            if not isinstance(ref, dict):
                continue
            if ref.get("status") == "removed":
                continue
            if draft_id and str(ref.get("draftId") or "") != draft_id:
                continue
            out[oid] = copy.deepcopy(ref)
        return out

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
        self._reload_if_changed()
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
                "instanceRefs": copy.deepcopy(self._state.get("instanceRefs") or {}),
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
        draft_version_id: str = "",
    ) -> Dict[str, Any]:
        """Promote a standalone modeling draft into the shared Asset Library and place/scatter it on the map."""
        self._reload_if_changed()
        draft = asset_wb.get_draft(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}

        current_draft_ver = str(draft.get("versionId") or "").strip()
        expected_draft_ver = str(draft_version_id or "").strip()
        if expected_draft_ver and current_draft_ver and expected_draft_ver != current_draft_ver:
            return {
                "ok": False,
                "error": "stale_draft_version",
                "message": f"草稿版本已过期（提交 {expected_draft_ver}，当前 {current_draft_ver}），请刷新预览后再注册/投放。",
                "draftId": draft_id,
                "expectedDraftVersionId": expected_draft_ver,
                "currentDraftVersionId": current_draft_ver,
            }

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
            "draftVersionId": current_draft_ver,
            "versionId": current_draft_ver,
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
        reg_asset = (registered.get("asset") if isinstance(registered, dict) else None) or {}
        immutable_asset_ver = str(reg_asset.get("assetVersionId") or reg_asset.get("versionId") or f"av_{asset_id}_v1")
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
                        "assetVersionId": immutable_asset_ver,
                        "draftId": draft_id,
                        "draftVersionId": current_draft_ver,
                        "pos": pos_val,
                        "rotY": float(pl.get("rotY", 0.0)),
                        "scale": float(pl.get("scale", 1.0)),
                        "layer": str(layer or "foliage"),
                        "parts": copy.deepcopy(asset_record.get("parts") or []),
                        "vfxSockets": copy.deepcopy(asset_record.get("vfxSockets") or []),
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
                    "assetVersionId": immutable_asset_ver,
                    "draftId": draft_id,
                    "draftVersionId": current_draft_ver,
                    "pos": [float(x) for x in pos],
                    "rotY": 0.0,
                    "scale": 1.0,
                    "layer": str(layer or "default"),
                    "parts": copy.deepcopy(asset_record.get("parts") or []),
                    "vfxSockets": copy.deepcopy(asset_record.get("vfxSockets") or []),
                    "locked": False,
                }
                map_editor._save()
                placed_ids.append(oid)
                map_result = {"ok": True, "mode": "offline_place", "objectId": oid, "pos": [float(x) for x in pos]}

        # Record bidirectional links + full instanceRefs with studio/version/lifecycle identity
        bound_studio_id = str((map_result.get("batch") or {}).get("studioId") or map_result.get("studioId") or "")
        bound_place_file = str((map_result.get("batch") or {}).get("placeFile") or map_result.get("placeFile") or "")
        d2m = self._state.setdefault("draftToMapObjects", {}).setdefault(draft_id, [])
        m2d = self._state.setdefault("mapObjectToDraft", {})
        irefs = self._state.setdefault("instanceRefs", {})
        now_s = _now_iso()
        for oid in placed_ids:
            if oid not in d2m:
                d2m.append(oid)
            m2d[oid] = draft_id
            irefs[oid] = {
                "objectId": oid,
                "draftId": draft_id,
                "draftVersionId": current_draft_ver,
                "assetId": asset_id,
                "assetVersionId": immutable_asset_ver,
                "studioId": bound_studio_id,
                "placeFile": bound_place_file,
                "projectId": str((map_result.get("batch") or {}).get("meta", {}).get("projectId") or ""),
                "status": "active",
                "statusUpdatedAt": now_s,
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
            "draftVersionId": current_draft_ver,
            "assetId": asset_id,
            "assetVersionId": immutable_asset_ver,
            "placedCount": len(placed_ids),
            "at": now_s,
        })
        flow["updatedAt"] = now_s
        self._save()

        return {
            "ok": bool(map_result.get("ok", True)),
            "draftId": draft_id,
            "draftVersionId": current_draft_ver,
            "assetId": asset_id,
            "assetVersionId": immutable_asset_ver,
            "registeredAsset": registered,
            "placedObjectIds": placed_ids,
            "mapResult": map_result,
            "flowId": flow["flowId"],
            "envelope": build_operation_envelope(
                project_id=str((map_result.get("batch") or {}).get("meta", {}).get("projectId") or ""),
                engine_session_id=bound_studio_id,
                target_ids=placed_ids or [asset_id],
                base_revision=current_draft_ver,
                operation_id=f"op_promote_{uuid.uuid4().hex[:8]}",
                generation=1,
            ),
        }

    def extract_map_object_to_workbench(
        self,
        *,
        object_id: str,
        map_editor: Any,
        asset_wb: Any,
    ) -> Dict[str, Any]:
        """Pull an existing placed map object into the modeling workbench for lossless refinement."""
        self._reload_if_changed()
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
        existing_ref = (self._state.get("instanceRefs") or {}).get(object_id) or {}
        existing_draft_id = self._state.get("mapObjectToDraft", {}).get(object_id) or obj.get("draftId") or ""
        if existing_draft_id and asset_wb.get_draft(existing_draft_id):
            draft = asset_wb.get_draft(existing_draft_id)
            reused = True
        else:
            asset_id = str(obj.get("assetId") or "")
            lib_asset = map_editor.library.get_asset(asset_id) if hasattr(map_editor.library, "get_asset") and asset_id else None
            dims = (lib_asset or {}).get("dimensions") or [2.0, 3.0, 2.0]
            color = (lib_asset or {}).get("colorHex") or "#c8a97e"
            sockets = obj.get("vfxSockets") or (lib_asset or {}).get("vfxSockets") or []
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
                    "assetVersionId": str(existing_ref.get("assetVersionId") or obj.get("assetVersionId") or ""),
                    "studioId": str(existing_ref.get("studioId") or ""),
                    "projectId": str(existing_ref.get("projectId") or ""),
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
            "targetContext": {
                "objectId": object_id,
                "draftId": existing_draft_id,
                "assetVersionId": str(existing_ref.get("assetVersionId") or obj.get("assetVersionId") or ""),
                "studioId": str(existing_ref.get("studioId") or ""),
                "projectId": str(existing_ref.get("projectId") or ""),
                "defaultScope": "instance_only",
            },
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
        draft_version_id: str = "",
        expected_studio_id: str = "",
        expected_project_id: str = "",
        part_patches: Optional[List[Dict[str, Any]]] = None,
        idempotency_key: str = "",
    ) -> Dict[str, Any]:
        """Write a refined workbench draft or surgical field-level part patch back to active map instance(s)."""
        from .asset_vfx_workbench import _make_recovery, validate_studio_target_refs

        self._reload_if_changed()
        draft = asset_wb.get_draft(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}

        current_draft_ver = str(draft.get("versionId") or "").strip()
        expected_draft_ver = str(draft_version_id or "").strip()
        if expected_draft_ver and current_draft_ver and expected_draft_ver != current_draft_ver:
            return {
                "ok": False,
                "error": "stale_draft_version",
                "message": f"草稿版本已过期（提交 {expected_draft_ver}，当前 {current_draft_ver}），请刷新后再写回。",
                "draftId": draft_id,
                "expectedDraftVersionId": expected_draft_ver,
                "currentDraftVersionId": current_draft_ver,
                "recovery": _make_recovery(
                    stage="validate_version",
                    preserved="目标实例与草稿均未改动",
                    next_actions=["刷新草稿最新版本后再确认写回"],
                ),
            }

        irefs = self._state.get("instanceRefs") or {}
        if target_object_ids:
            linked = list(target_object_ids)
            removed_targets = [
                oid for oid in linked
                if isinstance(irefs.get(oid), dict) and irefs[oid].get("status") == "removed"
            ]
            if removed_targets:
                return {
                    "ok": False,
                    "error": "target_instance_removed",
                    "removedObjectIds": removed_targets,
                    "message": "目标地图物件已被撤回移除，无法写回。",
                    "recovery": _make_recovery(
                        stage="resolve_target",
                        preserved="未写入任何已撤回实例",
                        not_done=removed_targets,
                        next_actions=["先重做恢复该实例或重新选定在场实例"],
                    ),
                }
        else:
            linked = self.get_active_object_ids(draft_id=draft_id)
        if not linked and isinstance(draft.get("loadedTarget"), dict):
            lt_oid = str(draft["loadedTarget"].get("objectId") or "")
            if lt_oid and not (isinstance(irefs.get(lt_oid), dict) and irefs[lt_oid].get("status") == "removed"):
                linked = [lt_oid]
        if not linked:
            return {"ok": False, "error": f"no active linked map objects for draft: {draft_id}"}

        # Respect map object lock protection (both lockedObjects registry and object flag)
        snap = map_editor.snapshot_state()
        objs = snap.get("objects") or getattr(map_editor, "_state", {}).get("objects") or {}
        locked_registry = snap.get("lockedObjects") or getattr(map_editor, "_state", {}).get("lockedObjects") or {}
        locked_ids = [
            oid for oid in linked
            if oid in locked_registry or (objs.get(oid) or {}).get("locked")
        ]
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
        target_locked = [oid for oid in targets if oid in locked_ids]
        if target_locked:
            return {
                "ok": False,
                "error": "map_object_locked",
                "lockedObjectIds": target_locked,
                "message": "目标地图物件处于锁定状态，请先解锁再写回。",
                "recovery": _make_recovery(
                    stage="check_locks",
                    preserved="锁定物件与其余实例均未被修改",
                    not_done=target_locked,
                    next_actions=["先解锁目标物件再写回", "或改选未锁定的实例"],
                ),
            }

        if bridge is not None:
            guard = await validate_studio_target_refs(
                targets,
                bridge=bridge,
                instance_refs=irefs,
                expected_studio_id=expected_studio_id,
                expected_project_id=expected_project_id,
            )
            if not guard.get("ok"):
                return {
                    "ok": False,
                    "error": guard.get("message") or guard.get("error"),
                    "errorCode": guard.get("error"),
                    "targetObjectIds": targets,
                    "expectedStudioId": guard.get("expectedStudioId"),
                    "liveStudioId": guard.get("liveStudioId"),
                    "recovery": _make_recovery(
                        stage="validate_target",
                        preserved="原工程与其他实例均未修改",
                        not_done=targets,
                        next_actions=["切回原 Studio 工程后再写回", "或重新在当前工程选定目标"],
                    ),
                }
            live_sid = str(guard["liveStudioId"])
            if part_patches and wb_scope == "instance_only" and hasattr(asset_wb, "patch_instance_parts_in_place"):
                res = await asset_wb.patch_instance_parts_in_place(
                    bridge,
                    target_object_id=targets[0],
                    patch_parts=part_patches,
                    expected_studio_id=live_sid,
                    expected_project_id=expected_project_id,
                    instance_refs=irefs,
                    idempotency_key=idempotency_key,
                    draft_id=draft_id,
                    draft_version_id=current_draft_ver,
                )
            else:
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
            # Offline in-place writeback preserving map transform (pos/rotY/scale) & untouched parts
            updated: List[str] = []
            for oid in targets:
                cur = map_editor._state.setdefault("objects", {}).get(oid)
                if cur is not None:
                    if part_patches:
                        cur_parts = cur.setdefault("parts", copy.deepcopy(draft.get("parts") or []))
                        by_name = {str(p.get("name")): p for p in cur_parts if isinstance(p, dict)}
                        for pp in part_patches:
                            pname = str(pp.get("name") or "")
                            flds = pp.get("fields") if isinstance(pp.get("fields"), dict) else pp
                            if pname in by_name and isinstance(flds, dict):
                                for fk, fv in flds.items():
                                    if fk in ("color", "transparency", "size", "pos", "rot", "shape", "material"):
                                        by_name[pname][fk] = copy.deepcopy(fv)
                    else:
                        cur["name"] = draft.get("name") or cur.get("name")
                        cur["colorHex"] = draft.get("colorHex") or cur.get("colorHex")
                    cur["draftId"] = draft_id
                    cur["draftVersionId"] = current_draft_ver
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
                    "recovery": _make_recovery(
                        stage="studio_disconnected",
                        preserved="本地草稿已保留，未发生误写",
                        not_done=targets,
                        next_actions=["连接 Studio 后重新执行写回"],
                    ),
                }
            else:
                res = {
                    "ok": True,
                    "mode": "offline_writeback",
                    "updatedObjectIds": updated,
                    "preservedTransforms": True,
                    "readbackVerified": False,
                }

        flow = self._ensure_active_flow("local_refinement")
        flow["history"].append({
            "action": "writeback_to_map",
            "draftId": draft_id,
            "draftVersionId": current_draft_ver,
            "scope": wb_scope,
            "patchMode": "patch_diff" if part_patches else "replace",
            "targetObjectIds": targets,
            "at": _now_iso(),
        })
        flow["updatedAt"] = _now_iso()
        self._save()

        out: Dict[str, Any] = {
            "ok": bool(res.get("ok", True)),
            "draftId": draft_id,
            "draftVersionId": current_draft_ver,
            "scope": wb_scope,
            "targetObjectIds": targets,
            "readbackVerified": bool(res.get("readbackVerified", False)),
            "alreadyExecuted": bool(res.get("alreadyExecuted", False)),
            "replacementId": res.get("replacementId"),
            "result": res,
            "flowId": flow["flowId"],
            "envelope": build_operation_envelope(
                project_id=str(expected_project_id or ""),
                engine_session_id=str(res.get("studioId") or expected_studio_id or ""),
                target_ids=targets,
                base_revision=current_draft_ver,
                operation_id=str(res.get("replacementId") or f"op_wb_{uuid.uuid4().hex[:8]}"),
                generation=1,
            ),
        }
        if isinstance(res.get("recovery"), dict):
            out["recovery"] = res["recovery"]
        return out

    async def rebind_studio_session(
        self,
        *,
        bridge: Any,
        asset_wb: Any = None,
        vfx_wb: Any = None,
        confirm_rebind: bool = False,
        expected_place_file: str = "",
        project_id: str = "",
        old_studio_id: str = "",
    ) -> Dict[str, Any]:
        """Explicitly rebind active instanceRefs, replacement records & VFX mounts to a reopened Studio session.

        NEVER runs automatically. Default undo/rollback stays fail-closed unless caller passes
        confirm_rebind=True (and matching expected_place_file / recorded placeFile basename).
        """
        from .asset_vfx_workbench import _norm_place_basename

        if confirm_rebind is not True:
            return {
                "ok": False,
                "error": "rebind_confirmation_required",
                "message": "重绑需要显式传入 confirmRebind=True 确认是同一工程文件。",
            }
        if bridge is None:
            return {"ok": False, "error": "studio_unavailable", "message": "Studio 未连接。"}
        studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
        usable = [s for s in (studios or []) if isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable"]
        if len(usable) != 1:
            return {"ok": False, "error": "studio_unavailable", "message": "请先连接唯一的 Studio。"}
        st = usable[0]
        mode = str(st.get("mode") or "")
        if mode and mode != "Edit":
            return {"ok": False, "error": "studio_not_edit_mode", "message": f"需要 Edit 模式（当前 {mode}）。"}
        live_sid = str(st["id"])
        live_place = str(st.get("file") or st.get("placeName") or st.get("name") or "").strip()
        live_base = _norm_place_basename(live_place)
        exp_place = str(expected_place_file or "").strip()
        exp_base = _norm_place_basename(exp_place)
        if exp_base and (not live_base or exp_base != live_base):
            return {
                "ok": False,
                "error": "place_file_mismatch",
                "message": f"工程文件不匹配（期望 {exp_place}，当前 {live_place}），已拒绝重绑。",
                "expectedPlaceFile": exp_place,
                "livePlaceFile": live_place,
                "liveStudioId": live_sid,
            }

        self._reload_if_changed()
        exp_pid = str(project_id or "").strip()
        filter_old = str(old_studio_id or "").strip()
        rebound_refs: List[str] = []
        skipped: List[Dict[str, Any]] = []
        now_s = _now_iso()
        irefs = self._state.get("instanceRefs") or {}
        for oid, ref in irefs.items():
            if not isinstance(ref, dict) or ref.get("status") == "removed":
                continue
            ref_sid = str(ref.get("studioId") or "").strip()
            if filter_old and ref_sid != filter_old:
                continue
            if ref_sid == live_sid:
                if not ref.get("placeFile") and live_place:
                    ref["placeFile"] = live_place
                continue
            ref_pid = str(ref.get("projectId") or "").strip()
            if exp_pid and ref_pid and ref_pid != exp_pid:
                skipped.append({"kind": "instanceRef", "id": oid, "reason": "project_mismatch", "recordedProjectId": ref_pid})
                continue
            ref_place = str(ref.get("placeFile") or "").strip()
            ref_base = _norm_place_basename(ref_place)
            if ref_base and live_base and ref_base != live_base:
                skipped.append({
                    "kind": "instanceRef",
                    "id": oid,
                    "reason": "place_file_mismatch",
                    "recordedPlaceFile": ref_place,
                    "livePlaceFile": live_place,
                })
                continue
            if ref_sid:
                prev_list = ref.setdefault("previousStudioIds", [])
                if ref_sid not in prev_list:
                    prev_list.append(ref_sid)
            ref["studioId"] = live_sid
            if live_place:
                ref["placeFile"] = live_place
            ref["reboundAt"] = now_s
            rebound_refs.append(str(oid))
        if rebound_refs:
            self._save()

        rebound_reps: List[str] = []
        if asset_wb is not None and hasattr(asset_wb, "rebind_studio_session"):
            aw_res = await asset_wb.rebind_studio_session(
                bridge,
                confirm_rebind=True,
                expected_place_file=exp_place,
                project_id=exp_pid,
                old_studio_id=filter_old,
            )
            if not aw_res.get("ok"):
                return aw_res
            rebound_reps = list(aw_res.get("reboundReplacementIds") or [])
            for item in (aw_res.get("skippedMismatched") or []):
                skipped.append({"kind": "replacement", **item})

        rebound_mounts: List[str] = []
        if vfx_wb is not None and isinstance(getattr(vfx_wb, "_state", None), dict):
            mounts_changed = False
            for mnt in (vfx_wb._state.get("mounts") or []):
                if not isinstance(mnt, dict) or mnt.get("mountStatus") == "detached" or mnt.get("detached"):
                    continue
                msid = str(mnt.get("studioId") or "").strip()
                if filter_old and msid != filter_old:
                    continue
                if msid == live_sid:
                    if not mnt.get("placeFile") and live_place:
                        mnt["placeFile"] = live_place
                    continue
                mpid = str(mnt.get("projectId") or "").strip()
                if exp_pid and mpid and mpid != exp_pid:
                    skipped.append({"kind": "vfxMount", "id": mnt.get("mountId"), "reason": "project_mismatch", "recordedProjectId": mpid})
                    continue
                mplace = str(mnt.get("placeFile") or "").strip()
                mbase = _norm_place_basename(mplace)
                if mbase and live_base and mbase != live_base:
                    skipped.append({
                        "kind": "vfxMount",
                        "id": mnt.get("mountId"),
                        "reason": "place_file_mismatch",
                        "recordedPlaceFile": mplace,
                        "livePlaceFile": live_place,
                    })
                    continue
                if msid:
                    prev_list = mnt.setdefault("previousStudioIds", [])
                    if msid not in prev_list:
                        prev_list.append(msid)
                mnt["studioId"] = live_sid
                if live_place:
                    mnt["placeFile"] = live_place
                mnt["reboundAt"] = now_s
                rebound_mounts.append(str(mnt.get("mountId") or ""))
                mounts_changed = True
            if mounts_changed and hasattr(vfx_wb, "_save"):
                vfx_wb._save()

        return {
            "ok": True,
            "liveStudioId": live_sid,
            "livePlaceFile": live_place,
            "reboundInstanceRefIds": rebound_refs,
            "reboundReplacementIds": rebound_reps,
            "reboundMountIds": rebound_mounts,
            "skippedMismatched": skipped,
        }

    async def undo_instance_edit(
        self,
        *,
        object_id: str,
        asset_wb: Any,
        replacement_id: str = "",
        bridge: Any = None,
        expected_studio_id: str = "",
        expected_project_id: str = "",
        confirm_rebind: bool = False,
        expected_place_file: str = "",
        vfx_wb: Any = None,
    ) -> Dict[str, Any]:
        """Safely undo an instance edit via 3-way field-level diff (preserves manual roof & Studio move)."""
        from .asset_vfx_workbench import _make_recovery, validate_studio_target_refs

        self._reload_if_changed()
        oid = str(object_id or "").strip()
        irefs = self._state.get("instanceRefs") or {}
        if bridge is None:
            return {
                "ok": False,
                "error": "cross_restart_undo_unavailable",
                "message": "Studio 未连接，无法安全执行跨重启实机撤回；可使用草稿版本历史恢复。",
                "targetObjectId": oid,
                "recovery": _make_recovery(
                    stage="studio_disconnected",
                    preserved="当前实例与人工修改均未变动",
                    not_done=[oid] if oid else [],
                    next_actions=["连接原 Studio 工程后再撤回", "或前往草稿版本历史恢复旧版本"],
                ),
            }
        if confirm_rebind is True:
            rb_res = await self.rebind_studio_session(
                bridge=bridge,
                asset_wb=asset_wb,
                vfx_wb=vfx_wb,
                confirm_rebind=True,
                expected_place_file=expected_place_file,
                project_id=expected_project_id,
            )
            if not rb_res.get("ok"):
                return {
                    **rb_res,
                    "recovery": _make_recovery(
                        stage="rebind_studio_session",
                        preserved="目标实例与所有人工修改未变动",
                        not_done=[oid] if oid else [],
                        next_actions=["确认打开的是同一工程文件后再重试"],
                    ),
                }
            # Refresh after explicit rebind so validate_studio_target_refs sees updated studioId
            self._reload_if_changed()
            irefs = self._state.get("instanceRefs") or {}
            if expected_studio_id and rb_res.get("liveStudioId"):
                expected_studio_id = str(rb_res["liveStudioId"])
        guard = await validate_studio_target_refs(
            [oid],
            bridge=bridge,
            instance_refs=irefs,
            expected_studio_id=expected_studio_id,
            expected_project_id=expected_project_id,
        )
        if not guard.get("ok"):
            return {
                **guard,
                "recovery": _make_recovery(
                    stage="validate_target",
                    preserved="目标实例未变动",
                    not_done=[oid],
                    next_actions=["切回原 Studio 工程后再撤回"],
                ),
            }
        res = await asset_wb.rollback_replacement(
            bridge,
            replacement_id=replacement_id or None,
            target_object_id=oid,
        )
        if isinstance(res, dict) and not res.get("ok") and res.get("error") == "no_rollback_target":
            return {
                **res,
                "error": "cross_restart_undo_unavailable",
                "cause": "no_rollback_target",
                "envelope": build_operation_envelope(
                    project_id=str(expected_project_id or ""),
                    engine_session_id=str(expected_studio_id or ""),
                    target_ids=[oid] if oid else [],
                    operation_id=str(replacement_id or f"op_undo_{uuid.uuid4().hex[:8]}"),
                ),
            }
        if isinstance(res, dict):
            res = {
                **res,
                "envelope": build_operation_envelope(
                    project_id=str(expected_project_id or ""),
                    engine_session_id=str(expected_studio_id or ""),
                    target_ids=[oid] if oid else [],
                    operation_id=str(res.get("replacementId") or replacement_id or f"op_undo_{uuid.uuid4().hex[:8]}"),
                ),
            }
        return res

    async def build_world_state_snapshot(
        self,
        *,
        map_editor: Any,
        asset_wb: Any,
        vfx_wb: Any,
        bridge: Any = None,
        project_id: str = "",
        target_object_ids: Optional[List[str]] = None,
        include_geometry: bool = False,
    ) -> Dict[str, Any]:
        """Unified World-State Readback strictly separating engineFacts, computed, and constraints."""
        from .map_editor import build_inspect_instance_spatial_luau, build_read_map_objects_luau, editable_studio_id

        self._reload_if_changed()
        if hasattr(asset_wb, "reload_state"):
            asset_wb.reload_state()
        if hasattr(vfx_wb, "reload_state"):
            vfx_wb.reload_state()
        map_snap = map_editor.snapshot_state(project_id=project_id)
        irefs = self._state.get("instanceRefs") or {}
        active_refs = {
            oid: copy.deepcopy(r)
            for oid, r in irefs.items()
            if isinstance(r, dict) and r.get("status") != "removed"
            and (not project_id or str(r.get("projectId") or "") in ("", project_id))
        }
        removed_refs = [
            oid for oid, r in irefs.items()
            if isinstance(r, dict) and r.get("status") == "removed"
        ]
        # Collect objectIds to probe in Studio
        probe_ids = list(dict.fromkeys([
            *(str(x).strip() for x in (target_object_ids or []) if str(x).strip()),
            *list(active_refs.keys()),
        ]))
        for b in (map_editor._state.get("batches") or []):
            if b.get("status") == "undone":
                continue
            for oid in (b.get("objectIds") or []):
                if oid not in probe_ids:
                    probe_ids.append(oid)

        engine_facts: Dict[str, Any] = {
            "connected": False,
            "studioId": "",
            "unverified": True,
            "objects": {},
            "checkedObjectIds": probe_ids,
        }
        if bridge is not None:
            try:
                studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.05)
                live_sid = editable_studio_id(studios)
                if live_sid:
                    engine_facts["connected"] = True
                    engine_facts["studioId"] = live_sid
                    if probe_ids:
                        rb = await bridge.execute_luau(build_read_map_objects_luau(probe_ids), studio_id=live_sid, timeout=10.0)
                        live_objs = rb.get("objects") if isinstance(rb, dict) and rb.get("ok") else None
                        if live_objs == []:
                            live_objs = {}
                        if isinstance(live_objs, dict):
                            engine_facts["objects"] = live_objs
                            engine_facts["unverified"] = False
                    else:
                        engine_facts["unverified"] = False
                    if include_geometry:
                        sp_rb = await bridge.execute_luau(
                            build_inspect_instance_spatial_luau(probe_ids),
                            studio_id=live_sid,
                            timeout=10.0,
                        )
                        sp_objs = sp_rb.get("objects") if isinstance(sp_rb, dict) and sp_rb.get("ok") else None
                        if sp_objs == []:
                            sp_objs = {}
                        if isinstance(sp_objs, dict):
                            engine_facts["spatial"] = sp_objs
            except Exception as exc:
                engine_facts["error"] = str(exc) or "studio_readback_failed"

        draft_versions = {
            did: {
                "versionId": str(d.get("versionId") or ""),
                "versionLocked": bool(d.get("versionLocked", False)),
                "partCount": len(d.get("parts") or []),
                "hasManualOverlay": bool(
                    isinstance(d.get("manualOverlay"), dict)
                    and (d["manualOverlay"].get("added") or d["manualOverlay"].get("overrides") or d["manualOverlay"].get("removed"))
                ),
            }
            for did, d in (asset_wb._state.get("drafts") or {}).items()
            if isinstance(d, dict)
        }
        mounts = vfx_wb.list_mounts(active_only=True) if hasattr(vfx_wb, "list_mounts") else []
        locked_map = dict(map_snap.get("lockedObjects") or {})
        engine_obj_count = len(engine_facts.get("objects") or {})
        active_inst_count = len(active_refs)
        active_mount_count = len(mounts)
        locked_count = len(locked_map)
        return {
            "ok": True,
            "projectId": str(project_id or ""),
            "engineObjectCount": engine_obj_count,
            "computedActiveCount": active_inst_count,
            "computedMountCount": active_mount_count,
            "lockedCount": locked_count,
            "counts": {
                "engineObjects": engine_obj_count,
                "activeInstances": active_inst_count,
                "removedInstances": len(removed_refs),
                "vfxMounts": active_mount_count,
                "lockedObjects": locked_count,
                "drafts": len(draft_versions),
                "terrainOps": len(map_snap.get("terrainHistory") or []),
                "batches": len(map_snap.get("batches") or []),
                "redo": int(map_snap.get("redoCount") or 0),
            },
            "engineFacts": engine_facts,
            "computed": {
                "instanceRefs": active_refs,
                "activeInstanceCount": len(active_refs),
                "removedInstanceIds": removed_refs,
                "removedInstanceCount": len(removed_refs),
                "draftVersions": draft_versions,
                "vfxMounts": mounts,
                "activeVfxMountCount": len(mounts),
                "terrainOpCount": len(map_snap.get("terrainHistory") or []),
                "batchCount": len(map_snap.get("batches") or []),
                "redoCount": int(map_snap.get("redoCount") or 0),
                "roadCorridors": list(map_snap.get("roadCorridors") or []),
            },
            "constraints": {
                "lockedObjectIds": sorted(locked_map.keys()),
                "lockedObjects": locked_map,
                "lockedDraftIds": sorted(did for did, info in draft_versions.items() if info["versionLocked"]),
            },
            "envelope": build_operation_envelope(
                project_id=str(project_id or ""),
                engine_session_id=str(engine_facts.get("studioId") or ""),
                target_ids=probe_ids,
                operation_id=f"op_ws_{uuid.uuid4().hex[:8]}",
            ),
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
        expected_studio_id: str = "",
        expected_project_id: str = "",
        target_object_ids: Optional[List[str]] = None,
        scope: str = "draft_all",
        sync_draft_socket: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Attach a VFX preset to a draft (draft_all) or ONLY specified instance(s) (instance_only)."""
        from .asset_vfx_workbench import _make_recovery, validate_studio_target_refs

        self._reload_if_changed()
        has_draft = bool(str(draft_id or "").strip())
        draft = asset_wb.get_draft(draft_id) if has_draft else None
        if has_draft and not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        preset = vfx_wb.get_preset(vfx_id)
        if not preset:
            return {"ok": False, "error": f"vfx preset not found: {vfx_id}"}

        scope_norm = str(scope or ("instance_only" if target_object_ids else "draft_all")).strip().lower()
        is_single_scope = scope_norm in ("single", "instance_only") or bool(target_object_ids)
        should_sync_draft = bool(draft is not None) and ((not is_single_scope) if sync_draft_socket is None else bool(sync_draft_socket))

        irefs = self._state.get("instanceRefs") or {}
        if target_object_ids:
            all_linked = [str(x).strip() for x in target_object_ids if str(x).strip()]
            removed_explicit = [
                oid for oid in all_linked
                if isinstance(irefs.get(oid), dict) and irefs[oid].get("status") == "removed"
            ]
            if removed_explicit:
                return {
                    "ok": False,
                    "studioApplied": False,
                    "error": "target_instance_removed",
                    "removedObjectIds": removed_explicit,
                    "syncedMapObjectIds": [],
                    "plannedMapObjectIds": [],
                    "recovery": _make_recovery(
                        stage="resolve_target",
                        preserved="未挂载到已撤回实例，草稿未改动",
                        not_done=removed_explicit,
                        next_actions=["先重做恢复目标实例或改选在场实例"],
                    ),
                }
            linked_oids = list(dict.fromkeys(all_linked))
            skipped_inactive: List[str] = []
        else:
            all_linked = list(self._state.get("draftToMapObjects", {}).get(draft_id) or [])
            linked_oids = self.get_active_object_ids(draft_id=draft_id, object_ids=all_linked)
            skipped_inactive = [oid for oid in all_linked if oid not in linked_oids]
            if scope_norm in ("single", "instance_only"):
                linked_oids = linked_oids[:1]

        # Validate ALL target instanceRefs project ownership BEFORE mutating draft or writing to Studio
        locked_sid = str(expected_studio_id or "").strip()
        if propagate_to_map and bridge is not None and linked_oids:
            guard = await validate_studio_target_refs(
                linked_oids,
                bridge=bridge,
                instance_refs=irefs,
                expected_studio_id=locked_sid,
                expected_project_id=expected_project_id,
            )
            if not guard.get("ok"):
                return {
                    "ok": False,
                    "studioApplied": False,
                    "status": "blocked_cross_project",
                    "error": guard.get("message") or guard.get("error"),
                    "errorCode": guard.get("error"),
                    "expectedStudioId": guard.get("expectedStudioId"),
                    "liveStudioId": guard.get("liveStudioId"),
                    "vfxId": vfx_id,
                    "draftId": draft_id,
                    "socketName": socket_name,
                    "scope": "instance_only" if is_single_scope else "draft_all",
                    "targetObjectIds": linked_oids,
                    "syncedMapObjectIds": [],
                    "plannedMapObjectIds": [],
                    "skippedInactiveObjectIds": skipped_inactive,
                    "completedObjectIds": [],
                    "remainingObjectIds": linked_oids,
                    "recovery": _make_recovery(
                        stage="validate_target",
                        preserved="草稿挂点与另一个工程均未改动",
                        not_done=linked_oids,
                        next_actions=["切回原 Studio 工程后再挂载特效", "或仅在本地草稿预览"],
                    ),
                }
            locked_sid = str(guard["expectedStudioId"])

        # Only mutate the shared draft socket when explicitly scoped to draft_all / requested
        if should_sync_draft and draft is not None:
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

        synced_oids: List[str] = []
        planned_oids: List[str] = []
        batch_res: Dict[str, Any] = {"ok": True, "studioApplied": False, "results": []}
        if propagate_to_map and linked_oids:
            targets = [{"objectId": oid, "socketName": socket_name} for oid in linked_oids]
            batch_res = await vfx_wb.batch_attach_vfx(
                vfx_id,
                targets,
                studio=bridge,
                library=map_editor.library,
                expected_studio_id=locked_sid,
                expected_project_id=expected_project_id,
                instance_refs=irefs,
            )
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
        if draft_id and draft_id not in flow["links"]["draftIds"]:
            flow["links"]["draftIds"].append(draft_id)
        flow["history"].append({
            "action": "attach_vfx_sync",
            "vfxId": vfx_id,
            "draftId": draft_id,
            "socketName": socket_name,
            "scope": "instance_only" if is_single_scope else "draft_all",
            "syncedMapObjects": synced_oids,
            "plannedMapObjects": planned_oids,
            "skippedInactiveObjects": skipped_inactive,
            "studioApplied": bool(batch_res.get("studioApplied", False)),
            "at": _now_iso(),
        })
        flow["updatedAt"] = _now_iso()
        self._save()

        out: Dict[str, Any] = {
            "ok": bool(batch_res.get("ok", True)),
            "studioApplied": bool(batch_res.get("studioApplied", False)),
            "vfxId": vfx_id,
            "draftId": draft_id,
            "socketName": socket_name,
            "scope": "instance_only" if is_single_scope else "draft_all",
            "draftSocketUpdated": should_sync_draft,
            "syncedMapObjectIds": synced_oids,
            "plannedMapObjectIds": planned_oids,
            "skippedInactiveObjectIds": skipped_inactive,
            "completedObjectIds": list(batch_res.get("completedObjectIds") or synced_oids),
            "remainingObjectIds": list(batch_res.get("remainingObjectIds") or []),
            "batchResult": batch_res,
            "flowId": flow["flowId"],
            "envelope": build_operation_envelope(
                project_id=str(expected_project_id or ""),
                engine_session_id=str(locked_sid or expected_studio_id or ""),
                target_ids=linked_oids,
                base_revision=str((draft or {}).get("versionId") or ""),
                operation_id=f"op_vfx_{uuid.uuid4().hex[:8]}",
                generation=1,
            ),
        }
        if not out["ok"]:
            if batch_res.get("error"):
                out["error"] = batch_res["error"]
                out["errorCode"] = batch_res.get("errorCode")
            out["recovery"] = _make_recovery(
                stage="batch_attach_vfx",
                preserved=(
                    f"已完成 {len(synced_oids)} 个实例挂载；其余未执行"
                    if synced_oids
                    else "未写入其他工程"
                ),
                completed_object_ids=synced_oids,
                not_done=list(out["remainingObjectIds"]),
                next_actions=["返回原 Studio 工程核对已完成项后继续"],
            )
        return out

    async def inspect_instance_spatial(
        self,
        *,
        bridge: Any = None,
        target_object_ids: Optional[List[str]] = None,
        project_id: str = "",
    ) -> Dict[str, Any]:
        """Query live Studio spatial geometry, doorways, parts, sockets & lights (EN-C04 / MP-C08)."""
        from .map_editor import build_inspect_instance_spatial_luau, editable_studio_id

        self._reload_if_changed()
        req_ids = [str(x).strip() for x in (target_object_ids or []) if str(x).strip()]
        if bridge is None:
            return {
                "ok": False,
                "error": "studio_disconnected",
                "objects": {},
                "checkedObjectIds": req_ids,
            }
        try:
            studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.05)
            live_sid = editable_studio_id(studios)
            if not live_sid:
                return {
                    "ok": False,
                    "error": "no_editable_studio",
                    "objects": {},
                    "checkedObjectIds": req_ids,
                }
            rb = await bridge.execute_luau(
                build_inspect_instance_spatial_luau(req_ids),
                studio_id=live_sid,
                timeout=10.0,
            )
        except Exception as exc:
            return {
                "ok": False,
                "error": f"spatial_inspect_failed: {type(exc).__name__}: {exc}",
                "objects": {},
                "checkedObjectIds": req_ids,
            }
        objs = rb.get("objects") if isinstance(rb, dict) and rb.get("ok") else None
        if objs == []:
            objs = {}
        if not isinstance(objs, dict):
            return {
                "ok": False,
                "error": "spatial_inspect_invalid_readback",
                "objects": {},
                "checkedObjectIds": req_ids,
            }
        irefs = self._state.get("instanceRefs") or {}
        linked_meta = {
            oid: copy.deepcopy(irefs[oid])
            for oid in objs
            if isinstance(irefs.get(oid), dict)
        }
        return {
            "ok": True,
            "studioId": live_sid,
            "projectId": str(project_id or ""),
            "objectCount": len(objs),
            "objects": objs,
            "instanceRefs": linked_meta,
            "envelope": build_operation_envelope(
                project_id=str(project_id or ""),
                engine_session_id=live_sid,
                target_ids=sorted(objs.keys()),
                operation_id=f"op_sp_{uuid.uuid4().hex[:8]}",
            ),
        }

    async def verify_instance_constraints(
        self,
        *,
        bridge: Any = None,
        target_object_id: str = "",
        constraints: Optional[Dict[str, Any]] = None,
        baseline_objects: Optional[Dict[str, Dict[str, Any]]] = None,
        other_object_ids: Optional[List[str]] = None,
        project_id: str = "",
    ) -> Dict[str, Any]:
        """Deterministically verify doorway lighting, exact revert colors, and untouched constraints against live Studio."""
        tid = str(target_object_id or "").strip()
        if not tid:
            return {"ok": False, "passed": False, "error": "missing_target_object_id", "defects": ["missing_target_object_id"]}
        probe_ids = list(dict.fromkeys([tid, *(str(x).strip() for x in (other_object_ids or []) if str(x).strip())]))
        insp = await self.inspect_instance_spatial(bridge=bridge, target_object_ids=probe_ids, project_id=project_id)
        if not insp.get("ok"):
            return {
                "ok": False,
                "passed": False,
                "error": insp.get("error") or "spatial_inspect_failed",
                "defects": [str(insp.get("error") or "spatial_inspect_failed")],
            }
        live_objs = insp.get("objects") or {}
        live_target = live_objs.get(tid)
        if not isinstance(live_target, dict):
            return {
                "ok": False,
                "passed": False,
                "error": f"target_not_found_in_studio:{tid}",
                "defects": [f"target_not_found_in_studio:{tid}"],
            }
        base_map = baseline_objects if isinstance(baseline_objects, dict) else {}
        verdict = evaluate_instance_intent_constraints(
            live_target,
            constraints or {},
            baseline_obj=base_map.get(tid),
            other_objects=live_objs,
            baseline_other_objects=base_map,
        )
        verdict["studioId"] = insp.get("studioId") or ""
        verdict["targetObjectId"] = tid
        verdict["liveObject"] = live_target
        return verdict

    def get_instance_edit_history(
        self,
        *,
        object_id: str = "",
        asset_wb: Any = None,
        limit: int = 20,
    ) -> Dict[str, Any]:
        """Return exact persisted before/after property history so reverts never guess original values (EN-C02 / IN-C04)."""
        self._reload_if_changed()
        if asset_wb is not None and hasattr(asset_wb, "reload_state"):
            asset_wb.reload_state()
        oid = str(object_id or "").strip()
        entries: List[Dict[str, Any]] = []
        if asset_wb is not None:
            for rec in (asset_wb._state.get("replacements") or []):
                if not isinstance(rec, dict):
                    continue
                rec_oids = set(rec.get("targetObjectIds") or [])
                if rec.get("targetObjectId"):
                    rec_oids.add(str(rec.get("targetObjectId")))
                if oid and oid not in rec_oids:
                    continue
                prev_parts = {
                    str(p.get("name")): p
                    for p in ((rec.get("previous") or {}).get("parts") or [])
                    if isinstance(p, dict) and p.get("name")
                }
                after_parts = {
                    str(p.get("name")): p
                    for p in ((rec.get("after") or {}).get("parts") or [])
                    if isinstance(p, dict) and p.get("name")
                }
                part_diffs: List[Dict[str, Any]] = []
                for mp in ((rec.get("diff") or {}).get("modifiedParts") or []):
                    if not isinstance(mp, dict):
                        continue
                    pname = str(mp.get("name") or "")
                    flds = list(mp.get("fields") or [])
                    before_vals = {fk: (prev_parts.get(pname) or {}).get(fk) for fk in flds}
                    after_vals = {fk: (after_parts.get(pname) or {}).get(fk) for fk in flds}
                    part_diffs.append({"part": pname, "fields": flds, "before": before_vals, "after": after_vals})
                entries.append({
                    "source": "asset_workbench",
                    "replacementId": str(rec.get("replacementId") or ""),
                    "targetObjectId": str(rec.get("targetObjectId") or ""),
                    "targetPath": str(rec.get("targetPath") or ""),
                    "mode": str(rec.get("mode") or rec.get("kind") or ""),
                    "rolledBack": bool(rec.get("rolledBack", False)),
                    "createdAt": str(rec.get("createdAt") or ""),
                    "partDiffs": part_diffs,
                    "hasExactBefore": bool(prev_parts),
                })
        for raw_rec in (self._state.get("rawEditHistory") or []):
            if not isinstance(raw_rec, dict):
                continue
            if oid and str(raw_rec.get("targetObjectId") or "") != oid:
                continue
            entries.append(copy.deepcopy(raw_rec))
        entries = list(reversed(entries[-max(1, int(limit or 20)):]))
        return {
            "ok": True,
            "objectId": oid,
            "count": len(entries),
            "hasExactHistory": any(bool(e.get("hasExactBefore")) for e in entries),
            "entries": entries,
        }

    def record_raw_edit_history(
        self,
        *,
        target_object_id: str = "",
        target_path: str = "",
        before: Optional[Dict[str, Any]] = None,
        after: Optional[Dict[str, Any]] = None,
        summary: str = "",
    ) -> Dict[str, Any]:
        """Persist structured before/after facts captured from a raw Luau edit."""
        self._reload_if_changed()
        rec = {
            "source": "raw_luau",
            "entryId": f"raw_{uuid.uuid4().hex[:8]}",
            "targetObjectId": str(target_object_id or ""),
            "targetPath": str(target_path or ""),
            "before": copy.deepcopy(before or {}),
            "after": copy.deepcopy(after or {}),
            "hasExactBefore": bool(before),
            "summary": str(summary or ""),
            "createdAt": _now_iso(),
        }
        hist = self._state.setdefault("rawEditHistory", [])
        hist.append(rec)
        if len(hist) > 100:
            self._state["rawEditHistory"] = hist[-100:]
        self._save()
        return {"ok": True, "entry": rec}


def _parse_hex_rgb(hex_str: str) -> Optional[Tuple[int, int, int]]:
    s = str(hex_str or "").strip().lower()
    if len(s) == 7 and s.startswith("#"):
        try:
            return (int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16))
        except ValueError:
            return None
    return None


def _dist3(a: Any, b: Any) -> Optional[float]:
    if not (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == 3 and len(b) == 3):
        return None
    try:
        dx = float(a[0]) - float(b[0])
        dy = float(a[1]) - float(b[1])
        dz = float(a[2]) - float(b[2])
        return math.sqrt(dx * dx + dy * dy + dz * dz)
    except (TypeError, ValueError):
        return None


def evaluate_instance_intent_constraints(
    live_obj: Dict[str, Any],
    constraints: Dict[str, Any],
    *,
    baseline_obj: Optional[Dict[str, Any]] = None,
    other_objects: Optional[Dict[str, Dict[str, Any]]] = None,
    baseline_other_objects: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Deterministic geometry & exact-property verifier for J05 / TR-C04 / MP-C08 / EN-C02 / FX-C03.

    Rejects:
    - Lantern lights placed far from the doorway (e.g. -18 X world_position_before_parent bug)
    - Duplicate or missing lights, back-wall lights, or local offset drift after move/90-deg rotation
    - Approximate hex colors when exact revert is required (#96c8ff != #93c5fd)
    - Any unintended modification to preserved parts or untouched sibling objects
    """
    checks: List[Dict[str, Any]] = []
    defects: List[str] = []

    live_parts = {
        str(p.get("name")): p
        for p in (live_obj.get("parts") or [])
        if isinstance(p, dict) and p.get("name")
    }
    base_parts = {
        str(p.get("name")): p
        for p in ((baseline_obj or {}).get("parts") or [])
        if isinstance(p, dict) and p.get("name")
    }

    # 1. Exact part colors (zero tolerance for explicit revert / hard constraints)
    exact_colors = constraints.get("exactPartColors")
    if isinstance(exact_colors, dict):
        for pname, exp_hex in exact_colors.items():
            p = live_parts.get(str(pname))
            if not p:
                defects.append(f"exact_part_missing:{pname}")
                checks.append({"kind": "exact_color", "part": pname, "passed": False, "reason": "part_missing"})
                continue
            actual_hex = str(p.get("color") or "").strip().lower()
            want_hex = str(exp_hex or "").strip().lower()
            ok = bool(want_hex) and actual_hex == want_hex
            rec: Dict[str, Any] = {
                "kind": "exact_color",
                "part": pname,
                "expected": want_hex,
                "actual": actual_hex,
                "passed": ok,
            }
            if not ok:
                a_rgb = _parse_hex_rgb(actual_hex)
                w_rgb = _parse_hex_rgb(want_hex)
                if a_rgb and w_rgb:
                    rec["channelDelta"] = [abs(a_rgb[i] - w_rgb[i]) for i in range(3)]
                defects.append(f"exact_color_mismatch:{pname}:expected={want_hex}:actual={actual_hex}")
            checks.append(rec)

    # 2. Approximate part colors (explicitly opted-in for natural-language aesthetic colors only)
    approx_colors = constraints.get("approximatePartColors")
    if isinstance(approx_colors, dict):
        for pname, spec in approx_colors.items():
            p = live_parts.get(str(pname))
            if not p:
                defects.append(f"approx_part_missing:{pname}")
                checks.append({"kind": "approx_color", "part": pname, "passed": False, "reason": "part_missing"})
                continue
            want_hex = str(spec.get("target") if isinstance(spec, dict) else spec).strip().lower()
            max_delta = int(spec.get("maxChannelDelta", 35)) if isinstance(spec, dict) else 35
            actual_hex = str(p.get("color") or "").strip().lower()
            a_rgb = _parse_hex_rgb(actual_hex)
            w_rgb = _parse_hex_rgb(want_hex)
            if not (a_rgb and w_rgb):
                ok = actual_hex == want_hex
                deltas = None
            else:
                deltas = [abs(a_rgb[i] - w_rgb[i]) for i in range(3)]
                ok = max(deltas) <= max_delta
            checks.append({
                "kind": "approx_color",
                "part": pname,
                "expected": want_hex,
                "actual": actual_hex,
                "maxChannelDelta": max_delta,
                "channelDelta": deltas,
                "passed": ok,
            })
            if not ok:
                defects.append(f"approx_color_mismatch:{pname}:expected={want_hex}:actual={actual_hex}")

    # 3. Preserved parts (compared strictly against baseline_obj)
    preserved = constraints.get("preservedParts")
    if isinstance(preserved, list) and base_parts:
        for pname in preserved:
            lp = live_parts.get(str(pname))
            bp = base_parts.get(str(pname))
            if not lp or not bp:
                defects.append(f"preserved_part_missing:{pname}")
                checks.append({"kind": "preserved_part", "part": pname, "passed": False, "reason": "part_missing"})
                continue
            color_ok = str(lp.get("color") or "").lower() == str(bp.get("color") or "").lower()
            size_d = _dist3(lp.get("size"), bp.get("size"))
            size_ok = size_d is None or size_d <= 0.05
            ok = color_ok and size_ok
            checks.append({
                "kind": "preserved_part",
                "part": pname,
                "passed": ok,
                "expectedColor": bp.get("color"),
                "actualColor": lp.get("color"),
                "sizeDelta": size_d,
            })
            if not ok:
                defects.append(f"preserved_part_changed:{pname}")

    # 4. Doorway light placement geometry check (MP-C08 / TR-C04 / FX-C03)
    door_cfg = constraints.get("doorwayLight")
    if isinstance(door_cfg, dict):
        lights = [l for l in (live_obj.get("lights") or []) if isinstance(l, dict)]
        doorways = [d for d in (live_obj.get("doorways") or []) if isinstance(d, dict)]
        exp_count = door_cfg.get("expectedLightCount")
        if exp_count is not None:
            cnt_ok = len(lights) == int(exp_count)
            checks.append({"kind": "light_count", "expected": int(exp_count), "actual": len(lights), "passed": cnt_ok})
            if not cnt_ok:
                defects.append(f"light_count_mismatch:expected={int(exp_count)}:actual={len(lights)}")
        target_door = None
        door_name = str(door_cfg.get("doorPartName") or "").strip()
        if door_name:
            target_door = next((d for d in doorways if str(d.get("name")) == door_name), None)
        elif doorways:
            target_door = doorways[0]
        max_dist = float(door_cfg.get("maxDistanceToDoor", 6.0))
        req_front = bool(door_cfg.get("requireFrontSide", True))
        req_inside = bool(door_cfg.get("requireParentedInsideTarget", True))
        exp_local = door_cfg.get("expectedLocalPos")
        local_tol = float(door_cfg.get("localPosTolerance", 0.25))
        if not lights and (exp_count is None or int(exp_count) > 0):
            defects.append("doorway_light_missing")
            checks.append({"kind": "doorway_light", "passed": False, "reason": "no_light_found"})
        for idx, lt in enumerate(lights):
            if req_inside and not lt.get("attachedInsideTarget", False):
                defects.append(f"light_not_parented_inside_target:{lt.get('name', idx)}")
                checks.append({"kind": "light_parenting", "light": lt.get("name"), "passed": False})
            wpos = lt.get("worldPos")
            lpos = lt.get("localPos")
            if target_door is not None and isinstance(wpos, list) and len(wpos) == 3:
                d_door = _dist3(wpos, target_door.get("worldPos"))
                dist_ok = d_door is not None and d_door <= max_dist
                checks.append({
                    "kind": "doorway_distance",
                    "light": lt.get("name"),
                    "door": target_door.get("name"),
                    "distance": round(d_door, 3) if d_door is not None else None,
                    "maxDistance": max_dist,
                    "passed": dist_ok,
                })
                if not dist_ok:
                    defects.append(
                        f"light_too_far_from_doorway:{lt.get('name')}:dist={round(d_door, 2) if d_door is not None else 'unknown'}>max={max_dist}"
                    )
                if req_front and isinstance(target_door.get("outwardNormal"), list) and len(target_door["outwardNormal"]) == 3:
                    dw = target_door.get("worldPos") or [0, 0, 0]
                    on = target_door["outwardNormal"]
                    dot = (
                        (float(wpos[0]) - float(dw[0])) * float(on[0])
                        + (float(wpos[2]) - float(dw[2])) * float(on[2])
                    )
                    front_ok = dot >= -0.35
                    checks.append({
                        "kind": "doorway_front_side",
                        "light": lt.get("name"),
                        "outwardDot": round(dot, 3),
                        "passed": front_ok,
                    })
                    if not front_ok:
                        defects.append(f"light_behind_doorway:{lt.get('name')}:outwardDot={round(dot, 3)}")
            if isinstance(exp_local, (list, tuple)) and len(exp_local) == 3 and isinstance(lpos, list) and len(lpos) == 3:
                ld = _dist3(lpos, exp_local)
                loc_ok = ld is not None and ld <= local_tol
                checks.append({
                    "kind": "light_local_invariance",
                    "light": lt.get("name"),
                    "expectedLocalPos": list(exp_local),
                    "actualLocalPos": lpos,
                    "delta": round(ld, 4) if ld is not None else None,
                    "tolerance": local_tol,
                    "passed": loc_ok,
                })
                if not loc_ok:
                    defects.append(f"light_local_drift:{lt.get('name')}:delta={round(ld, 3) if ld is not None else 'unknown'}")

    # 5. Untouched sibling objects (e.g. House B)
    untouched = constraints.get("untouchedObjectIds")
    if isinstance(untouched, list) and isinstance(other_objects, dict) and isinstance(baseline_other_objects, dict):
        for oid in untouched:
            lo = other_objects.get(str(oid))
            bo = baseline_other_objects.get(str(oid))
            if not isinstance(lo, dict) or not isinstance(bo, dict):
                defects.append(f"untouched_object_missing:{oid}")
                checks.append({"kind": "untouched_object", "objectId": oid, "passed": False, "reason": "missing"})
                continue
            lo_parts = {str(p.get("name")): p for p in (lo.get("parts") or []) if isinstance(p, dict)}
            bo_parts = {str(p.get("name")): p for p in (bo.get("parts") or []) if isinstance(p, dict)}
            part_diffs = [
                pn for pn, bp in bo_parts.items()
                if pn not in lo_parts or str(lo_parts[pn].get("color") or "").lower() != str(bp.get("color") or "").lower()
            ]
            lights_ok = len(lo.get("lights") or []) == len(bo.get("lights") or [])
            piv_d = _dist3(lo.get("pivot"), bo.get("pivot"))
            piv_ok = piv_d is None or piv_d <= 0.05
            ok = (len(part_diffs) == 0) and lights_ok and piv_ok
            checks.append({
                "kind": "untouched_object",
                "objectId": oid,
                "partDiffs": part_diffs,
                "lightsOk": lights_ok,
                "pivotDelta": piv_d,
                "passed": ok,
            })
            if not ok:
                defects.append(f"untouched_object_modified:{oid}")

    passed = len(defects) == 0
    return {
        "ok": True,
        "passed": passed,
        "checkCount": len(checks),
        "checks": checks,
        "defects": defects,
        "summary": "all_constraints_verified" if passed else f"failed_{len(defects)}_constraints",
    }


def build_operation_envelope(
    *,
    project_id: str = "",
    engine_session_id: str = "",
    target_ids: Optional[List[str]] = None,
    base_revision: str = "",
    plan_id: str = "",
    operation_id: str = "",
    generation: int = 1,
) -> Dict[str, Any]:
    """Unified lightweight operation envelope shared across UI / Agent / Voice / MCP."""
    return {
        "projectId": str(project_id or ""),
        "engineSessionId": str(engine_session_id or ""),
        "targetIds": [str(x) for x in (target_ids or []) if str(x)],
        "baseRevision": str(base_revision or ""),
        "planId": str(plan_id or ""),
        "operationId": str(operation_id or f"op_{uuid.uuid4().hex[:10]}"),
        "generation": int(generation or 1),
    }


def link_placed_map_objects(
    creation_flow: "CreationFlowManager",
    map_editor: Any,
    result: Dict[str, Any],
    *,
    project_id: str = "",
) -> int:
    """Shared helper linking placed/scattered map objects back to their source draft, version & studio identity."""
    if not isinstance(result, dict) or not result.get("ok"):
        return 0
    creation_flow._reload_if_changed()
    batch = result.get("batch") or {}
    bound_studio_id = str(batch.get("studioId") or result.get("studioId") or "")
    bound_place_file = str(batch.get("placeFile") or result.get("placeFile") or "")
    batch_meta = batch.get("meta") or {}
    bound_project_id = str(project_id or batch_meta.get("projectId") or "")
    plan_versions = batch_meta.get("assetVersions") if isinstance(batch_meta.get("assetVersions"), dict) else {}
    linked_count = 0
    now_s = _now_iso()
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
            av_id = str(
                obj.get("assetVersionId")
                or plan_versions.get(aid)
                or lib_asset.get("assetVersionId")
                or lib_asset.get("versionId")
                or f"av_{aid}_v1"
            )
            draft_ver = str(lib_asset.get("draftVersionId") or "")
            d_list = creation_flow._state.setdefault("draftToMapObjects", {}).setdefault(draft_id, [])
            if oid not in d_list:
                d_list.append(oid)
            creation_flow._state.setdefault("mapObjectToDraft", {})[oid] = draft_id
            creation_flow._state.setdefault("instanceRefs", {})[oid] = {
                "objectId": oid,
                "draftId": draft_id,
                "draftVersionId": draft_ver,
                "assetId": aid,
                "assetVersionId": av_id,
                "studioId": bound_studio_id,
                "placeFile": bound_place_file,
                "projectId": bound_project_id,
                "status": "active",
                "statusUpdatedAt": now_s,
            }
            linked_count += 1
    if linked_count:
        creation_flow._save()
    return linked_count


def link_map_placement_result(
    creation_flow: "CreationFlowManager",
    map_editor: Any,
    result: Dict[str, Any],
    *,
    project_id: str = "",
) -> int:
    """Shared 1-liner for place / place_preset / scatter_apply across HTTP & Agent."""
    return link_placed_map_objects(creation_flow, map_editor, result, project_id=project_id)
