"""Safe Roblox Studio QA harness (P0-QA).

Guarantees:
1. `resolve_safe_qa_studio()` requires an EXACT, UNIQUE match on a non-cloud
   local place file (`persistedToCloud is False`) in `Edit` mode. Missing,
   ambiguous, cloud-persisted, or non-Edit instances abort immediately.
2. `IsolatedStudioSandbox` NEVER deletes pre-existing containers by fixed name
   or prefix. Every test run gets a random `GC_QA_Run_<run_id>` folder and tags
   both the folder and every created descendant with `GC_QARunId` and
   `GC_QAItemId` attributes while tracking exact `debugId`s.
3. Cleanup verifies container and descendant ownership before destroying
   anything. Human-added or untagged children are preserved and reported in
   `humanChildrenPreserved`; when any foreign child exists, the container is
   NOT destroyed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any
import uuid

DEFAULT_QA_PLACE_FILE = "GameCraft-QA-Win-9283349.rbxlx"
ATTR_RUN_ID = "GC_QARunId"
ATTR_ITEM_ID = "GC_QAItemId"


class QAStudioError(RuntimeError):
    """Raised when no unique safe local Edit QA Studio target can be resolved."""


def _extract_basename(value: Any) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    return s.replace("\\", "/").rstrip("/").split("/")[-1]


def _studio_file_candidates(studio: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for key in ("placeFile", "fileName", "filePath", "placePath", "file", "placeName", "name", "title"):
        bn = _extract_basename(studio.get(key))
        if bn:
            names.add(bn)
    return names


def resolve_safe_qa_studio(
    studios: list[dict[str, Any]] | None,
    expected_file: str = DEFAULT_QA_PLACE_FILE,
) -> dict[str, Any]:
    """Return the unique safe local Edit QA Studio matching `expected_file`.

    Raises `QAStudioError` if:
    - no studio matches `expected_file` exactly,
    - more than one studio matches `expected_file`,
    - the matched studio is not in `Edit` mode, or
    - `persistedToCloud` is not explicitly `False`.
    """
    target = str(expected_file or "").strip()
    if not target:
        raise QAStudioError("QA_STUDIO_INVALID_TARGET: expected_file must be non-empty")

    exact_matches: list[dict[str, Any]] = []
    for raw in studios or []:
        if not isinstance(raw, dict):
            continue
        if target in _studio_file_candidates(raw):
            exact_matches.append(raw)

    if not exact_matches:
        raise QAStudioError(
            f"QA_STUDIO_NOT_FOUND: no live Studio exactly matches {target!r}"
        )
    if len(exact_matches) > 1:
        ids = [str(s.get("id") or s.get("studioId") or "?") for s in exact_matches]
        raise QAStudioError(
            f"QA_STUDIO_AMBIGUOUS: {len(exact_matches)} Studios match {target!r}: {ids}"
        )

    chosen = dict(exact_matches[0])
    mode = str(chosen.get("mode") or chosen.get("studioMode") or "").strip()
    if mode != "Edit":
        raise QAStudioError(
            f"QA_STUDIO_NOT_EDIT: {target!r} is in mode {mode!r} (expected 'Edit')"
        )
    if chosen.get("persistedToCloud") is not False:
        raise QAStudioError(
            f"QA_STUDIO_CLOUD_OR_UNKNOWN: {target!r} has persistedToCloud={chosen.get('persistedToCloud')!r} (must be explicitly False)"
        )
    studio_id = str(chosen.get("studioId") or chosen.get("id") or "").strip()
    if not studio_id:
        raise QAStudioError(
            f"QA_STUDIO_MISSING_ID: matched {target!r} has no studioId/id"
        )
    return chosen


def _parse_json_result(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {"raw": raw}


@dataclass
class CreatedQAItem:
    item_id: str
    debug_id: str
    name: str
    class_name: str = ""
    full_name: str = ""


@dataclass
class IsolatedStudioSandbox:
    """Run-scoped, ownership-verified Studio sandbox container."""

    bridge: Any
    studio_id: str
    parent_path: str = "workspace"
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    container_debug_id: str | None = None
    created_items: list[CreatedQAItem] = field(default_factory=list)
    _setup_done: bool = False
    _last_cleanup: dict[str, Any] | None = None

    @property
    def container_name(self) -> str:
        return f"GC_QA_Run_{self.run_id}"

    def _allowed_item_ids(self) -> list[str]:
        return [it.item_id for it in self.created_items if it.item_id]

    def _allowed_debug_ids(self) -> list[str]:
        return [it.debug_id for it in self.created_items if it.debug_id]

    def build_create_container_luau(self) -> str:
        name_j = json.dumps(self.container_name)
        run_j = json.dumps(self.run_id)
        attr_run_j = json.dumps(ATTR_RUN_ID)
        attr_item_j = json.dumps(ATTR_ITEM_ID)
        return (
            "local HttpService = game:GetService('HttpService')\n"
            f"local parent = {self.parent_path}\n"
            f"local targetName = {name_j}\n"
            "local existing = parent:FindFirstChild(targetName)\n"
            "if existing then\n"
            "  return HttpService:JSONEncode({ ok = false, code = 'CONTAINER_COLLISION', name = targetName })\n"
            "end\n"
            "local folder = Instance.new('Folder')\n"
            "folder.Name = targetName\n"
            f"folder:SetAttribute({attr_run_j}, {run_j})\n"
            f"folder:SetAttribute({attr_item_j}, 'container')\n"
            "folder.Parent = parent\n"
            "local okId, dbgId = pcall(function() return folder:GetDebugId() end)\n"
            "return HttpService:JSONEncode({\n"
            "  ok = true,\n"
            "  containerName = folder.Name,\n"
            "  debugId = okId and tostring(dbgId) or '',\n"
            f"  runId = {run_j},\n"
            "})\n"
        )

    def build_cleanup_luau(self) -> str:
        name_j = json.dumps(self.container_name)
        run_j = json.dumps(self.run_id)
        dbg_j = json.dumps(self.container_debug_id or "")
        item_ids_j = json.dumps(self._allowed_item_ids())
        dbg_ids_j = json.dumps(self._allowed_debug_ids())
        attr_run_j = json.dumps(ATTR_RUN_ID)
        attr_item_j = json.dumps(ATTR_ITEM_ID)
        return (
            "local HttpService = game:GetService('HttpService')\n"
            f"local parent = {self.parent_path}\n"
            f"local targetName = {name_j}\n"
            f"local runId = {run_j}\n"
            f"local expectedContainerDbg = {dbg_j}\n"
            f"local allowedItemIds = {{}}\n"
            f"for _, id in ipairs(HttpService:JSONDecode({json.dumps(item_ids_j)})) do allowedItemIds[id] = true end\n"
            f"local allowedDbgIds = {{}}\n"
            f"for _, id in ipairs(HttpService:JSONDecode({json.dumps(dbg_ids_j)})) do allowedDbgIds[id] = true end\n"
            "local skippedForeign = {}\n"
            "local target = nil\n"
            "for _, child in ipairs(parent:GetChildren()) do\n"
            "  if child.Name == targetName then\n"
            f"    local cRun = child:GetAttribute({attr_run_j})\n"
            "    local okId, cDbg = pcall(function() return child:GetDebugId() end)\n"
            "    local cDbgStr = okId and tostring(cDbg) or ''\n"
            "    local matchDbg = (expectedContainerDbg == '') or (cDbgStr == expectedContainerDbg)\n"
            "    if cRun == runId and matchDbg then\n"
            "      target = child\n"
            "    else\n"
            "      table.insert(skippedForeign, { name = child.Name, debugId = cDbgStr })\n"
            "    end\n"
            "  end\n"
            "end\n"
            "if not target then\n"
            "  return HttpService:JSONEncode({\n"
            "    ok = true,\n"
            "    containerFound = false,\n"
            "    containerDestroyed = false,\n"
            "    destroyedItems = {},\n"
            "    humanChildrenPreserved = {},\n"
            "    skippedForeignContainers = skippedForeign,\n"
            "  })\n"
            "end\n"
            "local preserved = {}\n"
            "local toDestroy = {}\n"
            "local desc = target:GetDescendants()\n"
            "for _, inst in ipairs(desc) do\n"
            f"  local iRun = inst:GetAttribute({attr_run_j})\n"
            f"  local iItem = inst:GetAttribute({attr_item_j})\n"
            "  local okId, iDbg = pcall(function() return inst:GetDebugId() end)\n"
            "  local iDbgStr = okId and tostring(iDbg) or ''\n"
            "  local owned = (iRun == runId) and (allowedItemIds[iItem] or allowedDbgIds[iDbgStr])\n"
            "  if owned then\n"
            "    table.insert(toDestroy, { inst = inst, name = inst.Name, itemId = tostring(iItem or ''), debugId = iDbgStr })\n"
            "  else\n"
            "    table.insert(preserved, { name = inst.Name, className = inst.ClassName, debugId = iDbgStr, itemId = tostring(iItem or '') })\n"
            "  end\n"
            "end\n"
            "local destroyed = {}\n"
            "for i = #toDestroy, 1, -1 do\n"
            "  local rec = toDestroy[i]\n"
            "  if rec.inst and rec.inst.Parent then\n"
            "    local hasPreservedChild = false\n"
            "    for _, pRec in ipairs(preserved) do\n"
            "      -- Keep container/parent chain intact if it still holds a preserved foreign child.\n"
            "      if pRec.debugId ~= '' then\n"
            "        for _, d2 in ipairs(rec.inst:GetDescendants()) do\n"
            "          local ok2, d2Id = pcall(function() return d2:GetDebugId() end)\n"
            "          if ok2 and tostring(d2Id) == pRec.debugId then hasPreservedChild = true break end\n"
            "        end\n"
            "      end\n"
            "    end\n"
            "    if not hasPreservedChild then\n"
            "      rec.inst:Destroy()\n"
            "      table.insert(destroyed, { name = rec.name, itemId = rec.itemId, debugId = rec.debugId })\n"
            "    end\n"
            "  end\n"
            "end\n"
            "local containerDestroyed = false\n"
            "if #preserved == 0 and #target:GetChildren() == 0 then\n"
            "  target:Destroy()\n"
            "  containerDestroyed = true\n"
            "end\n"
            "return HttpService:JSONEncode({\n"
            "  ok = true,\n"
            "  containerFound = true,\n"
            "  containerDestroyed = containerDestroyed,\n"
            "  destroyedItems = destroyed,\n"
            "  humanChildrenPreserved = preserved,\n"
            "  skippedForeignContainers = skippedForeign,\n"
            "})\n"
        )

    async def setup(self) -> dict[str, Any]:
        raw = await self.bridge.execute_luau(
            self.build_create_container_luau(),
            studio_id=self.studio_id,
            timeout=20.0,
        )
        res = _parse_json_result(raw)
        if not res.get("ok"):
            raise QAStudioError(
                f"QA_SANDBOX_SETUP_FAILED: {res.get('code') or 'unknown'} ({self.container_name})"
            )
        dbg = str(res.get("debugId") or "").strip()
        self.container_debug_id = dbg or None
        self._setup_done = True
        return res

    def register_created_item(
        self,
        *,
        item_id: str,
        debug_id: str = "",
        name: str = "",
        class_name: str = "",
        full_name: str = "",
    ) -> CreatedQAItem:
        rec = CreatedQAItem(
            item_id=str(item_id),
            debug_id=str(debug_id),
            name=str(name),
            class_name=str(class_name),
            full_name=str(full_name),
        )
        self.created_items.append(rec)
        return rec

    async def cleanup(self) -> dict[str, Any]:
        raw = await self.bridge.execute_luau(
            self.build_cleanup_luau(),
            studio_id=self.studio_id,
            timeout=20.0,
        )
        res = _parse_json_result(raw)
        report = {
            "ok": bool(res.get("ok")),
            "runId": self.run_id,
            "containerName": self.container_name,
            "containerFound": bool(res.get("containerFound")),
            "containerDestroyed": bool(res.get("containerDestroyed")),
            "destroyedItems": list(res.get("destroyedItems") or []),
            "destroyedCount": len(res.get("destroyedItems") or []),
            "humanChildrenPreserved": list(res.get("humanChildrenPreserved") or []),
            "skippedForeignContainers": list(res.get("skippedForeignContainers") or []),
        }
        self._last_cleanup = report
        return report

    async def __aenter__(self) -> "IsolatedStudioSandbox":
        await self.setup()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._setup_done:
            await self.cleanup()
