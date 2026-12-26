"""Safe Roblox Studio QA harness (P0-QA, GC7 hardened).

Guarantees:
1. `resolve_safe_qa_studio()` requires an EXACT, UNIQUE match on a non-cloud
   local place file (`persistedToCloud is False`) in `Edit` mode. Missing,
   ambiguous, cloud-persisted, or non-Edit instances abort immediately.
2. `IsolatedStudioSandbox` NEVER deletes pre-existing containers by fixed name
   or prefix. `setup()` requires a non-empty `container_debug_id`; unreadable
   handles abort immediately without degrading to name+run cleanup.
3. Cleanup verifies the EXACT triple `(runId, itemId, debugId)` for every
   descendant (never `itemId or debugId`), rejects empty/unreadable/duplicate
   handles, and performs bottom-up preservation so any unowned/copied/rebound
   descendant protects all of its ancestors and the sandbox container.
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
    """Return the unique safe local Edit QA Studio matching `expected_file`."""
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
    """Run-scoped, exact-triple ownership-verified Studio sandbox container."""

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

    def _allowed_pairs(self) -> list[dict[str, str]]:
        pairs: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for it in self.created_items:
            iid = str(it.item_id or "").strip()
            did = str(it.debug_id or "").strip()
            if not iid or not did:
                continue
            key = (iid, did)
            if key not in seen:
                seen.add(key)
                pairs.append({"itemId": iid, "debugId": did})
        return pairs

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
            "local dbgStr = okId and tostring(dbgId or '') or ''\n"
            "if dbgStr == '' then\n"
            "  return HttpService:JSONEncode({ ok = false, code = 'CONTAINER_DEBUG_ID_UNREADABLE', name = targetName })\n"
            "end\n"
            "return HttpService:JSONEncode({\n"
            "  ok = true,\n"
            "  containerName = folder.Name,\n"
            "  debugId = dbgStr,\n"
            f"  runId = {run_j},\n"
            "})\n"
        )

    def build_cleanup_luau(self) -> str:
        name_j = json.dumps(self.container_name)
        run_j = json.dumps(self.run_id)
        dbg_j = json.dumps(str(self.container_debug_id or "").strip())
        pairs_j = json.dumps(self._allowed_pairs())
        attr_run_j = json.dumps(ATTR_RUN_ID)
        attr_item_j = json.dumps(ATTR_ITEM_ID)
        return (
            "local HttpService = game:GetService('HttpService')\n"
            f"local parent = {self.parent_path}\n"
            f"local targetName = {name_j}\n"
            f"local runId = {run_j}\n"
            f"local expectedContainerDbg = {dbg_j}\n"
            f"local allowedPairs = HttpService:JSONDecode({json.dumps(pairs_j)})\n"
            "local allowedByPair = {}\n"
            "for _, p in ipairs(allowedPairs) do\n"
            "  local pi = tostring(p.itemId or '')\n"
            "  local pd = tostring(p.debugId or '')\n"
            "  if pi ~= '' and pd ~= '' then\n"
            "    if not allowedByPair[pi] then allowedByPair[pi] = {} end\n"
            "    allowedByPair[pi][pd] = true\n"
            "  end\n"
            "end\n"
            "if expectedContainerDbg == '' then\n"
            "  return HttpService:JSONEncode({\n"
            "    ok = false,\n"
            "    code = 'MISSING_CONTAINER_DEBUG_ID',\n"
            "    containerFound = false,\n"
            "    containerDestroyed = false,\n"
            "    destroyedItems = {},\n"
            "    humanChildrenPreserved = {},\n"
            "    uncleanedItems = {},\n"
            "    skippedForeignContainers = {},\n"
            "  })\n"
            "end\n"
            "local skippedForeign = {}\n"
            "local matchedContainers = {}\n"
            "for _, child in ipairs(parent:GetChildren()) do\n"
            "  if child.Name == targetName then\n"
            f"    local cRun = child:GetAttribute({attr_run_j})\n"
            "    local okId, cDbg = pcall(function() return child:GetDebugId() end)\n"
            "    local cDbgStr = okId and tostring(cDbg or '') or ''\n"
            "    if type(cRun) == 'string' and cRun == runId and cDbgStr ~= '' and cDbgStr == expectedContainerDbg then\n"
            "      table.insert(matchedContainers, child)\n"
            "    else\n"
            "      table.insert(skippedForeign, { name = child.Name, debugId = cDbgStr })\n"
            "    end\n"
            "  end\n"
            "end\n"
            "if #matchedContainers ~= 1 then\n"
            "  return HttpService:JSONEncode({\n"
            "    ok = (#matchedContainers == 0),\n"
            "    code = (#matchedContainers > 1) and 'AMBIGUOUS_CONTAINER' or nil,\n"
            "    containerFound = (#matchedContainers > 0),\n"
            "    containerDestroyed = false,\n"
            "    destroyedItems = {},\n"
            "    humanChildrenPreserved = {},\n"
            "    uncleanedItems = {},\n"
            "    skippedForeignContainers = skippedForeign,\n"
            "  })\n"
            "end\n"
            "local target = matchedContainers[1]\n"
            "local desc = target:GetDescendants()\n"
            "local dbgCounts = {}\n"
            "local itemDbg = {}\n"
            "for idx, inst in ipairs(desc) do\n"
            "  local okId, iDbg = pcall(function() return inst:GetDebugId() end)\n"
            "  local iDbgStr = okId and tostring(iDbg or '') or ''\n"
            "  itemDbg[idx] = iDbgStr\n"
            "  if iDbgStr ~= '' then dbgCounts[iDbgStr] = (dbgCounts[iDbgStr] or 0) + 1 end\n"
            "end\n"
            "local preserved = {}\n"
            "local protectedSet = {}\n"
            "local toDestroy = {}\n"
            "for idx, inst in ipairs(desc) do\n"
            f"  local iRun = inst:GetAttribute({attr_run_j})\n"
            f"  local iItem = inst:GetAttribute({attr_item_j})\n"
            "  local iItemStr = (type(iItem) == 'string') and iItem or ''\n"
            "  local iDbgStr = itemDbg[idx]\n"
            "  local owned = (type(iRun) == 'string') and (iRun == runId) and (iItemStr ~= '') and (iDbgStr ~= '') and (dbgCounts[iDbgStr] == 1) and (allowedByPair[iItemStr] ~= nil) and (allowedByPair[iItemStr][iDbgStr] == true)\n"
            "  if owned then\n"
            "    table.insert(toDestroy, { inst = inst, name = inst.Name, itemId = iItemStr, debugId = iDbgStr })\n"
            "  else\n"
            "    protectedSet[inst] = true\n"
            "    local anc = inst.Parent\n"
            "    while anc and anc ~= target do protectedSet[anc] = true; anc = anc.Parent end\n"
            "    table.insert(preserved, { name = inst.Name, className = inst.ClassName, debugId = iDbgStr, itemId = iItemStr })\n"
            "  end\n"
            "end\n"
            "local destroyed = {}\n"
            "local uncleaned = {}\n"
            "for _, pRec in ipairs(preserved) do table.insert(uncleaned, pRec) end\n"
            "for i = #toDestroy, 1, -1 do\n"
            "  local rec = toDestroy[i]\n"
            "  if rec.inst and rec.inst.Parent then\n"
            "    if protectedSet[rec.inst] then\n"
            "      table.insert(uncleaned, { name = rec.name, itemId = rec.itemId, debugId = rec.debugId, reason = 'has_protected_descendant' })\n"
            "    else\n"
            "      rec.inst:Destroy()\n"
            "      table.insert(destroyed, { name = rec.name, itemId = rec.itemId, debugId = rec.debugId })\n"
            "    end\n"
            "  end\n"
            "end\n"
            "local containerDestroyed = false\n"
            "if #preserved == 0 and #uncleaned == 0 and #target:GetChildren() == 0 then\n"
            "  target:Destroy()\n"
            "  containerDestroyed = true\n"
            "end\n"
            "return HttpService:JSONEncode({\n"
            "  ok = (#uncleaned == 0),\n"
            "  containerFound = true,\n"
            "  containerDestroyed = containerDestroyed,\n"
            "  destroyedItems = destroyed,\n"
            "  humanChildrenPreserved = preserved,\n"
            "  uncleanedItems = uncleaned,\n"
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
        if not dbg:
            raise QAStudioError(
                f"QA_SANDBOX_MISSING_CONTAINER_HANDLE: empty debugId returned for {self.container_name}"
            )
        self.container_debug_id = dbg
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
        if not str(self.container_debug_id or "").strip():
            report = {
                "ok": False,
                "code": "MISSING_CONTAINER_DEBUG_ID",
                "runId": self.run_id,
                "containerName": self.container_name,
                "containerFound": False,
                "containerDestroyed": False,
                "destroyedItems": [],
                "destroyedCount": 0,
                "humanChildrenPreserved": [],
                "uncleanedItems": [],
                "skippedForeignContainers": [],
            }
            self._last_cleanup = report
            return report
        raw = await self.bridge.execute_luau(
            self.build_cleanup_luau(),
            studio_id=self.studio_id,
            timeout=20.0,
        )
        res = _parse_json_result(raw)
        preserved = list(res.get("humanChildrenPreserved") or [])
        uncleaned = list(res.get("uncleanedItems") or preserved)
        report = {
            "ok": bool(res.get("ok")),
            "code": res.get("code"),
            "runId": self.run_id,
            "containerName": self.container_name,
            "containerFound": bool(res.get("containerFound")),
            "containerDestroyed": bool(res.get("containerDestroyed")),
            "destroyedItems": list(res.get("destroyedItems") or []),
            "destroyedCount": len(res.get("destroyedItems") or []),
            "humanChildrenPreserved": preserved,
            "uncleanedItems": uncleaned,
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
