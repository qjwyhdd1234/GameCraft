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
    if not norm:
        return False
    if _is_playing_state(norm):
        return False
    if norm.get("isEditMode") is False:
        return False
    return True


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
    if isinstance(raw, dict) and raw.get("ok") is False:
        return False, [], str(raw.get("error") or "Console output unavailable")
    return True, _extract_console_lines(raw), ""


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
            "baselineLines": [],
            "lastReadLines": [],
            "baselineAvailable": False,
        }
        sessions[studio_id] = sess
    elif not playing_now and isinstance(sess, dict) and sess.get("active"):
        sess["active"] = False

    if action == "status":
        owner = sess.get("owner") if (isinstance(sess, dict) and playing_now) else None
        norm_state = _normalize_studio_state(cur_state)
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "target": studio_id,
            "data": {
                "studioId": studio_id,
                "isPlaying": playing_now,
                "isEditMode": edit_now,
                "hasClient": _studio_has_client(norm_state),
                "owner": owner,
                "rawState": norm_state,
            },
            "summary": (
                f"Studio 当前处于试玩运行态（发起方：{owner or 'unknown'}）。"
                if playing_now
                else "Studio 当前处于 Edit 编辑态。"
            ),
        }

    if action == "start":
        if playing_now:
            owner = sess.get("owner") if isinstance(sess, dict) else "user"
            if owner != "agent":
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "code": "USER_PLAYTEST_ALREADY_RUNNING",
                    "target": studio_id,
                    "data": {"studioId": studio_id, "owner": "user", "isPlaying": True},
                    "summary": "Studio 当前已有用户手动启动的试玩会话，Agent 不接管也不强制重启。",
                }
            return {
                "ok": True,
                "verified": True,
                "mutated": False,
                "target": studio_id,
                "data": {"studioId": studio_id, "owner": "agent", "isPlaying": True, "alreadyRunning": True},
                "summary": "Agent 启动的试玩会话已在运行中。",
            }

        baseline_ok, pre_lines, baseline_err = await _safe_read_console(bridge, studio_id)
        start_marker = ""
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
                    baseline_lines = list(after_m_lines)
            except Exception:
                pass
        await bridge.start_stop_play(True, studio_id=studio_id)
        entered, latest_state = await _poll_studio_state(
            bridge,
            studio_id,
            _is_playing_state,
            timeout_sec=timeout_sec,
            poll_interval=poll_interval,
        )
        if not entered:
            return {
                "ok": False,
                "verified": False,
                "mutated": True,
                "status": "unknown",
                "code": "PLAYTEST_START_UNCONFIRMED",
                "target": studio_id,
                "data": {
                    "studioId": studio_id,
                    "isPlaying": False,
                    "rawState": latest_state,
                    "baselineAvailable": baseline_ok,
                },
                "summary": "已发送启动试玩请求，但在超时内未确认进入 Client/Server 运行态。",
            }

        sessions[studio_id] = {
            "studioId": studio_id,
            "owner": "agent",
            "runId": str(ctx.get("runId") or ""),
            "startedAt": time.time(),
            "active": True,
            "startMarker": start_marker,
            "baselineLines": list(baseline_lines),
            "preResetBaselineLines": list(pre_lines),
            "lastReadLines": list(baseline_lines),
            "lastRunDeltaLines": [],
            "hasReadInRun": False,
            "baselineAvailable": baseline_ok,
            "baselineError": baseline_err,
        }
        return {
            "ok": True,
            "verified": True,
            "mutated": True,
            "target": studio_id,
            "data": {
                "studioId": studio_id,
                "owner": "agent",
                "isPlaying": True,
                "isEditMode": False,
                "hasClient": _studio_has_client(latest_state),
                "baselineLineCount": len(baseline_lines),
                "baselineAvailable": baseline_ok,
                "rawState": latest_state,
            },
            "summary": "已启动 Roblox Studio 试玩并确认进入运行态（已记录本次试玩基线日志）。",
        }

    # action == "stop"
    if not playing_now:
        if isinstance(sess, dict):
            sess["active"] = False
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "target": studio_id,
            "data": {"studioId": studio_id, "isPlaying": False, "isEditMode": True, "alreadyStopped": True},
            "summary": "Studio 当前已处于 Edit 编辑态，无需停止试玩。",
        }

    if not isinstance(sess, dict) or sess.get("owner") != "agent":
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "code": "USER_PLAYTEST_SESSION_PROTECTED",
            "target": studio_id,
            "data": {"studioId": studio_id, "owner": "user", "isPlaying": True},
            "summary": "当前试玩会话由用户手动启动，Agent 禁止自动停止用户试玩。",
        }

    await bridge.start_stop_play(False, studio_id=studio_id)
    restored, latest_state = await _poll_studio_state(
        bridge,
        studio_id,
        _is_edit_state,
        timeout_sec=timeout_sec,
        poll_interval=poll_interval,
    )
    if not restored:
        return {
            "ok": False,
            "verified": False,
            "mutated": True,
            "status": "unknown",
            "code": "EDIT_MODE_NOT_CONFIRMED",
            "target": studio_id,
            "data": {"studioId": studio_id, "isPlaying": _is_playing_state(latest_state), "isEditMode": False, "rawState": latest_state},
            "summary": "已发送停止试玩请求，但尚未确认恢复 Edit 编辑态，请先确认后再写入脚本或场景。",
        }

    sess["active"] = False
    sess["stoppedAt"] = time.time()
    return {
        "ok": True,
        "verified": True,
        "mutated": True,
        "target": studio_id,
        "data": {
            "studioId": studio_id,
            "owner": "agent",
            "isPlaying": False,
            "isEditMode": True,
            "editModeConfirmed": True,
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

    sessions = _session_store(agent)
    sess = sessions.get(studio_id)
    if not isinstance(sess, dict):
        sess = {
            "studioId": studio_id,
            "owner": None,
            "runId": "",
            "active": False,
            "baselineLines": [],
            "lastReadLines": [],
            "baselineAvailable": False,
        }
        sessions[studio_id] = sess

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

    data: dict[str, Any] = {
        "studioId": studio_id,
        "outputAvailable": True,
        "verificationComplete": True,
        "baselineAvailable": bool(sess.get("baselineAvailable", False)),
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

    summary = (
        f"已读取 Studio Output 增量日志：本次试玩新增 {len(run_new_lines)} 行，"
        f"新增错误 {len(run_errors)} 条、新增警告 {len(run_warnings)} 条"
        f"（历史已有错误 {len(pre_errors)} 条已隔离）。"
    )
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "target": studio_id,
        "data": data,
        "summary": summary,
    }


async def cleanup_agent_playtest(agent, run_id: str, *, timeout_sec: float = 5.0) -> list[dict[str, Any]]:
    """Stop any still-running Playtest session started by this agent run on cancel/timeout/error."""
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
        if sess.get("owner") != "agent" or sess.get("runId") != run_id or not sess.get("active"):
            continue
        try:
            cur_state = await bridge.get_studio_state(studio_id=studio_id)
            if not _is_playing_state(cur_state):
                sess["active"] = False
                continue
            await bridge.start_stop_play(False, studio_id=studio_id)
            restored, _ = await _poll_studio_state(
                bridge,
                studio_id,
                _is_edit_state,
                timeout_sec=timeout_sec,
                poll_interval=0.1,
            )
            sess["active"] = not restored
            cleaned.append({"studioId": studio_id, "restoredEditMode": restored})
        except Exception as exc:
            cleaned.append({"studioId": studio_id, "restoredEditMode": False, "error": str(exc)[:160]})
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
