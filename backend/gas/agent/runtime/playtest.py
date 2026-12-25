"""AI-native Roblox Studio Playtest control and incremental Output diagnostics."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from typing import Any

from ...engines.spatial_studio import (
    _extract_console_lines,
    _parse_console_diagnostics,
    _studio_has_client,
)

SCHEMAS = {
    "playtest.control": (
        "{action:'status'|'start'|'stop', timeoutSec?:number} query, start, or stop "
        "Roblox Studio Playtest with session ownership, Client/Server entry confirmation, "
        "and Edit-mode restoration verification"
    ),
    "playtest.output": (
        "{resetCursor?:boolean, includePreExisting?:boolean, maxLines?:number} "
        "read incremental Studio Output logs, errors, warnings, and stack traces for the "
        "current playtest run (distinguishing pre-existing vs new errors); read-only"
    ),
}

_STACK_START_RE = re.compile(r"^\s*Stack\s+Begin\b", re.IGNORECASE)
_STACK_END_RE = re.compile(r"^\s*Stack\s+End\b", re.IGNORECASE)
_STACK_FRAME_RE = re.compile(r"(?:Script\s+['\"].+?['\"],\s*Line\s+\d+|\.lua(?:u)?:\d+)", re.IGNORECASE)


def _session_store(agent) -> dict[str, dict[str, Any]]:
    store = getattr(agent, "_playtest_sessions", None)
    if not isinstance(store, dict):
        store = {}
        agent._playtest_sessions = store
    return store


_STUDIO_MODE_RE = re.compile(r"Current\s+Studio\s+Mode\s*:\s*([A-Za-z]+)", re.IGNORECASE)
_STUDIO_DMS_RE = re.compile(r"Available\s+DataModels\s*:\s*([^\n\r]+)", re.IGNORECASE)


def _normalize_studio_state(state: Any) -> dict[str, Any]:
    """Normalize both dict and real StudioMCP plain-text get_studio_state() responses."""
    if isinstance(state, dict):
        return dict(state)
    if isinstance(state, str):
        text = state.strip()
        if not text:
            return {}
        out: dict[str, Any] = {"rawText": text}
        m_mode = _STUDIO_MODE_RE.search(text)
        mode = m_mode.group(1).strip() if m_mode else ""
        if mode:
            out["mode"] = mode
        m_dms = _STUDIO_DMS_RE.search(text)
        dms: list[str] = []
        if m_dms:
            dms = [x.strip() for x in m_dms.group(1).split(",") if x.strip()]
            out["available_datamodel_types"] = dms
        mode_low = mode.lower()
        dm_lows = {x.lower() for x in dms}
        if mode_low in ("play", "playing", "playtest", "run", "running", "client", "server") or bool(
            dm_lows & {"client", "server"}
        ):
            out["isPlaying"] = True
            out["isEditMode"] = False
        elif mode_low == "edit" or (dm_lows == {"edit"}):
            out["isPlaying"] = False
            out["isEditMode"] = True
        return out
    return {}


def _is_playing_state(state: Any) -> bool:
    norm = _normalize_studio_state(state)
    if not norm:
        return False
    if norm.get("isPlaying") is True or norm.get("is_playing") is True or norm.get("isRunning") is True:
        return True
    if norm.get("isPlaying") is False and norm.get("isEditMode") is True:
        return False
    mode = str(norm.get("mode") or norm.get("state") or norm.get("datamodelType") or "").strip().lower()
    if mode in ("play", "playing", "playtest", "client", "server", "run", "running"):
        return True
    dms = norm.get("available_datamodel_types") or norm.get("datamodel_types") or norm.get("dataModelTypes")
    if isinstance(dms, list):
        return any(str(x).strip().lower() in ("client", "server") for x in dms)
    dm_objs = norm.get("datamodels")
    if isinstance(dm_objs, list):
        return any(
            isinstance(x, dict) and str(x.get("type") or "").strip().lower() in ("client", "server")
            for x in dm_objs
        )
    if norm.get("isPlaying") is False or norm.get("is_playing") is False or norm.get("isEditMode") is True:
        return False
    return _studio_has_client(norm)


def _is_edit_state(state: Any) -> bool:
    norm = _normalize_studio_state(state)
    if not norm or _is_playing_state(norm):
        return False
    if norm.get("error") or norm.get("isError") is True or norm.get("ok") is False:
        return False
    if norm.get("isEditMode") is True:
        return True
    if norm.get("isEditMode") is False:
        return False
    mode = str(norm.get("mode") or norm.get("state") or norm.get("datamodelType") or "").strip().lower()
    if mode == "edit":
        return True
    dms = norm.get("available_datamodel_types") or norm.get("datamodel_types") or norm.get("dataModelTypes")
    if isinstance(dms, list) and dms:
        lows = {str(x).strip().lower() for x in dms if str(x).strip()}
        if "edit" in lows and not (lows & {"client", "server"}):
            return True
    dm_objs = norm.get("datamodels")
    if isinstance(dm_objs, list) and dm_objs:
        lows = {
            str(x.get("type") or "").strip().lower()
            for x in dm_objs
            if isinstance(x, dict) and str(x.get("type") or "").strip()
        }
        if "edit" in lows and not (lows & {"client", "server"}):
            return True
    return False


def is_playtest_write_locked(agent, studio_id: str) -> tuple[bool, str]:
    """Return (locked, reason) when Playtest lifecycle is not safely confirmed in Edit mode."""
    if not studio_id:
        return False, ""
    sess = _session_store(agent).get(studio_id)
    if not isinstance(sess, dict):
        return False, ""
    lifecycle = str(sess.get("lifecycle") or "").upper()
    if lifecycle in ("STARTING", "PLAYING", "STOPPING", "UNKNOWN"):
        return True, f"Studio 试玩状态处于 {lifecycle}（未确认恢复 Edit 模式），已锁定脚本写入。"
    return False, ""


def _persist_rebound_studio_scope(agent, ctx: dict[str, Any], bound: dict[str, Any]) -> bool:
    """Persist verified Edit binding into agent_runs.scope.studio without clobbering prior write identities."""
    journal = getattr(agent, "journal", None)
    run_id = str(ctx.get("runId") or "").strip()
    if journal is None or not run_id or not hasattr(journal, "connect"):
        return True
    try:
        import json
        from .contracts import encode

        prior_studio_writes = []
        if hasattr(journal, "writes"):
            prior_studio_writes = [
                op
                for op in journal.writes(run_id)
                if op.get("state") == "verified"
                and str(op.get("tool") or "").startswith(("scene.", "script."))
            ]
        with journal.connect() as db:
            row = db.execute("SELECT scope FROM agent_runs WHERE run=?", (run_id,)).fetchone()
            if not row:
                return True
            scope_obj = json.loads(row["scope"]) if row["scope"] else {}
            if not isinstance(scope_obj, dict):
                scope_obj = {}
            existing_studio = scope_obj.get("studio")
            if not isinstance(existing_studio, dict):
                existing_studio = {}
            old_ident = existing_studio.get("sceneIdentity")
            new_ident = bound.get("sceneIdentity")
            if prior_studio_writes and old_ident and new_ident and old_ident != new_ident:
                return False
            updated_studio = dict(existing_studio)
            updated_studio.update(bound)
            updated_studio["studioMode"] = "Edit"
            updated_studio["studioEditBound"] = True
            updated_studio["playtestCrossTurn"] = False
            scope_obj["studio"] = updated_studio
            db.execute("UPDATE agent_runs SET scope=? WHERE run=?", (encode(scope_obj), run_id))
        return True
    except Exception:
        return False


async def _rebind_edit_after_stop(agent, bridge, ctx: dict[str, Any]) -> bool:
    """After confirming Edit mode, re-bind sceneIdentity into ctx and agent_runs.scope.studio."""
    if not ctx.get("playtestCrossTurn") and ctx.get("sceneIdentity"):
        ctx["studioEditBound"] = True
        ctx["studioMode"] = "Edit"
        return True
    try:
        from . import scene as _scene

        bound = await _scene.bind(bridge)
        orig_sid = str(ctx.get("studioId") or "").strip()
        new_sid = str(bound.get("studioId") or "").strip()
        if orig_sid and new_sid and orig_sid != new_sid:
            ctx["studioEditBound"] = False
            ctx["studioMode"] = "UNKNOWN"
            return False
        old_ident = ctx.get("sceneIdentity")
        new_ident = bound.get("sceneIdentity")
        if old_ident and new_ident and old_ident != new_ident:
            ctx["studioEditBound"] = False
            ctx["studioMode"] = "UNKNOWN"
            return False
        if not _persist_rebound_studio_scope(agent, ctx, bound):
            ctx["studioEditBound"] = False
            ctx["studioMode"] = "UNKNOWN"
            return False
        ctx.update(bound)
        ctx["studioEditBound"] = True
        ctx["playtestCrossTurn"] = False
        ctx["studioMode"] = "Edit"
        ctx.pop("studioError", None)
        return True
    except Exception:
        ctx["studioEditBound"] = False
        ctx["studioMode"] = "UNKNOWN"
        return False


async def reconcile_cross_turn_binding(agent, ctx: dict[str, Any]) -> dict[str, Any] | None:
    """Bind read/control Playtest context when a new turn starts while Studio is already in Play mode.

    Keeps Edit-mode write gates intact (sceneIdentity stays unset, studioEditBound=False,
    playtestCrossTurn=True) so only playtest.control / playtest.output are exposed until Edit
    mode is confirmed and re-bound.
    """
    bridge = getattr(agent, "studio_bridge", None)
    if bridge is None:
        return None
    from . import scene as _scene

    binding = await _scene.resolve_studio_binding(bridge, poll_attempts=1, poll_delay=0.1)
    if binding.get("reason") != "studio_not_in_edit_mode":
        return None
    st = binding.get("liveStudio")
    if not isinstance(st, dict):
        return None
    sid = str(st.get("id") or "").strip()
    if not sid:
        return None
    try:
        cur_state = await bridge.get_studio_state(studio_id=sid)
    except Exception:
        return None
    if not _is_playing_state(cur_state):
        return None

    sessions = _session_store(agent)
    sess = sessions.get(sid)
    if not isinstance(sess, dict) or not sess.get("active"):
        sessions[sid] = {
            "studioId": sid,
            "owner": "user",
            "projectId": "",
            "sessionId": "",
            "runId": "",
            "startedAt": time.time(),
            "active": True,
            "lifecycle": "PLAYING",
            "baselineLines": [],
            "lastReadLines": [],
            "baselineAvailable": False,
            "markerConfirmed": False,
        }
    else:
        sess["lifecycle"] = "PLAYING"

    studio_file = st.get("file") or st.get("name") or st.get("placeName") or ""
    studio_target = {k: st.get(k) for k in ("file", "name", "placeName", "placeId", "universeId")}
    ctx["studioId"] = sid
    ctx["studioFile"] = studio_file
    ctx["studioTarget"] = studio_target
    ctx["studioEditBound"] = False
    ctx["playtestCrossTurn"] = True
    ctx["studioMode"] = "Play"
    ctx.pop("sceneIdentity", None)
    return {
        "studioId": sid,
        "studioFile": studio_file,
        "studioTarget": studio_target,
        "studioMode": "Play",
        "studioEditBound": False,
        "playtestCrossTurn": True,
    }


def _extract_stack_traces(lines: list[str]) -> list[list[str]]:
    traces: list[list[str]] = []
    cur: list[str] = []
    in_stack = False
    for line in lines:
        if _STACK_START_RE.search(line):
            in_stack = True
            cur = [line]
            continue
        if in_stack:
            cur.append(line)
            if _STACK_END_RE.search(line):
                traces.append(cur)
                cur = []
                in_stack = False
            continue
        if _STACK_FRAME_RE.search(line):
            traces.append([line])
    if cur:
        traces.append(cur)
    return traces[:15]


def _diff_playtest_lines(baseline: list[str], current: list[str]) -> tuple[list[str], bool]:
    """Diff Studio Output lines while detecting Output buffer clears on Playtest start.

    Returns ``(delta_lines, buffer_reset)``.
    Real Roblox Studio clears/replaces the Output console buffer when starting a new Playtest.
    When that happens, ``current`` either shrinks below ``baseline`` or no longer continues
    from ``baseline``; treating ``current`` as a fresh post-reset buffer ensures real runtime
    errors that repeat across consecutive runs are never cancelled out by multiset subtraction.
    """
    if not baseline:
        return list(current), False
    if not current:
        return [], True
    if len(current) >= len(baseline) and current[: len(baseline)] == baseline:
        return list(current[len(baseline) :]), False
    # Rolling log buffer (fixed-size ring buffer) where a suffix of baseline matches prefix of current.
    if len(current) >= len(baseline):
        min_overlap = min(2, len(baseline))
        max_k = min(len(baseline) - 1, len(current))
        for k in range(max_k, min_overlap - 1, -1):
            if baseline[-k:] == current[:k]:
                return list(current[k:]), False
    # Buffer shrank or diverged completely -> Studio cleared/reset Output on Play start.
    return list(current), True


async def _safe_read_console(bridge, studio_id: str) -> tuple[bool, list[str], str]:
    if not hasattr(bridge, "get_console_output"):
        return False, [], "Studio bridge does not expose get_console_output"
    try:
        raw = await bridge.get_console_output(studio_id=studio_id)
    except Exception as exc:
        return False, [], str(exc)[:240] or type(exc).__name__
    if raw is None:
        return False, [], "Console output returned None"
    if isinstance(raw, dict):
        if raw.get("isError") is True or raw.get("ok") is False:
            return False, [], str(raw.get("error") or raw.get("message") or "Console output returned error")[:240]
        has_payload = any(
            k in raw and raw[k] is not None
            for k in ("lines", "output", "console", "logs", "entries", "text", "content", "messages")
        )
        if raw.get("error") and not has_payload:
            return False, [], str(raw.get("error"))[:240]
        if not has_payload and raw:
            return False, [], f"Unrecognized console output structure: {list(raw.keys())[:6]}"
        return True, _extract_console_lines(raw), ""
    if isinstance(raw, (str, list)):
        return True, _extract_console_lines(raw), ""
    return False, [], f"Unsupported console output type: {type(raw).__name__}"


async def _poll_studio_state(
    bridge,
    studio_id: str,
    predicate,
    *,
    timeout_sec: float = 12.0,
    poll_interval: float = 0.25,
) -> tuple[bool, dict[str, Any]]:
    deadline = time.monotonic() + max(0.05, float(timeout_sec))
    last_state: dict[str, Any] = {}
    while True:
        try:
            raw = await bridge.get_studio_state(studio_id=studio_id)
            norm = _normalize_studio_state(raw)
            if norm:
                last_state = norm
        except Exception as exc:
            last_state = {"error": str(exc)[:200]}
        if predicate(last_state):
            return True, last_state
        if time.monotonic() >= deadline:
            return False, last_state
        await asyncio.sleep(min(poll_interval, max(0.01, deadline - time.monotonic())))


async def _do_control(agent, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    bridge = getattr(agent, "studio_bridge", None)
    studio_id = str(ctx.get("studioId") or "").strip()
    if bridge is None or not studio_id:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "STUDIO_UNAVAILABLE",
            "summary": "Studio 未绑定或不可用，无法控制试玩。",
            "data": {},
        }

    action = str(args.get("action") or "status").strip().lower()
    if action not in ("status", "start", "stop"):
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "INVALID_ACTION",
            "summary": f"不支持的试玩动作：{action}（仅支持 status / start / stop）。",
            "data": {},
        }

    timeout_sec = max(0.2, min(30.0, float(args.get("timeoutSec") or 12.0)))
    poll_interval = min(0.25, max(0.02, timeout_sec / 20.0))
    sessions = _session_store(agent)
    sess = sessions.get(studio_id)

    try:
        cur_state = await bridge.get_studio_state(studio_id=studio_id)
    except Exception as exc:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "STUDIO_STATE_UNAVAILABLE",
            "summary": f"无法读取 Studio 运行状态：{str(exc)[:200]}",
            "data": {"studioId": studio_id},
        }
    playing_now = _is_playing_state(cur_state)
    edit_now = _is_edit_state(cur_state)

    # Reconcile external user-started play session if Studio is already playing without agent ownership.
    if playing_now and (not isinstance(sess, dict) or not sess.get("active")):
        sess = {
            "studioId": studio_id,
            "owner": "user",
            "runId": "",
            "startedAt": time.time(),
            "active": True,
            "lifecycle": "PLAYING",
            "baselineLines": [],
            "lastReadLines": [],
            "baselineAvailable": False,
        }
        sessions[studio_id] = sess
    elif edit_now and isinstance(sess, dict) and sess.get("active"):
        sess["active"] = False
        sess["lifecycle"] = "EDIT"

    if action == "status":
        if playing_now:
            ctx["studioEditBound"] = False
            ctx["studioMode"] = "Play"
        elif edit_now:
            ctx["studioMode"] = "Edit"
            if ctx.get("sceneIdentity") and not ctx.get("playtestCrossTurn"):
                ctx["studioEditBound"] = True
        else:
            ctx["studioEditBound"] = False
            ctx["studioMode"] = "UNKNOWN"
        owner = sess.get("owner") if (isinstance(sess, dict) and playing_now) else None
        norm_state = _normalize_studio_state(cur_state)
        lifecycle = "PLAYING" if playing_now else ("EDIT" if edit_now else "UNKNOWN")
        return {
            "ok": True,
            "verified": playing_now or edit_now,
            "mutated": False,
            "target": studio_id,
            "data": {
                "studioId": studio_id,
                "lifecycle": lifecycle,
                "isPlaying": playing_now,
                "isEditMode": edit_now,
                "hasClient": _studio_has_client(norm_state),
                "owner": owner,
                "rawState": norm_state,
            },
            "summary": (
                f"Studio 当前处于试玩运行态（发起方：{owner or 'unknown'}）。"
                if playing_now
                else ("Studio 当前处于 Edit 编辑态。" if edit_now else "Studio 当前状态未明确确认（UNKNOWN）。")
            ),
        }

    if action == "start":
        if playing_now:
            ctx["studioEditBound"] = False
            ctx["studioMode"] = "Play"
            owner = sess.get("owner") if isinstance(sess, dict) else "user"
            if owner != "agent":
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "USER_PLAYTEST_ALREADY_RUNNING",
                    "target": studio_id,
                    "data": {"studioId": studio_id, "owner": "user", "isPlaying": True, "lifecycle": "PLAYING"},
                    "summary": "Studio 当前已有用户手动启动的试玩会话，Agent 不接管也不强制重启。",
                }
            return {
                "ok": True,
                "verified": True,
                "mutated": False,
                "target": studio_id,
                "data": {
                    "studioId": studio_id,
                    "owner": "agent",
                    "isPlaying": True,
                    "lifecycle": "PLAYING",
                    "alreadyRunning": True,
                },
                "summary": "Agent 启动的试玩会话已在运行中。",
            }

        baseline_ok, pre_lines, baseline_err = await _safe_read_console(bridge, studio_id)
        start_marker = ""
        marker_confirmed = False
        baseline_lines = list(pre_lines)
        if baseline_ok and hasattr(bridge, "execute_luau"):
            cand_marker = f"__GC_PLAY_START_{uuid.uuid4().hex[:12]}__"
            try:
                await bridge.execute_luau(
                    f'print("{cand_marker}") return {{ok=true}}',
                    studio_id=studio_id,
                    datamodel_type="Edit",
                    timeout=5,
                )
                ok_after_m, after_m_lines, _ = await _safe_read_console(bridge, studio_id)
                if ok_after_m and any(cand_marker in ln for ln in after_m_lines):
                    start_marker = cand_marker
                    marker_confirmed = True
                    baseline_lines = list(after_m_lines)
            except Exception:
                pass

        # Register pending STARTING ownership BEFORE calling start_stop_play(True) so
        # cancel/timeout during startup is still tracked and cleaned up.
        sessions[studio_id] = {
            "studioId": studio_id,
            "owner": "agent",
            "projectId": str(ctx.get("projectId") or ""),
            "sessionId": str(ctx.get("sessionId") or ""),
            "runId": str(ctx.get("runId") or ""),
            "startedAt": time.time(),
            "active": True,
            "lifecycle": "STARTING",
            "startMarker": start_marker,
            "markerConfirmed": marker_confirmed,
            "baselineLines": list(baseline_lines),
            "preResetBaselineLines": list(pre_lines),
            "lastReadLines": list(baseline_lines),
            "lastRunDeltaLines": [],
            "hasReadInRun": False,
            "baselineAvailable": baseline_ok,
            "baselineError": baseline_err,
        }
        await bridge.start_stop_play(True, studio_id=studio_id)
        entered, latest_state = await _poll_studio_state(
            bridge,
            studio_id,
            _is_playing_state,
            timeout_sec=timeout_sec,
            poll_interval=poll_interval,
        )
        if not entered:
            sessions[studio_id]["lifecycle"] = "UNKNOWN"
            ctx["studioEditBound"] = False
            ctx["studioMode"] = "UNKNOWN"
            return {
                "ok": False,
                "verified": False,
                "mutated": True,
                "status": "unknown",
                "code": "PLAYTEST_START_UNCONFIRMED",
                "target": studio_id,
                "data": {
                    "studioId": studio_id,
                    "lifecycle": "UNKNOWN",
                    "isPlaying": False,
                    "rawState": latest_state,
                    "baselineAvailable": baseline_ok,
                },
                "summary": "已发送启动试玩请求，但在超时内未确认进入 Client/Server 运行态。",
            }

        sessions[studio_id]["lifecycle"] = "PLAYING"
        ctx["studioEditBound"] = False
        ctx["studioMode"] = "Play"
        return {
            "ok": True,
            "verified": True,
            "mutated": True,
            "target": studio_id,
            "data": {
                "studioId": studio_id,
                "owner": "agent",
                "lifecycle": "PLAYING",
                "isPlaying": True,
                "isEditMode": False,
                "hasClient": _studio_has_client(latest_state),
                "baselineLineCount": len(baseline_lines),
                "baselineAvailable": baseline_ok,
                "rawState": latest_state,
            },
            "summary": (
                "已启动 Roblox Studio 试玩并确认进入运行态（已记录本次试玩基线日志）。"
                if baseline_ok
                else "已启动 Roblox Studio 试玩并确认进入运行态（注意：启动前基线日志不可用，后续 Output 验证将标记为未完成）。"
            ),
        }

    # action == "stop"
    if not playing_now and edit_now:
        if isinstance(sess, dict):
            sess["active"] = False
            sess["lifecycle"] = "EDIT"
        edit_bound = await _rebind_edit_after_stop(agent, bridge, ctx)
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "target": studio_id,
            "data": {
                "studioId": studio_id,
                "lifecycle": "EDIT",
                "isPlaying": False,
                "isEditMode": True,
                "editBound": edit_bound,
                "alreadyStopped": True,
            },
            "summary": "Studio 当前已处于 Edit 编辑态，无需停止试玩。",
        }

    if not isinstance(sess, dict) or sess.get("owner") != "agent":
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "USER_PLAYTEST_SESSION_PROTECTED",
            "target": studio_id,
            "data": {"studioId": studio_id, "owner": "user", "isPlaying": playing_now},
            "summary": "当前试玩会话由用户手动启动，Agent 禁止自动停止用户试玩。",
        }

    sess_sid = str(sess.get("sessionId") or "")
    cur_sid = str(ctx.get("sessionId") or "")
    sess_pid = str(sess.get("projectId") or "")
    cur_pid = str(ctx.get("projectId") or "")
    if (sess_sid and cur_sid and sess_sid != cur_sid) or (sess_pid and cur_pid and sess_pid != cur_pid):
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "PLAYTEST_SESSION_OWNERSHIP_MISMATCH",
            "target": studio_id,
            "data": {"studioId": studio_id, "owner": sess.get("owner"), "isPlaying": playing_now},
            "summary": "当前试玩会话属于其他工程或会话，已拒绝跨会话停止。",
        }

    sess["lifecycle"] = "STOPPING"
    await bridge.start_stop_play(False, studio_id=studio_id)
    restored, latest_state = await _poll_studio_state(
        bridge,
        studio_id,
        _is_edit_state,
        timeout_sec=timeout_sec,
        poll_interval=poll_interval,
    )
    if not restored:
        sess["lifecycle"] = "UNKNOWN"
        sess["active"] = True
        ctx["studioEditBound"] = False
        ctx["studioMode"] = "UNKNOWN"
        return {
            "ok": False,
            "verified": False,
            "mutated": True,
            "status": "unknown",
            "code": "EDIT_MODE_NOT_CONFIRMED",
            "target": studio_id,
            "data": {
                "studioId": studio_id,
                "lifecycle": "UNKNOWN",
                "isPlaying": _is_playing_state(latest_state),
                "isEditMode": False,
                "editModeConfirmed": False,
                "rawState": latest_state,
            },
            "summary": "已发送停止试玩请求，但尚未确认恢复 Edit 编辑态，已锁定脚本写入。",
        }

    sess["active"] = False
    sess["lifecycle"] = "EDIT"
    sess["stoppedAt"] = time.time()
    edit_bound = await _rebind_edit_after_stop(agent, bridge, ctx)
    return {
        "ok": True,
        "verified": True,
        "mutated": True,
        "target": studio_id,
        "data": {
            "studioId": studio_id,
            "owner": "agent",
            "lifecycle": "EDIT",
            "isPlaying": False,
            "isEditMode": True,
            "editModeConfirmed": True,
            "editBound": edit_bound,
            "rawState": latest_state,
        },
        "summary": "已停止 Agent 启动的试玩会话，并确认 Studio 已恢复 Edit 编辑态。",
    }


async def _do_output(agent, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    bridge = getattr(agent, "studio_bridge", None)
    studio_id = str(ctx.get("studioId") or "").strip()
    if bridge is None or not studio_id:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "STUDIO_UNAVAILABLE",
            "data": {"outputAvailable": False, "verificationComplete": False},
            "summary": "Studio 未绑定或不可用，无法读取 Output 日志（验证未完成）。",
        }

    sessions = _session_store(agent)
    sess = sessions.get(studio_id)
    was_playing = isinstance(sess, dict) and sess.get("lifecycle") == "PLAYING"
    ok_read, all_lines, err_msg = await _safe_read_console(bridge, studio_id)
    if not ok_read:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "OUTPUT_UNAVAILABLE",
            "data": {
                "studioId": studio_id,
                "outputAvailable": False,
                "verificationComplete": False,
                "error": err_msg,
            },
            "summary": f"Studio Output 不可用（{err_msg}），运行时报错验证未完成，不能判定无报错。",
        }

    # An observation may span a stop/restart. Never advance another session's cursor.
    # A live playtest may span multiple agent turns within the same chat.
    owns_live_run = (
        was_playing
        and sessions.get(studio_id) is sess
        and sess.get("active") is True
        and sess.get("lifecycle") == "PLAYING"
        and sess.get("owner") == "agent"
        and all(sess.get(k) and sess[k] == ctx.get(k) for k in ("projectId", "sessionId"))
    )
    if not owns_live_run:
        sess = {}  # Isolated raw diagnostics. No shared baseline or cursor.

    reset_cursor = bool(args.get("resetCursor", False))
    include_pre = bool(args.get("includePreExisting", False))
    max_lines = max(10, min(200, int(args.get("maxLines") or 80)))

    baseline_lines = list(sess.get("baselineLines") or [])
    pre_baseline_lines = list(sess.get("preResetBaselineLines") or baseline_lines)
    start_marker = str(sess.get("startMarker") or "")

    if start_marker:
        marker_idx = -1
        for i in range(len(all_lines) - 1, -1, -1):
            if start_marker in all_lines[i]:
                marker_idx = i
                break
        if marker_idx >= 0:
            run_new_lines = [ln for ln in all_lines[marker_idx + 1 :] if "__GC_PLAY_START_" not in ln]
            run_buffer_reset = False
        else:
            # Marker vanished -> Roblox Studio cleared/reset Output on Play start.
            run_new_lines = [ln for ln in all_lines if "__GC_PLAY_START_" not in ln]
            run_buffer_reset = True
            sess["consoleBufferReset"] = True
        prev_run_delta = [] if (reset_cursor or not sess.get("hasReadInRun")) else list(sess.get("lastRunDeltaLines") or [])
        incremental_lines, _ = _diff_playtest_lines(prev_run_delta, run_new_lines)
        sess["lastRunDeltaLines"] = list(run_new_lines)
        sess["hasReadInRun"] = True
    else:
        prev_cursor_lines = list(baseline_lines if reset_cursor else (sess.get("lastReadLines") or baseline_lines))
        run_new_lines, run_buffer_reset = _diff_playtest_lines(baseline_lines, all_lines)
        if run_buffer_reset:
            if baseline_lines and not sess.get("preResetBaselineLines"):
                sess["preResetBaselineLines"] = list(baseline_lines)
            sess["baselineLines"] = []
            sess["consoleBufferReset"] = True
            pre_baseline_lines = list(sess.get("preResetBaselineLines") or baseline_lines)
            incremental_lines, _ = _diff_playtest_lines(
                [] if reset_cursor else prev_cursor_lines,
                all_lines,
            )
        else:
            incremental_lines, _ = _diff_playtest_lines(prev_cursor_lines, all_lines)
    sess["lastReadLines"] = list(all_lines)

    pre_errors, pre_warnings, _ = _parse_console_diagnostics(pre_baseline_lines)
    run_errors, run_warnings, _ = _parse_console_diagnostics(run_new_lines)
    inc_errors, inc_warnings, _ = _parse_console_diagnostics(incremental_lines)
    run_stacks = _extract_stack_traces(run_new_lines)
    inc_stacks = _extract_stack_traces(incremental_lines)

    baseline_available = bool(sess.get("baselineAvailable", False))
    marker_confirmed = bool(sess.get("markerConfirmed", bool(start_marker)))
    if not baseline_available:
        run_boundary_confirmed = False
    elif marker_confirmed:
        run_boundary_confirmed = True
    elif not pre_baseline_lines:
        run_boundary_confirmed = True
    elif not run_buffer_reset and len(run_new_lines) > 0:
        run_boundary_confirmed = True
    else:
        run_boundary_confirmed = False
    verification_complete = baseline_available and run_boundary_confirmed

    data: dict[str, Any] = {
        "studioId": studio_id,
        "outputAvailable": True,
        "verificationComplete": verification_complete,
        "outputScope": "active_playtest" if owns_live_run else "unscoped_console",
        "baselineAvailable": baseline_available,
        "markerConfirmed": marker_confirmed,
        "runBoundaryConfirmed": run_boundary_confirmed,
        "consoleBufferReset": bool(run_buffer_reset or sess.get("consoleBufferReset", False)),
        "totalLineCount": len(all_lines),
        "runDeltaLineCount": len(run_new_lines),
        "incrementalLineCount": len(incremental_lines),
        "preExistingErrorCount": len(pre_errors),
        "preExistingWarningCount": len(pre_warnings),
        "newErrorCount": len(run_errors),
        "newWarningCount": len(run_warnings),
        "incrementalErrorCount": len(inc_errors),
        "incrementalWarningCount": len(inc_warnings),
        "newErrors": run_errors,
        "newWarnings": run_warnings,
        "incrementalErrors": inc_errors,
        "incrementalWarnings": inc_warnings,
        "stackTraces": run_stacks,
        "incrementalStackTraces": inc_stacks,
        "deltaLines": incremental_lines[-max_lines:],
        "runDeltaLines": run_new_lines[-max_lines:],
    }
    if include_pre:
        data["preExistingErrors"] = pre_errors
        data["preExistingWarnings"] = pre_warnings

    if verification_complete:
        summary = (
            f"已读取 Studio Output 增量日志：本次试玩新增 {len(run_new_lines)} 行，"
            f"新增错误 {len(run_errors)} 条、新增警告 {len(run_warnings)} 条"
            f"（历史已有错误 {len(pre_errors)} 条已隔离）。"
        )
    elif not owns_live_run:
        summary = (
            f"已读取 Studio Output 原始日志（共 {len(all_lines)} 行，检测到错误 {len(run_errors)} 条）。"
            "当前会话没有可核验的活动试玩，日志可能来自历史运行，不能证明本次修复已通过。"
        )
    elif not baseline_available:
        summary = (
            f"已读取 Studio Output 原始日志（共 {len(all_lines)} 行，检测到错误 {len(run_errors)} 条），"
            "但试玩启动前缺少基线日志，无法区分历史与本次新增报错，运行时验证未完成。"
        )
    else:
        summary = (
            f"已读取 Studio Output 原始日志（共 {len(all_lines)} 行），"
            "但试玩启动标记未确认且日志与基线无明确新增边界（可能发生清空后重复报错），无法确认本次试玩零报错。"
        )
    return {
        "ok": True,
        "verified": verification_complete,
        "mutated": False,
        "target": studio_id,
        "data": data,
        "summary": summary,
    }


async def cleanup_agent_playtest(agent, run_id: str, *, timeout_sec: float = 5.0) -> list[dict[str, Any]]:
    """Stop any still-running or starting Playtest session owned by this agent run on cancel/timeout/error."""
    if not run_id:
        return []
    bridge = getattr(agent, "studio_bridge", None)
    if bridge is None:
        return []
    sessions = _session_store(agent)
    cleaned: list[dict[str, Any]] = []
    for studio_id, sess in list(sessions.items()):
        if not isinstance(sess, dict):
            continue
        lifecycle = str(sess.get("lifecycle") or "").upper()
        is_tracked = bool(sess.get("active")) or lifecycle in ("STARTING", "PLAYING", "STOPPING", "UNKNOWN")
        if sess.get("owner") != "agent" or sess.get("runId") != run_id or not is_tracked:
            continue
        try:
            cur_state = await bridge.get_studio_state(studio_id=studio_id)
            if _is_edit_state(cur_state) and lifecycle != "STARTING":
                sess["active"] = False
                sess["lifecycle"] = "EDIT"
                continue
            if _is_playing_state(cur_state) or not _is_edit_state(cur_state):
                sess["lifecycle"] = "STOPPING"
                await bridge.start_stop_play(False, studio_id=studio_id)
                restored, _ = await _poll_studio_state(
                    bridge,
                    studio_id,
                    _is_edit_state,
                    timeout_sec=timeout_sec,
                    poll_interval=0.1,
                )
                sess["active"] = not restored
                sess["lifecycle"] = "EDIT" if restored else "UNKNOWN"
                cleaned.append({"studioId": studio_id, "restoredEditMode": restored, "lifecycle": sess["lifecycle"]})
            else:
                sess["active"] = False
                sess["lifecycle"] = "EDIT"
        except Exception as exc:
            sess["lifecycle"] = "UNKNOWN"
            cleaned.append({"studioId": studio_id, "restoredEditMode": False, "lifecycle": "UNKNOWN", "error": str(exc)[:160]})
    return cleaned


async def invoke(agent, name: str, args: dict[str, Any] | None, ctx: dict[str, Any]) -> dict[str, Any]:
    raw_args = args if isinstance(args, dict) else {}
    if name == "playtest.control":
        return await _do_control(agent, raw_args, ctx)
    if name == "playtest.output":
        return await _do_output(agent, raw_args, ctx)
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "code": "UNKNOWN_TOOL",
        "summary": f"未知试玩工具：{name}",
        "data": {},
    }
