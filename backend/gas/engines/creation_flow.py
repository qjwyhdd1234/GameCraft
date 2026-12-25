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
import re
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
        project_id: str = "",
    ) -> Dict[str, Any]:
        """Promote a standalone modeling draft into the shared Asset Library and place/scatter it on the map."""
        self._reload_if_changed()
        draft = asset_wb.get_draft(draft_id)
        if not draft:
            return {"ok": False, "error": f"draft not found: {draft_id}"}
        req_pid = str(project_id or "").strip()
        if req_pid:
            draft_pid = str(draft.get("projectId") or "").strip()
            is_shared = bool(draft.get("shared") or draft.get("isShared") or draft_pid == "shared")
            if draft_pid != req_pid and not is_shared:
                return {
                    "ok": False,
                    "error": "wrong_project",
                    "status": "wrong_project",
                    "draftId": draft_id,
                    "draftProjectId": draft_pid,
                    "activeProjectId": req_pid,
                    "message": "草稿不属于当前工程，已拒绝跨工程入场。",
                }

        current_draft_ver = str(draft.get("versionId") or "").strip()
        expected_draft_ver = str(draft_version_id or "").strip()
        is_historical_version = False
        effective_draft = draft
        effective_draft_ver = current_draft_ver
        if expected_draft_ver and current_draft_ver and expected_draft_ver != current_draft_ver:
            hist = None
            get_ver = getattr(asset_wb, "get_draft_version", None)
            if callable(get_ver):
                cand = get_ver(draft_id, expected_draft_ver)
                if isinstance(cand, dict) and cand.get("ok"):
                    hist = cand
            if hist is None:
                for ver in draft.get("versions") or []:
                    if isinstance(ver, dict) and str(ver.get("versionId") or "").strip() == expected_draft_ver:
                        st = copy.deepcopy(ver.get("state") or {})
                        hist = {
                            "ok": True,
                            "draftId": draft_id,
                            "versionId": expected_draft_ver,
                            "name": st.get("name") or draft.get("name"),
                            "parts": st.get("parts") or [],
                            "version": {"state": st},
                        }
                        break
            if hist is None:
                return {
                    "ok": False,
                    "error": "stale_draft_version",
                    "message": f"草稿版本不存在或已过期（提交 {expected_draft_ver}，当前 {current_draft_ver}），请刷新预览后再注册/投放。",
                    "draftId": draft_id,
                    "expectedDraftVersionId": expected_draft_ver,
                    "currentDraftVersionId": current_draft_ver,
                }
            # Read-only historical snapshot: never mutate/rollback active draft or overwrite current library asset.
            hist_state = copy.deepcopy(((hist.get("version") or {}).get("state")) or {})
            effective_draft = copy.deepcopy(draft)
            for k, val in hist_state.items():
                effective_draft[k] = val
            if hist.get("name"):
                effective_draft["name"] = hist["name"]
            if isinstance(hist.get("parts"), list):
                effective_draft["parts"] = copy.deepcopy(hist["parts"])
            effective_draft["versionId"] = expected_draft_ver
            effective_draft_ver = expected_draft_ver
            is_historical_version = True

        asset_id = f"wb_{draft_id}__{effective_draft_ver}" if is_historical_version else f"wb_{draft_id}"
        merged_recipe = copy.deepcopy(recipe or effective_draft.get("treeRecipe") or {})
        effective_seed = int(merged_recipe.get("seed", seed)) if isinstance(merged_recipe, dict) else int(seed)
        asset_record = {
            "id": asset_id,
            "assetId": asset_id,
            "name": effective_draft.get("name") or draft_id,
            "category": effective_draft.get("category") or "props",
            "source": "asset_workbench",
            "draftId": draft_id,
            "draftVersionId": effective_draft_ver,
            "versionId": effective_draft_ver,
            "isHistoricalVersion": is_historical_version,
            "proceduralType": effective_draft.get("proceduralType") or "",
            "dimensions": copy.deepcopy(effective_draft.get("dimensions") or [2.0, 2.0, 2.0]),
            "footprint": copy.deepcopy(effective_draft.get("dimensions") or [2.0, 2.0, 2.0]),
            "size": copy.deepcopy(effective_draft.get("dimensions") or [2.0, 2.0, 2.0]),
            "triangles": int((effective_draft.get("activeLod") or {}).get("actualPreviewTris") or (effective_draft.get("activeLod") or {}).get("estimatedTris") or effective_draft.get("triangles") or 200),
            "color": effective_draft.get("colorHex") or "#c8a97e",
            "colorHex": effective_draft.get("colorHex") or "#c8a97e",
            "originAnchor": effective_draft.get("originAnchor") or "bottom_center",
            "vfxSockets": copy.deepcopy(effective_draft.get("vfxSockets") or []),
            "parts": copy.deepcopy(effective_draft.get("parts") or []),
            "lodSummary": copy.deepcopy(effective_draft.get("lodSummary") or []),
            "tags": list(dict.fromkeys([*(effective_draft.get("tags") or []), "workbench", "promoted"] + (["historical_version"] if is_historical_version else []))),
            "recipe": merged_recipe,
            "treeRecipe": copy.deepcopy(effective_draft.get("treeRecipe")) if effective_draft.get("treeRecipe") else None,
            "seed": effective_seed,
        }
        registered = map_editor.library.register_asset(asset_record)
        reg_asset = (registered.get("asset") if isinstance(registered, dict) else None) or {}
        immutable_asset_ver = str(reg_asset.get("assetVersionId") or reg_asset.get("versionId") or f"av_{asset_id}_v1")
        if not is_historical_version:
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
                    project_id=req_pid,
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
                        "draftVersionId": effective_draft_ver,
                        "projectId": req_pid,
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
                    project_id=req_pid,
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
                    "draftVersionId": effective_draft_ver,
                    "projectId": req_pid,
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
        bound_project_id = str(
            (map_result.get("batch") or {}).get("projectId")
            or (map_result.get("batch") or {}).get("meta", {}).get("projectId")
            or req_pid
            or ""
        ).strip()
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
                "draftVersionId": effective_draft_ver,
                "assetId": asset_id,
                "assetVersionId": immutable_asset_ver,
                "studioId": bound_studio_id,
                "placeFile": bound_place_file,
                "projectId": bound_project_id,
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
            "draftVersionId": effective_draft_ver,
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
            "draftVersionId": effective_draft_ver,
            "assetId": asset_id,
            "assetVersionId": immutable_asset_ver,
            "registeredAsset": registered,
            "placedObjectIds": placed_ids,
            "mapResult": map_result,
            "flowId": flow["flowId"],
            "envelope": build_operation_envelope(
                project_id=bound_project_id,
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
        confirm_rebind: Any = False,
        expected_place_file: str = "",
        project_id: str = "",
        old_studio_id: str = "",
        target_object_ids: Optional[List[str]] = None,
        allow_unverified_basename: bool = False,
    ) -> Dict[str, Any]:
        """Explicitly & atomically rebind scoped instanceRefs, replacements & VFX mounts to a reopened Studio.

        Stages an immutable plan across ALL 3 managers, re-verifies the connected Studio has not
        changed/disconnected before committing, and rolls back in-memory + disk state on any error.
        """
        from .asset_vfx_workbench import _compare_place_identity

        if not isinstance(confirm_rebind, bool):
            return {
                "ok": False,
                "error": "invalid_confirm_rebind_type",
                "message": "confirmRebind 必须是 JSON 布尔值 true（拒绝字符串或数字）。",
            }
        if confirm_rebind is not True:
            return {
                "ok": False,
                "error": "rebind_confirmation_required",
                "message": "重绑需要显式传入 confirmRebind=True 确认是同一工程文件。",
            }
        if bridge is None:
            return {"ok": False, "error": "studio_unavailable", "message": "Studio 未连接。"}

        async def _probe_live_studio() -> tuple[str, str, str]:
            studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
            usable = [s for s in (studios or []) if isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable"]
            if len(usable) != 1:
                return "", "", "studio_unavailable"
            st = usable[0]
            mode = str(st.get("mode") or "")
            if mode and mode != "Edit":
                return "", "", "studio_not_edit_mode"
            return (
                str(st["id"]),
                str(st.get("file") or st.get("placeName") or st.get("name") or "").strip(),
                "",
            )

        live_sid, live_place, probe_err = await _probe_live_studio()
        if probe_err:
            return {
                "ok": False,
                "error": probe_err,
                "message": "请先连接唯一的 Edit 模式 Studio。",
            }
        exp_place = str(expected_place_file or "").strip()
        if exp_place:
            ok_exp, exp_err = _compare_place_identity(
                exp_place,
                live_place,
                allow_unverified_basename=allow_unverified_basename,
            )
            if not ok_exp:
                return {
                    "ok": False,
                    "error": exp_err,
                    "message": f"工程文件身份校验失败（{exp_err}：期望 {exp_place}，当前 {live_place}），已拒绝重绑。",
                    "expectedPlaceFile": exp_place,
                    "livePlaceFile": live_place,
                    "liveStudioId": live_sid,
                }

        # Stage immutable plan across all 3 managers BEFORE writing anything to disk
        self._reload_if_changed()
        if asset_wb is not None and hasattr(asset_wb, "reload_state"):
            asset_wb.reload_state()
        if vfx_wb is not None and hasattr(vfx_wb, "reload_state"):
            vfx_wb.reload_state()

        exp_pid = str(project_id or "").strip()
        filter_old = str(old_studio_id or "").strip()
        target_set = {str(x).strip() for x in (target_object_ids or []) if str(x).strip()}
        skipped: List[Dict[str, Any]] = []

        # 1. Stage CreationFlow instanceRefs plan
        ref_plan: List[tuple[str, str]] = []
        irefs = self._state.get("instanceRefs") or {}
        for oid, ref in irefs.items():
            if not isinstance(ref, dict) or ref.get("status") == "removed":
                continue
            if target_set and str(oid).strip() not in target_set:
                continue
            ref_sid = str(ref.get("studioId") or "").strip()
            if filter_old and ref_sid != filter_old:
                continue
            if ref_sid == live_sid:
                continue
            ref_pid = str(ref.get("projectId") or "").strip()
            if exp_pid and ref_pid and ref_pid != exp_pid:
                skipped.append({"kind": "instanceRef", "id": oid, "reason": "project_mismatch", "recordedProjectId": ref_pid})
                continue
            ref_place = str(ref.get("placeFile") or "").strip()
            if ref_place:
                ok_rp, rp_err = _compare_place_identity(
                    ref_place,
                    live_place,
                    allow_unverified_basename=allow_unverified_basename,
                )
                if not ok_rp:
                    skipped.append({
                        "kind": "instanceRef",
                        "id": oid,
                        "reason": rp_err,
                        "recordedPlaceFile": ref_place,
                        "livePlaceFile": live_place,
                    })
                    continue
            ref_plan.append((str(oid), ref_sid))

        # 2. Stage AssetWorkbench replacement records plan
        rep_plan: List[Dict[str, Any]] = []
        if asset_wb is not None and hasattr(asset_wb, "_plan_rebind_replacements"):
            rep_plan, rep_skipped = asset_wb._plan_rebind_replacements(
                live_sid=live_sid,
                live_place=live_place,
                project_id=exp_pid,
                old_studio_id=filter_old,
                target_object_ids=list(target_set) if target_set else None,
                allow_unverified_basename=allow_unverified_basename,
            )
            for item in rep_skipped:
                skipped.append({"kind": "replacement", **item})

        # 3. Stage VfxWorkbench mounts plan
        mount_plan: List[tuple[int, str, str]] = []
        if vfx_wb is not None and isinstance(getattr(vfx_wb, "_state", None), dict):
            for idx, mnt in enumerate(vfx_wb._state.get("mounts") or []):
                if not isinstance(mnt, dict) or mnt.get("mountStatus") == "detached" or mnt.get("detached"):
                    continue
                if target_set and str(mnt.get("targetObjectId") or "").strip() not in target_set:
                    continue
                msid = str(mnt.get("studioId") or "").strip()
                if filter_old and msid != filter_old:
                    continue
                if msid == live_sid:
                    continue
                mpid = str(mnt.get("projectId") or "").strip()
                if exp_pid and mpid and mpid != exp_pid:
                    skipped.append({"kind": "vfxMount", "id": mnt.get("mountId"), "reason": "project_mismatch", "recordedProjectId": mpid})
                    continue
                mplace = str(mnt.get("placeFile") or "").strip()
                if mplace:
                    ok_mp, mp_err = _compare_place_identity(
                        mplace,
                        live_place,
                        allow_unverified_basename=allow_unverified_basename,
                    )
                    if not ok_mp:
                        skipped.append({
                            "kind": "vfxMount",
                            "id": mnt.get("mountId"),
                            "reason": mp_err,
                            "recordedPlaceFile": mplace,
                            "livePlaceFile": live_place,
                        })
                        continue
                mount_plan.append((idx, msid, str(mnt.get("mountId") or "")))

        # Re-verify Studio is STILL connected and identical immediately BEFORE committing ANY state
        live_sid2, live_place2, probe_err2 = await _probe_live_studio()
        if probe_err2 or live_sid2 != live_sid or live_place2 != live_place:
            return {
                "ok": False,
                "error": probe_err2 or "studio_switched_during_rebind",
                "message": "提交重绑前检测到 Studio 断开或已切换，已中止且未修改任何持久化状态。",
                "expectedStudioId": live_sid,
                "liveStudioId": live_sid2,
                "expectedPlaceFile": live_place,
                "livePlaceFile": live_place2,
            }

        # Atomic commit with full rollback across all 3 managers on any write error
        now_s = _now_iso()
        cf_backup = copy.deepcopy(self._state)
        aw_backup = copy.deepcopy(asset_wb._state) if (asset_wb is not None and isinstance(getattr(asset_wb, "_state", None), dict)) else None
        vw_backup = copy.deepcopy(vfx_wb._state) if (vfx_wb is not None and isinstance(getattr(vfx_wb, "_state", None), dict)) else None
        cf_saved = False
        aw_saved = False
        vw_saved = False
        rebound_refs: List[str] = []
        rebound_reps: List[str] = []
        rebound_mounts: List[str] = []
        try:
            if ref_plan:
                for oid, old_s in ref_plan:
                    ref = self._state["instanceRefs"][oid]
                    if old_s:
                        prev_list = ref.setdefault("previousStudioIds", [])
                        if old_s not in prev_list:
                            prev_list.append(old_s)
                    ref["studioId"] = live_sid
                    if live_place:
                        ref["placeFile"] = live_place
                    ref["reboundAt"] = now_s
                    rebound_refs.append(oid)
                self._save()
                cf_saved = True

            if rep_plan and asset_wb is not None:
                reps = asset_wb._state.get("replacements") or []
                for item in rep_plan:
                    rec = reps[item["index"]]
                    old_s = item["oldStudioId"]
                    if old_s:
                        prev_list = rec.setdefault("previousStudioIds", [])
                        if old_s not in prev_list:
                            prev_list.append(old_s)
                    rec["studioId"] = item["newStudioId"]
                    if item["newPlaceFile"]:
                        rec["placeFile"] = item["newPlaceFile"]
                    rec["reboundAt"] = now_s
                    rebound_reps.append(item["replacementId"])
                asset_wb._save()
                aw_saved = True

            if mount_plan and vfx_wb is not None:
                mounts = vfx_wb._state.get("mounts") or []
                for idx, old_s, mid in mount_plan:
                    mnt = mounts[idx]
                    if old_s:
                        prev_list = mnt.setdefault("previousStudioIds", [])
                        if old_s not in prev_list:
                            prev_list.append(old_s)
                    mnt["studioId"] = live_sid
                    if live_place:
                        mnt["placeFile"] = live_place
                    mnt["reboundAt"] = now_s
                    rebound_mounts.append(mid)
                vfx_wb._save()
                vw_saved = True
        except Exception as exc:
            self._state = cf_backup
            if cf_saved:
                try:
                    self._save()
                except Exception:
                    pass
            if aw_backup is not None and asset_wb is not None:
                asset_wb._state = aw_backup
                if aw_saved:
                    try:
                        asset_wb._save()
                    except Exception:
                        pass
            if vw_backup is not None and vfx_wb is not None:
                vfx_wb._state = vw_backup
                if vw_saved:
                    try:
                        vfx_wb._save()
                    except Exception:
                        pass
            return {
                "ok": False,
                "error": "rebind_commit_failed",
                "message": f"重绑提交失败并已回滚：{type(exc).__name__}: {exc}",
            }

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
        confirm_rebind: Any = False,
        expected_place_file: str = "",
        vfx_wb: Any = None,
    ) -> Dict[str, Any]:
        """Safely undo an instance edit via 3-way field-level diff (preserves manual roof & Studio move)."""
        from .asset_vfx_workbench import _make_recovery, validate_studio_target_refs

        self._reload_if_changed()
        oid = str(object_id or "").strip()
        irefs = self._state.get("instanceRefs") or {}
        if not isinstance(confirm_rebind, bool):
            return {
                "ok": False,
                "error": "invalid_confirm_rebind_type",
                "message": "confirmRebind 必须是 JSON 布尔值 true（拒绝字符串或数字）。",
                "targetObjectId": oid,
            }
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
                target_object_ids=[oid] if oid else None,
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
            entry = copy.deepcopy(raw_rec)
            # Ensure uniform partDiffs schema even on legacy raw_luau entries
            if not isinstance(entry.get("partDiffs"), list):
                synthesized: List[Dict[str, Any]] = []
                b_map = entry.get("before") if isinstance(entry.get("before"), dict) else {}
                a_map = entry.get("after") if isinstance(entry.get("after"), dict) else {}
                for pname in sorted(set(b_map) | set(a_map)):
                    bv = b_map.get(pname)
                    av = a_map.get(pname)
                    if bv != av:
                        if isinstance(bv, dict) and isinstance(av, dict):
                            flds = sorted(k for k in (set(bv) | set(av)) if bv.get(k) != av.get(k))
                            if flds:
                                synthesized.append({
                                    "part": str(pname),
                                    "fields": flds,
                                    "before": {k: bv.get(k) for k in flds},
                                    "after": {k: av.get(k) for k in flds},
                                })
                        else:
                            synthesized.append({
                                "part": str(pname),
                                "fields": ["value"],
                                "before": {"value": bv},
                                "after": {"value": av},
                            })
                entry["partDiffs"] = synthesized
            entries.append(entry)
        entries = list(reversed(entries[-max(1, int(limit or 20)):]))
        return {
            "ok": True,
            "objectId": oid,
            "count": len(entries),
            "hasExactHistory": any(bool(e.get("hasExactBefore")) for e in entries),
            "entries": entries,
        }

    def record_raw_spatial_diff(self, diff: Dict[str, Any]) -> Dict[str, Any]:
        """Persist per-object exact before/after partDiffs from a raw Luau spatial diff."""
        if not isinstance(diff, dict) or not diff.get("hasAnyChange"):
            return {"ok": True, "recorded": 0, "entryIds": []}
        self._reload_if_changed()
        hist = self._state.setdefault("rawEditHistory", [])
        entry_ids: List[str] = []
        now_s = _now_iso()
        mod_objs = diff.get("modifiedObjects") if isinstance(diff.get("modifiedObjects"), dict) else {}
        for oid, info in mod_objs.items():
            if not isinstance(info, dict):
                continue
            mod_parts = list(info.get("modifiedParts") or [])
            if not mod_parts and not info.get("addedLights") and not info.get("removedLights") and not info.get("addedParts") and not info.get("removedParts"):
                continue
            # Group field changes by part name into uniform partDiffs schema
            by_part: Dict[str, Dict[str, Any]] = {}
            before_map: Dict[str, Dict[str, Any]] = {}
            after_map: Dict[str, Dict[str, Any]] = {}
            for mp in mod_parts:
                if not isinstance(mp, dict):
                    continue
                pname = str(mp.get("name") or "")
                fld = str(mp.get("field") or "")
                if not pname or not fld:
                    continue
                slot = by_part.setdefault(pname, {"part": pname, "fields": [], "before": {}, "after": {}})
                if fld not in slot["fields"]:
                    slot["fields"].append(fld)
                slot["before"][fld] = copy.deepcopy(mp.get("before"))
                slot["after"][fld] = copy.deepcopy(mp.get("after"))
                before_map.setdefault(pname, {})[fld] = copy.deepcopy(mp.get("before"))
                after_map.setdefault(pname, {})[fld] = copy.deepcopy(mp.get("after"))
            eid = f"raw_{uuid.uuid4().hex[:8]}"
            rec = {
                "source": "raw_luau",
                "entryId": eid,
                "targetObjectId": str(oid),
                "targetPath": str(info.get("path") or ""),
                "objectName": str(info.get("name") or ""),
                "before": before_map,
                "after": after_map,
                "partDiffs": list(by_part.values()),
                "hasExactBefore": bool(before_map),
                "summary": str(diff.get("summary") or ""),
                "createdAt": now_s,
            }
            hist.append(rec)
            entry_ids.append(eid)
        if len(hist) > 100:
            self._state["rawEditHistory"] = hist[-100:]
        if entry_ids:
            self._save()
        return {"ok": True, "recorded": len(entry_ids), "entryIds": entry_ids}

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


def _light_key(lt: Dict[str, Any]) -> tuple:
    lp = lt.get("localPos")
    lp_t = tuple(round(float(x), 2) for x in lp) if isinstance(lp, (list, tuple)) and len(lp) == 3 else None
    return (
        str(lt.get("name") or ""),
        str(lt.get("color") or "").strip().lower(),
        round(float(lt["brightness"]), 2) if isinstance(lt.get("brightness"), (int, float)) else None,
        round(float(lt["range"]), 2) if isinstance(lt.get("range"), (int, float)) else None,
        bool(lt.get("enabled", True)),
        lp_t,
    )


def diff_spatial_snapshots(
    before_objs: Optional[Dict[str, Dict[str, Any]]],
    after_objs: Optional[Dict[str, Dict[str, Any]]],
) -> Dict[str, Any]:
    """Compare two inspect_instance_spatial object dicts deterministically by objectId.

    Safely groups duplicate part names, compares pivot, rotY, per-part fields
    (color/size/localPos/material/transparency), added/removed parts, and lights.
    """
    before = before_objs if isinstance(before_objs, dict) else {}
    after = after_objs if isinstance(after_objs, dict) else {}
    all_oids = sorted(set(before) | set(after))
    modified_objects: Dict[str, Dict[str, Any]] = {}
    untouched_ids: List[str] = []
    changed_part_count = 0
    changed_light_count = 0
    tracked_fields = ("color", "size", "localPos", "material", "transparency")

    for oid in all_oids:
        bo = before.get(oid)
        ao = after.get(oid)
        if not isinstance(bo, dict) or not isinstance(ao, dict):
            obj_name = str((ao or bo or {}).get("name") or oid)
            modified_objects[oid] = {
                "name": obj_name,
                "path": str((ao or bo or {}).get("path") or ""),
                "objectAdded": bo is None,
                "objectRemoved": ao is None,
                "pivotChanged": False,
                "rotYChanged": False,
                "modifiedParts": [],
                "addedParts": [],
                "removedParts": [],
                "addedLights": [],
                "removedLights": [],
            }
            continue

        obj_name = str(ao.get("name") or bo.get("name") or oid)
        piv_d = _dist3(ao.get("pivot"), bo.get("pivot"))
        pivot_changed = (bo.get("pivot") is not None or ao.get("pivot") is not None) and (piv_d is None or piv_d > 0.05)

        rot_changed = False
        if bo.get("rotY") is not None or ao.get("rotY") is not None:
            try:
                rd = abs(float(ao.get("rotY") or 0.0) - float(bo.get("rotY") or 0.0)) % 360.0
                rot_changed = min(rd, 360.0 - rd) > 0.5
            except (TypeError, ValueError):
                rot_changed = True

        b_grouped = _group_parts_by_name(bo)
        a_grouped = _group_parts_by_name(ao)
        mod_parts: List[Dict[str, Any]] = []
        added_parts: List[str] = []
        removed_parts: List[str] = []

        for pname in sorted(set(b_grouped) | set(a_grouped)):
            bp_list = b_grouped.get(pname) or []
            ap_list = a_grouped.get(pname) or []
            if len(ap_list) > len(bp_list):
                added_parts.extend([pname] * (len(ap_list) - len(bp_list)))
            elif len(bp_list) > len(ap_list):
                removed_parts.extend([pname] * (len(bp_list) - len(ap_list)))
            pair_n = min(len(bp_list), len(ap_list))
            for idx in range(pair_n):
                bp = bp_list[idx]
                ap = ap_list[idx]
                for fld in tracked_fields:
                    bv = bp.get(fld)
                    av = ap.get(fld)
                    differs = False
                    if fld in ("color", "material"):
                        if (bv is not None or av is not None) and str(bv or "").strip().lower() != str(av or "").strip().lower():
                            differs = True
                    elif fld in ("size", "localPos"):
                        if bv is not None or av is not None:
                            d = _dist3(bv, av)
                            differs = d is None or d > 0.05
                    elif fld == "transparency":
                        if bv is not None or av is not None:
                            try:
                                differs = abs(float(bv or 0.0) - float(av or 0.0)) > 0.02
                            except (TypeError, ValueError):
                                differs = True
                    if differs:
                        mod_parts.append({
                            "name": pname,
                            "field": fld,
                            "before": copy.deepcopy(bv),
                            "after": copy.deepcopy(av),
                        })

        b_lights = [l for l in (bo.get("lights") or []) if isinstance(l, dict)]
        a_lights = [l for l in (ao.get("lights") or []) if isinstance(l, dict)]
        b_lkeys = [_light_key(x) for x in b_lights]
        a_lkeys = [_light_key(x) for x in a_lights]
        added_lights = [str(l.get("name") or "") for l in a_lights if _light_key(l) not in b_lkeys]
        removed_lights = [str(l.get("name") or "") for l in b_lights if _light_key(l) not in a_lkeys]
        if not added_lights and not removed_lights and sorted(b_lkeys) != sorted(a_lkeys):
            added_lights = [str(l.get("name") or "") for l in a_lights]
            removed_lights = [str(l.get("name") or "") for l in b_lights]

        changed = bool(pivot_changed or rot_changed or mod_parts or added_parts or removed_parts or added_lights or removed_lights)
        if changed:
            changed_part_count += len(mod_parts) + len(added_parts) + len(removed_parts)
            changed_light_count += len(added_lights) + len(removed_lights)
            modified_objects[oid] = {
                "name": obj_name,
                "path": str(ao.get("path") or bo.get("path") or ""),
                "pivotChanged": pivot_changed,
                "rotYChanged": rot_changed,
                "modifiedParts": mod_parts,
                "addedParts": added_parts,
                "removedParts": removed_parts,
                "addedLights": added_lights,
                "removedLights": removed_lights,
            }
        else:
            untouched_ids.append(oid)

    has_change = len(modified_objects) > 0
    if not has_change:
        summary = "no_changes_detected"
    else:
        summary = (
            f"changed_objects={len(modified_objects)}"
            f",changed_parts={changed_part_count}"
            f",changed_lights={changed_light_count}"
        )
    return {
        "hasAnyChange": has_change,
        "changedObjectCount": len(modified_objects),
        "changedPartCount": changed_part_count,
        "changedLightCount": changed_light_count,
        "modifiedObjects": modified_objects,
        "untouchedObjectIds": untouched_ids,
        "summary": summary,
    }


_PRESERVE_VERB_RE = r"(?:别动|不要动|不动|保留|保持原样|不要改|别改)"


def check_preservation_violations(diff: Optional[Dict[str, Any]], user_text: str) -> List[Dict[str, Any]]:
    """Deterministically detect edits that violate explicit preservation clauses in user_text."""
    if not isinstance(diff, dict) or not diff.get("hasAnyChange"):
        return []
    txt = str(user_text or "").strip()
    if not txt:
        return []
    mod_objs = diff.get("modifiedObjects") if isinstance(diff.get("modifiedObjects"), dict) else {}
    if not mod_objs:
        return []

    violations: List[Dict[str, Any]] = []

    def _add_part_violations(constraint: str, part_re: re.Pattern[str]) -> None:
        for oid, info in mod_objs.items():
            oname = str(info.get("name") or oid)
            for mp in (info.get("modifiedParts") or []):
                pname = str(mp.get("name") or "")
                if part_re.search(pname):
                    violations.append({
                        "objectId": oid,
                        "objectName": oname,
                        "part": pname,
                        "field": mp.get("field"),
                        "before": mp.get("before"),
                        "after": mp.get("after"),
                        "constraint": constraint,
                        "message": (
                            f"preservation_violation[{constraint}]: `{oname}.{pname}` ({mp.get('field')}) "
                            f"changed from {mp.get('before')!r} to {mp.get('after')!r}; restore it to {mp.get('before')!r} immediately."
                        ),
                    })

    # Lower / bottom layer preservation (explicit clause OR "最上面(两层|一层|2层|1层)")
    if re.search(rf"(?:底层|最底层|下层|底部)[^。；\n]{{0,10}}{_PRESERVE_VERB_RE}", txt) or re.search(
        r"最上面(?:两层|一层|2层|1层)", txt
    ):
        _add_part_violations("preserve_lower_layer", re.compile(r"(?:lower|bottom|base)", re.IGNORECASE))

    # Trunk preservation
    if re.search(rf"树干[^。；\n]{{0,10}}{_PRESERVE_VERB_RE}", txt):
        _add_part_violations("preserve_trunk", re.compile(r"trunk", re.IGNORECASE))

    # Roof preservation
    if re.search(rf"屋顶[^。；\n]{{0,10}}{_PRESERVE_VERB_RE}", txt):
        _add_part_violations("preserve_roof", re.compile(r"roof", re.IGNORECASE))

    # Door preservation (exclude doorway light placement phrasing like "门口加灯")
    if re.search(rf"(?<!口)(?:门|木门|大门)[^。；\n]{{0,8}}{_PRESERVE_VERB_RE}", txt):
        _add_part_violations("preserve_door", re.compile(r"door", re.IGNORECASE))

    # Sibling object preservation
    preserve_sibling = bool(
        re.search(rf"(?:另一栋|另一棵|右边那栋|右边这棵|南边那栋|其余[^。；\n]{{0,6}})[^。；\n]{{0,4}}{_PRESERVE_VERB_RE}", txt)
    )
    single_left_target = bool(re.search(r"(?:左边那栋|左边这棵)", txt))
    if preserve_sibling:
        sibling_re = re.compile(r"(?:south|right|_b\b|_2\b|house_b|tree_2|maple_?tree_?2)", re.IGNORECASE)
        flagged_oids: set[str] = set()
        for oid, info in mod_objs.items():
            oname = str(info.get("name") or oid)
            if sibling_re.search(oname) or sibling_re.search(str(oid)):
                flagged_oids.add(oid)
                violations.append({
                    "objectId": oid,
                    "objectName": oname,
                    "part": "",
                    "field": "object",
                    "before": "untouched",
                    "after": "modified",
                    "constraint": "preserve_sibling",
                    "message": f"preservation_violation[preserve_sibling]: sibling object `{oname}` ({oid}) was modified despite explicit preserve request; restore it immediately.",
                })
        # Also flag when >1 object modified on a single left-target request
        if single_left_target and len(mod_objs) > 1 and not flagged_oids:
            for oid, info in list(mod_objs.items())[1:]:
                oname = str(info.get("name") or oid)
                violations.append({
                    "objectId": oid,
                    "objectName": oname,
                    "part": "",
                    "field": "object",
                    "before": "untouched",
                    "after": "modified",
                    "constraint": "preserve_sibling",
                    "message": f"preservation_violation[preserve_sibling]: unexpected extra object `{oname}` ({oid}) was modified on a single-target edit; restore it immediately.",
                })

    return violations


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


def _group_parts_by_name(obj: Optional[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for p in ((obj or {}).get("parts") or []):
        if isinstance(p, dict) and p.get("name"):
            grouped.setdefault(str(p.get("name")), []).append(p)
    return grouped


def _lights_signature_diff(live_lights: List[Dict[str, Any]], base_lights: List[Dict[str, Any]], ignored: set[str]) -> bool:
    if len(live_lights) != len(base_lights):
        return True
    if not live_lights:
        return False

    def _norm_light(lt: Dict[str, Any]) -> tuple:
        items: list[Any] = [str(lt.get("name") or "")]
        if "color" not in ignored:
            items.append(str(lt.get("color") or "").strip().lower())
        if "brightness" not in ignored:
            b = lt.get("brightness")
            items.append(round(float(b), 2) if isinstance(b, (int, float)) else None)
        if "range" not in ignored:
            r = lt.get("range")
            items.append(round(float(r), 2) if isinstance(r, (int, float)) else None)
        if "enabled" not in ignored:
            items.append(bool(lt.get("enabled", True)))
        if "localPos" not in ignored:
            lp = lt.get("localPos")
            items.append(tuple(round(float(x), 2) for x in lp) if isinstance(lp, (list, tuple)) and len(lp) == 3 else None)
        return tuple(items)

    return sorted(_norm_light(x) for x in live_lights) != sorted(_norm_light(x) for x in base_lights)


def _part_props_diff(lp: Dict[str, Any], bp: Dict[str, Any], ignored: set[str]) -> List[str]:
    diffs: List[str] = []
    if "color" not in ignored and str(lp.get("color") or "").strip().lower() != str(bp.get("color") or "").strip().lower():
        diffs.append("color")
    if "size" not in ignored:
        sd = _dist3(lp.get("size"), bp.get("size"))
        if (lp.get("size") is not None or bp.get("size") is not None) and (sd is None or sd > 0.05):
            diffs.append("size")
    if "localPos" not in ignored:
        pd = _dist3(lp.get("localPos"), bp.get("localPos"))
        if (lp.get("localPos") is not None or bp.get("localPos") is not None) and (pd is None or pd > 0.05):
            diffs.append("localPos")
    if "material" not in ignored and str(lp.get("material") or "").strip().lower() != str(bp.get("material") or "").strip().lower():
        diffs.append("material")
    if "transparency" not in ignored:
        lt_t = lp.get("transparency")
        bt_t = bp.get("transparency")
        if lt_t is not None or bt_t is not None:
            try:
                if abs(float(lt_t or 0.0) - float(bt_t or 0.0)) > 0.02:
                    diffs.append("transparency")
            except (TypeError, ValueError):
                diffs.append("transparency")
    return diffs


def evaluate_instance_intent_constraints(
    live_obj: Dict[str, Any],
    constraints: Dict[str, Any],
    *,
    baseline_obj: Optional[Dict[str, Any]] = None,
    other_objects: Optional[Dict[str, Dict[str, Any]]] = None,
    baseline_other_objects: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Deterministic geometry & exact-property verifier for J05 / TR-C04 / MP-C08 / EN-C02 / FX-C03.

    Returns explicit status: passed | failed | insufficient_evidence | target_missing | ambiguous.
    Never silently skips missing baselines, missing doorways, empty constraints, or duplicate part names.
    """
    checks: List[Dict[str, Any]] = []
    defects: List[str] = []
    missing_evidence: List[str] = []
    required_checks: List[str] = []
    performed_checks: List[str] = []
    ambiguous_found = False
    target_missing_found = False

    ignored_fields_list = [str(x).strip() for x in (constraints.get("ignoreFields") or []) if str(x).strip()] if isinstance(constraints, dict) else []
    ignored_set = set(ignored_fields_list)

    if not isinstance(constraints, dict):
        constraints = {}

    has_any_constraint = any(
        constraints.get(k)
        for k in ("exactPartColors", "approximatePartColors", "preservedParts", "doorwayLight", "untouchedObjectIds")
    )
    if not has_any_constraint:
        return {
            "ok": True,
            "passed": False,
            "status": "insufficient_evidence",
            "checkCount": 0,
            "checks": [],
            "defects": ["no_constraints_provided"],
            "requiredChecks": [],
            "performedChecks": [],
            "missingEvidence": ["constraints"],
            "ignoredFields": ignored_fields_list,
            "summary": "insufficient_evidence_no_constraints",
        }

    live_parts_grouped = _group_parts_by_name(live_obj)
    base_parts_grouped = _group_parts_by_name(baseline_obj)

    def _resolve_unique_part(grouped: Dict[str, List[Dict[str, Any]]], pname: str, ctx: str) -> tuple[Optional[Dict[str, Any]], str]:
        matches = grouped.get(str(pname)) or []
        if not matches:
            return None, "missing"
        if len(matches) > 1:
            return None, f"ambiguous_duplicate_part:{pname}"
        return matches[0], ""

    # 1. Exact part colors (zero tolerance for explicit revert / hard constraints)
    exact_colors = constraints.get("exactPartColors")
    if isinstance(exact_colors, dict) and exact_colors:
        required_checks.append("exactPartColors")
        for pname, exp_hex in exact_colors.items():
            p, err = _resolve_unique_part(live_parts_grouped, str(pname), "exact_color")
            if err.startswith("ambiguous_duplicate_part:"):
                ambiguous_found = True
                defects.append(err)
                checks.append({"kind": "exact_color", "part": pname, "passed": False, "reason": "ambiguous_duplicate_part", "count": len(live_parts_grouped.get(str(pname)) or [])})
                continue
            if not p:
                target_missing_found = True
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
            performed_checks.append(f"exactPartColors:{pname}")

    # 2. Approximate part colors (explicitly opted-in for natural-language aesthetic colors only)
    approx_colors = constraints.get("approximatePartColors")
    if isinstance(approx_colors, dict) and approx_colors:
        required_checks.append("approximatePartColors")
        for pname, spec in approx_colors.items():
            p, err = _resolve_unique_part(live_parts_grouped, str(pname), "approx_color")
            if err.startswith("ambiguous_duplicate_part:"):
                ambiguous_found = True
                defects.append(err)
                checks.append({"kind": "approx_color", "part": pname, "passed": False, "reason": "ambiguous_duplicate_part"})
                continue
            if not p:
                target_missing_found = True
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
            performed_checks.append(f"approximatePartColors:{pname}")

    # 3. Preserved parts (STRICT: missing baseline_obj MUST return insufficient_evidence!)
    preserved = constraints.get("preservedParts")
    if isinstance(preserved, list) and preserved:
        required_checks.append("preservedParts")
        if not base_parts_grouped:
            missing_evidence.append("baseline_obj")
            defects.append("missing_baseline_for_preserved_parts")
            checks.append({"kind": "preserved_part", "passed": False, "reason": "missing_baseline"})
        else:
            for pname in preserved:
                lp, l_err = _resolve_unique_part(live_parts_grouped, str(pname), "preserved_part")
                bp, b_err = _resolve_unique_part(base_parts_grouped, str(pname), "preserved_part")
                if l_err.startswith("ambiguous_duplicate_part:") or b_err.startswith("ambiguous_duplicate_part:"):
                    ambiguous_found = True
                    defects.append(l_err or b_err)
                    checks.append({"kind": "preserved_part", "part": pname, "passed": False, "reason": "ambiguous_duplicate_part"})
                    continue
                if not bp:
                    missing_evidence.append(f"baseline_part:{pname}")
                    defects.append(f"preserved_baseline_part_missing:{pname}")
                    checks.append({"kind": "preserved_part", "part": pname, "passed": False, "reason": "baseline_part_missing"})
                    continue
                if not lp:
                    target_missing_found = True
                    defects.append(f"preserved_part_missing:{pname}")
                    checks.append({"kind": "preserved_part", "part": pname, "passed": False, "reason": "part_missing"})
                    continue
                prop_diffs = _part_props_diff(lp, bp, ignored_set)
                ok = len(prop_diffs) == 0
                checks.append({
                    "kind": "preserved_part",
                    "part": pname,
                    "passed": ok,
                    "changedFields": prop_diffs,
                    "expectedColor": bp.get("color"),
                    "actualColor": lp.get("color"),
                    "sizeDelta": _dist3(lp.get("size"), bp.get("size")),
                })
                if not ok:
                    defects.append(f"preserved_part_changed:{pname}")
                performed_checks.append(f"preservedParts:{pname}")

    # 4. Doorway light placement geometry check (MP-C08 / TR-C04 / FX-C03)
    door_cfg = constraints.get("doorwayLight")
    if isinstance(door_cfg, dict) and door_cfg:
        required_checks.append("doorwayLight")
        lights = [l for l in (live_obj.get("lights") or []) if isinstance(l, dict)]
        doorways = [d for d in (live_obj.get("doorways") or []) if isinstance(d, dict)]
        exp_count = door_cfg.get("expectedLightCount")
        if exp_count is not None:
            cnt_ok = len(lights) == int(exp_count)
            checks.append({"kind": "light_count", "expected": int(exp_count), "actual": len(lights), "passed": cnt_ok})
            if not cnt_ok:
                defects.append(f"light_count_mismatch:expected={int(exp_count)}:actual={len(lights)}")
            performed_checks.append("doorwayLight:count")
        target_door = None
        door_name = str(door_cfg.get("doorPartName") or "").strip()
        if door_name:
            door_matches = [d for d in doorways if str(d.get("name")) == door_name]
            if len(door_matches) == 1:
                target_door = door_matches[0]
            elif len(door_matches) > 1:
                ambiguous_found = True
                defects.append(f"ambiguous_door_target:{door_name}")
                checks.append({"kind": "doorway_target", "door": door_name, "passed": False, "reason": "ambiguous_door_target"})
            else:
                target_missing_found = True
                defects.append(f"door_target_missing:{door_name}")
                checks.append({"kind": "doorway_target", "door": door_name, "passed": False, "reason": "door_target_missing"})
        elif doorways:
            if len(doorways) == 1:
                target_door = doorways[0]
            else:
                # Prefer first only when distance checks apply? Better stay deterministic: flag ambiguous if >1 without doorPartName
                target_door = doorways[0]
        else:
            target_missing_found = True
            defects.append("door_target_missing:any")
            checks.append({"kind": "doorway_target", "passed": False, "reason": "no_doorway_found"})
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
            if target_door is not None:
                if not (isinstance(wpos, list) and len(wpos) == 3 and isinstance(target_door.get("worldPos"), list) and len(target_door["worldPos"]) == 3):
                    missing_evidence.append(f"light_or_door_worldPos:{lt.get('name', idx)}")
                    defects.append(f"missing_doorway_distance_evidence:{lt.get('name', idx)}")
                else:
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
                    performed_checks.append(f"doorwayLight:distance:{lt.get('name', idx)}")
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
                        performed_checks.append(f"doorwayLight:front:{lt.get('name', idx)}")
            if isinstance(exp_local, (list, tuple)) and len(exp_local) == 3:
                if not (isinstance(lpos, list) and len(lpos) == 3):
                    missing_evidence.append(f"light_localPos:{lt.get('name', idx)}")
                    defects.append(f"missing_light_localPos:{lt.get('name', idx)}")
                else:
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
                    performed_checks.append(f"doorwayLight:local:{lt.get('name', idx)}")

    # 5. Untouched sibling objects (full diff: rotY, added/removed parts, part props, lights!)
    untouched = constraints.get("untouchedObjectIds")
    if isinstance(untouched, list) and untouched:
        required_checks.append("untouchedObjectIds")
        if not isinstance(other_objects, dict) or not isinstance(baseline_other_objects, dict):
            missing_evidence.append("other_objects_or_baseline")
            defects.append("missing_baseline_for_untouched_objects")
            checks.append({"kind": "untouched_object", "passed": False, "reason": "missing_baseline"})
        else:
            for oid in untouched:
                lo = other_objects.get(str(oid))
                bo = baseline_other_objects.get(str(oid))
                if not isinstance(lo, dict) or not isinstance(bo, dict):
                    missing_evidence.append(f"untouched_object:{oid}")
                    defects.append(f"untouched_object_missing:{oid}")
                    checks.append({"kind": "untouched_object", "objectId": oid, "passed": False, "reason": "missing"})
                    continue
                lo_grouped = _group_parts_by_name(lo)
                bo_grouped = _group_parts_by_name(bo)
                part_diffs: List[str] = []
                all_names = sorted(set(lo_grouped) | set(bo_grouped))
                for pn in all_names:
                    lp_list = lo_grouped.get(pn) or []
                    bp_list = bo_grouped.get(pn) or []
                    if len(lp_list) != len(bp_list):
                        part_diffs.append(f"{pn}:count({len(bp_list)}->{len(lp_list)})")
                        continue
                    if len(lp_list) == 1:
                        fdiffs = _part_props_diff(lp_list[0], bp_list[0], ignored_set)
                        if fdiffs:
                            part_diffs.append(f"{pn}:{'+'.join(fdiffs)}")
                    else:
                        # Duplicate part names: compare sorted canonical tuples so any change is caught
                        def _ptup(p: Dict[str, Any]) -> tuple:
                            return (
                                str(p.get("color") or "").lower() if "color" not in ignored_set else "",
                                tuple(round(float(x), 2) for x in p["size"]) if ("size" not in ignored_set and isinstance(p.get("size"), list)) else None,
                                tuple(round(float(x), 2) for x in p["localPos"]) if ("localPos" not in ignored_set and isinstance(p.get("localPos"), list)) else None,
                                str(p.get("material") or "").lower() if "material" not in ignored_set else "",
                            )
                        if sorted(_ptup(x) for x in lp_list) != sorted(_ptup(x) for x in bp_list):
                            part_diffs.append(f"{pn}:duplicate_diff")
                lights_changed = _lights_signature_diff(
                    [l for l in (lo.get("lights") or []) if isinstance(l, dict)],
                    [l for l in (bo.get("lights") or []) if isinstance(l, dict)],
                    ignored_set,
                )
                lights_ok = not lights_changed
                piv_d = _dist3(lo.get("pivot"), bo.get("pivot"))
                piv_ok = ("pivot" in ignored_set) or (piv_d is None or piv_d <= 0.05)
                rot_ok = True
                rot_delta = None
                if "rotY" not in ignored_set and (lo.get("rotY") is not None or bo.get("rotY") is not None):
                    try:
                        rd = abs(float(lo.get("rotY") or 0.0) - float(bo.get("rotY") or 0.0)) % 360.0
                        rot_delta = round(min(rd, 360.0 - rd), 3)
                        rot_ok = rot_delta <= 0.5
                    except (TypeError, ValueError):
                        rot_ok = False
                ok = (len(part_diffs) == 0) and lights_ok and piv_ok and rot_ok
                checks.append({
                    "kind": "untouched_object",
                    "objectId": oid,
                    "partDiffs": part_diffs,
                    "lightsOk": lights_ok,
                    "pivotDelta": piv_d,
                    "rotYDelta": rot_delta,
                    "passed": ok,
                })
                if not ok:
                    defects.append(f"untouched_object_modified:{oid}")
                performed_checks.append(f"untouchedObjectIds:{oid}")

    passed = len(defects) == 0 and len(missing_evidence) == 0
    if passed:
        status = "passed"
    elif ambiguous_found:
        status = "ambiguous"
    elif target_missing_found:
        status = "target_missing"
    elif missing_evidence:
        status = "insufficient_evidence"
    else:
        status = "failed"
    return {
        "ok": True,
        "passed": passed,
        "status": status,
        "checkCount": len(checks),
        "checks": checks,
        "defects": defects,
        "requiredChecks": required_checks,
        "performedChecks": performed_checks,
        "missingEvidence": missing_evidence,
        "ignoredFields": ignored_fields_list,
        "summary": "all_constraints_verified" if passed else f"{status}_{len(defects)}_defects",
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
