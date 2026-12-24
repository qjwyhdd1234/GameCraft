"""Persistent stdio MCP bridge to local Roblox StudioMCP.exe (zero-tunnel local IPC)."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import time
from typing import Any
import uuid

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent, TextContent

STUDIO_READ_TOOLS = frozenset(
    {
        "list_roblox_studios",
        "get_studio_state",
        "search_game_tree",
        "inspect_instance",
        "script_read",
        "script_search",
        "script_grep",
        "get_console_output",
        "screen_capture",
        "video_capture",
        "list_roblox_skills",
        "get_roblox_skill",
        "list_plugin_actions",
        "wait_job_finished",
        "list_place",
        "search_asset",
    }
)


_UNREACHABLE_RE = re.compile(
    r"(?:^|\n)\s*(?:\[Luau Error\]\s*)?(?:"
    r"Network action .+?\bsent to\b.+?\bfailed\b|"
    r"Target is not reachable|"
    r"DMN_ID_EDIT failed|"
    r"Place is not open|"
    r"Disconnected due to\b|"
    r"Lost connection to the game server"
    r")",
    flags=re.IGNORECASE,
)
_PARSE_FAILURE_RE = re.compile(
    r"(?:^|\n)\s*(?:\[Luau Error\]\s*)?(?:"
    r"AssistantBridge/RunCodeAsync:\s*Failed to parse command code|"
    r"Failed to parse command code"
    r")",
    flags=re.IGNORECASE,
)
_DEAD_STATE_TOKENS = ("place is not open", "disconnected", "lost connection", "unavailable")


def is_studio_reachable(entry: Any) -> bool:
    """Return True only when a list_roblox_studios entry represents a live, reachable Studio place."""
    if not isinstance(entry, dict):
        return False
    if not str(entry.get("id") or "").strip():
        return False
    if entry.get("responsive") is False:
        return False
    mode = str(entry.get("mode") or "").strip()
    mode_low = mode.lower()
    if mode_low in {"unavailable", "disconnected", "closed", "none"}:
        return False
    state_low = str(entry.get("state") or entry.get("status") or "").strip().lower()
    if any(tok in mode_low or tok in state_low for tok in _DEAD_STATE_TOKENS):
        return False
    # Reject ghost/launcher entries where every place identity field is absent/null.
    name = str(entry.get("name") or "").strip()
    file_name = str(entry.get("file") or entry.get("placeName") or "").strip()
    place_id = entry.get("placeId")
    has_identity = bool(name or file_name or (place_id not in (None, "", 0, "0")))
    if not has_identity:
        return False
    return True


_CONSOLE_WARN_MARKER_START = "@@GAS_WARN_ENV@@"
_CONSOLE_WARN_MARKER_END = "@@END_GAS_WARN_ENV@@"
_CONSOLE_WARN_RE = re.compile(
    r"@@GAS_WARN_ENV@@(.*?)@@END_GAS_WARN_ENV@@",
    flags=re.DOTALL,
)
_LUAU_DIRECTIVE_RE = re.compile(r"^\s*--!")


def wrap_luau_with_warn_capture(script: str) -> tuple[str, bool]:
    """Wrap Luau code so warn(...) calls are forwarded to Studio console AND returned in an envelope.

    Roblox StudioMCP's ExecuteLuau.loadCode drops stdout print(...) output and only returns the
    chunk's return value, so warnings are bundled into @@GAS_WARN_ENV@@...@@END_GAS_WARN_ENV@@
    when #__gas_warns > 0. Uses pcall(JSONEncode) fallback for non-JSON-safe values (Instance,
    Vector3, CFrame). When #__gas_warns == 0, returns original values untouched.
    """
    src = str(script or "")
    stripped = src.strip()
    if not stripped:
        return src, False
    # Only wrap when warn(...) is actually referenced (zero overhead & zero risk otherwise).
    if not re.search(r"\bwarn\s*\(", src):
        return src, False
    # Preserve leading --!strict / --!native / --!optimize directives (must stay at top of chunk).
    first_nonempty = next((ln for ln in src.splitlines() if ln.strip()), "")
    if _LUAU_DIRECTIVE_RE.match(first_nonempty):
        return src, False
    wrapped = (
        "local __gas_real_warn = warn\n"
        "local __gas_warns = {}\n"
        "local function __gas_warn(...)\n"
        "  local __gas_parts = {}\n"
        "  for __gas_i = 1, select('#', ...) do\n"
        "    table.insert(__gas_parts, tostring(select(__gas_i, ...)))\n"
        "  end\n"
        "  local __gas_msg = table.concat(__gas_parts, ' ')\n"
        "  if #__gas_warns < 20 then table.insert(__gas_warns, string.sub(__gas_msg, 1, 300)) end\n"
        "  __gas_real_warn(...)\n"
        "end\n"
        "local __gas_res = table.pack((function(warn)\n"
        f"{src}\n"
        "end)(__gas_warn))\n"
        "if #__gas_warns > 0 then\n"
        "  local __gas_hs = game:GetService('HttpService')\n"
        "  local __gas_ok, __gas_json = pcall(function()\n"
        "    return __gas_hs:JSONEncode({warnings = __gas_warns, n = __gas_res.n, value = __gas_res[1]})\n"
        "  end)\n"
        "  if not __gas_ok then\n"
        "    __gas_json = __gas_hs:JSONEncode({warnings = __gas_warns, n = __gas_res.n, value = tostring(__gas_res[1])})\n"
        "  end\n"
        f'  return "{_CONSOLE_WARN_MARKER_START}" .. __gas_json .. "{_CONSOLE_WARN_MARKER_END}"\n'
        "end\n"
        "return table.unpack(__gas_res, 1, __gas_res.n)"
    )
    return wrapped, True


def unwrap_warn_envelope(raw: Any) -> tuple[Any, list[str], bool]:
    """Unwrap @@GAS_WARN_ENV@@...@@END_GAS_WARN_ENV@@ return envelope.

    Returns (unwrapped_value, warnings, matched_envelope).
    If the inner value is a JSON string representing a dict/list (e.g. '{"ok":false}'),
    leaves strings returned directly by Luau untouched unless they were already decoded by Studio.
    """
    if not isinstance(raw, str):
        return raw, [], False
    if _CONSOLE_WARN_MARKER_START not in raw or _CONSOLE_WARN_MARKER_END not in raw:
        return raw, [], False
    m = _CONSOLE_WARN_RE.search(raw)
    if not m:
        return raw, [], False
    try:
        env = json.loads(m.group(1).strip())
    except ValueError:
        return raw, [], False
    if not isinstance(env, dict):
        return raw, [], False
    warnings = [str(x).strip() for x in (env.get("warnings") or []) if str(x).strip()]
    n = env.get("n")
    if n == 0:
        return None, warnings, True
    val = env.get("value")
    return val, warnings, True


def _extract_console_warnings_from_text(text: str) -> tuple[str, list[str]]:
    """Compat helper delegating to unwrap_warn_envelope."""
    val, warnings, matched = unwrap_warn_envelope(text)
    if not matched:
        return text, []
    if val is None:
        return "", warnings
    return (val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)), warnings


def _detect_bridge_text_error(text: str) -> tuple[str, str] | None:
    """Detect Roblox MCP network/unreachable or command-parse failure envelopes in plain text responses."""
    raw = str(text or "").strip()
    if not raw:
        return None
    if _UNREACHABLE_RE.search(raw):
        return "studio_unreachable", raw
    if _PARSE_FAILURE_RE.search(raw):
        return "luau_parse_error", raw
    return None


def find_studio_mcp_command() -> tuple[str, list[str]]:
    """Locate StudioMCP binary cross-platform (Windows StudioMCP.exe / macOS / mcp_config.json)."""
    env_bin = os.environ.get("ROBLOX_STUDIO_MCP_EXE")
    if env_bin and os.path.isfile(env_bin):
        return env_bin, []

    which_bin = shutil.which("StudioMCP") or shutil.which("StudioMCP.exe")
    if which_bin:
        return which_bin, []

    mcp_cfg = Path.home() / ".gemini" / "config" / "mcp_config.json"
    try:
        if mcp_cfg.is_file():
            servers = json.loads(mcp_cfg.read_text(encoding="utf-8")).get("mcpServers", {})
            rs = servers.get("Roblox_Studio")
            if isinstance(rs, dict) and isinstance(rs.get("command"), str):
                cmd = os.path.expandvars(os.path.expanduser(rs["command"]))
                args = [os.path.expandvars(os.path.expanduser(str(a))) for a in (rs.get("args") or [])]
                if os.path.isabs(cmd) and os.path.isfile(cmd):
                    return cmd, args
                if cmd in {"cmd.exe", "sh", "bash"} and args:
                    return cmd, args
    except (OSError, ValueError, TypeError):
        pass

    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        bat = Path(local_app) / "Roblox" / "mcp.bat" if local_app else None
        if bat and bat.is_file():
            text = bat.read_text(encoding="utf-8", errors="ignore")
            for match in re.finditer(r'"([^"]*StudioMCP\.exe)"', text, flags=re.IGNORECASE):
                cand = match.group(1)
                if "%" not in cand and os.path.isfile(cand):
                    return cand, []
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Roblox\RobloxStudio") as key:
                content_folder, _ = winreg.QueryValueEx(key, "ContentFolder")
                cand = (Path(content_folder).parent / "StudioMCP.exe").resolve()
                if cand.is_file():
                    return str(cand), []
        except OSError:
            pass
        if bat and bat.is_file():
            return "cmd.exe", ["/c", str(bat)]

    if sys.platform == "darwin":
        for cand in (
            Path("/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP"),
            Path("/Applications/RobloxStudio.app/Contents/MacOS/rbx-studio-mcp"),
            Path.home() / "Applications" / "RobloxStudio.app" / "Contents" / "MacOS" / "StudioMCP",
            Path.home() / "Applications" / "RobloxStudio.app" / "Contents" / "MacOS" / "rbx-studio-mcp",
        ):
            try:
                if cand.is_file():
                    return str(cand), []
            except OSError:
                continue
        mcp_sh = Path.home() / "Library" / "Application Support" / "Roblox" / "mcp.sh"
        try:
            if mcp_sh.is_file():
                return "sh", [str(mcp_sh)]
        except OSError:
            pass

    raise FileNotFoundError(
        "Roblox Studio MCP binary (StudioMCP.exe) not found. Open Roblox Studio with MCP enabled or set ROBLOX_STUDIO_MCP_EXE."
    )


def _luau_long_quote(text: str) -> str:
    eq_count = 2
    while (
        f"]{'=' * eq_count}]" in text
        or f"[{'=' * eq_count}[" in text
        or text.endswith(f"]{'=' * eq_count}")
        or text.endswith("]")
        and f"{text}]{'=' * eq_count}]".count(f"]{'=' * eq_count}]") > 1
    ):
        eq_count += 1
    eq = "=" * eq_count
    prefix = "\n" if text.startswith(("\n", "\r")) else ""
    return f"[{eq}[{prefix}{text}]{eq}]"


def build_luau_sync_script(entries: list[dict[str, str]]) -> str:
    """Build deterministic Edit-mode Luau that creates missing Folders and writes Script sources."""
    lines = [
        "local ChangeHistoryService = game:GetService('ChangeHistoryService')",
        "local ScriptEditorService = game:GetService('ScriptEditorService')",
        "local rec = ChangeHistoryService:TryBeginRecording('GameCraftSync')",
        "local results = {}",
        "local function ensurePath(parts, className)",
        "  local cur = game:GetService(parts[1])",
        "  for i = 2, #parts - 1 do",
        "    local child = cur:FindFirstChild(parts[i])",
        "    if not child then",
        "      child = Instance.new('Folder')",
        "      child.Name = parts[i]",
        "      child.Parent = cur",
        "    end",
        "    cur = child",
        "  end",
        "  local leafName = parts[#parts]",
        "  local leaf = cur:FindFirstChild(leafName)",
        "  local created = false",
        "  if leaf and leaf.ClassName ~= className then leaf:Destroy(); leaf = nil end",
        "  if not leaf then",
        "    leaf = Instance.new(className)",
        "    leaf.Name = leafName",
        "    leaf.Parent = cur",
        "    created = true",
        "  end",
        "  return leaf, created",
        "end",
        "local syncOk, syncErr = pcall(function()",
    ]
    for entry in entries:
        raw = entry["target_container"].strip().replace("\\", "/").replace("/", ".")
        parts = [p.strip() for p in raw.split(".") if p.strip()]
        if parts and parts[0] == "game":
            parts = parts[1:]
        parts_lit = ", ".join(json.dumps(p) for p in parts)
        class_lit = json.dumps(entry["instance_type"])
        source_lit = _luau_long_quote(entry["source"])
        lines.extend(
            [
                "  do",
                f"    local parts = {{{parts_lit}}}",
                f"    local inst, created = ensurePath(parts, {class_lit})",
                f"    local src = {source_lit}",
                "    local ok = pcall(function() ScriptEditorService:UpdateSourceAsync(inst, function() return src end) end)",
                "    if not ok then inst.Source = src end",
                "    table.insert(results, {path = table.concat(parts, '.'), className = inst.ClassName, created = created, bytes = #inst.Source})",
                "  end",
            ]
        )
    lines.extend(
        [
            "end)",
            "if rec then",
            "  ChangeHistoryService:FinishRecording(rec, syncOk and Enum.FinishRecordingOperation.Commit or Enum.FinishRecordingOperation.Cancel)",
            "end",
            "if not syncOk then error(tostring(syncErr)) end",
            "return game:GetService('HttpService'):JSONEncode(results)",
        ]
    )
    return "\n".join(lines)


class StudioBridge:
    """Persistent daemon-thread stdio MCP client for StudioMCP.exe."""

    supports_spatial_diff: bool = True

    def __init__(self, command_finder=find_studio_mcp_command):
        self._command_finder = command_finder
        self._thread_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._closing = False
        self._pending_futures: set[concurrent.futures.Future] = set()
        self._session_owner_task: asyncio.Task[Any] | None = None
        self._session_close_ev: asyncio.Event | None = None
        self._session: ClientSession | None = None
        self._cached_tools: list[dict[str, Any]] | None = None
        self._cached_studios: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self._op_lock: asyncio.Lock | None = None
        self._last_console_warnings: list[str] = []

    def consume_last_console_warnings(self) -> list[str]:
        """Return and clear console warn(...) messages captured by the last execute_luau call."""
        out = list(self._last_console_warnings)
        self._last_console_warnings = []
        return out

    def has_live_connection(self) -> bool:
        return bool(
            self._session is not None
            and self._session_owner_task is not None
            and not self._session_owner_task.done()
        )

    def _ensure_worker_loop(self) -> asyncio.AbstractEventLoop:
        with self._thread_lock:
            if self._closing:
                raise RuntimeError("StudioBridge is shutting down")
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return self._loop
            self._ready.clear()

            def _runner():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._op_lock = asyncio.Lock()
                self._ready.set()
                try:
                    loop.run_forever()
                finally:
                    # Resolve any unfinished futures so callers never hang forever on close()
                    for cf in list(self._pending_futures):
                        if not cf.done():
                            cf.set_exception(RuntimeError("StudioBridge worker loop stopped"))
                    self._pending_futures.clear()
                    try:
                        loop.run_until_complete(loop.shutdown_asyncgens())
                    except Exception:
                        pass
                    loop.close()

            t = threading.Thread(target=_runner, name="GAS-StudioMCP", daemon=True)
            t.start()
            self._thread = t
            # Wait inside lock so concurrent callers never double-spawn GAS-StudioMCP threads
            self._ready.wait(timeout=10)
            assert self._loop is not None
            return self._loop

    async def _run_on_worker(self, coro_fn):
        loop = self._ensure_worker_loop()
        cfut: concurrent.futures.Future = concurrent.futures.Future()
        self._pending_futures.add(cfut)
        worker_task_holder: list[asyncio.Task[Any]] = []

        async def _dispatch():
            try:
                assert self._op_lock is not None
                async with self._op_lock:
                    res = await coro_fn()
                if not cfut.done():
                    cfut.set_result(res)
            except BaseException as exc:
                if not cfut.done():
                    cfut.set_exception(exc)
            finally:
                self._pending_futures.discard(cfut)

        def _schedule():
            if loop.is_closed():
                if not cfut.done():
                    cfut.set_exception(RuntimeError("StudioBridge loop closed"))
                self._pending_futures.discard(cfut)
                return
            t = asyncio.ensure_future(_dispatch(), loop=loop)
            worker_task_holder.append(t)

        try:
            loop.call_soon_threadsafe(_schedule)
        except RuntimeError as exc:
            self._pending_futures.discard(cfut)
            raise RuntimeError("StudioBridge worker loop is not running") from exc
        try:
            return await asyncio.wrap_future(cfut)
        except asyncio.CancelledError:
            def _cancel_worker():
                if worker_task_holder and not worker_task_holder[0].done():
                    worker_task_holder[0].cancel()
            try:
                loop.call_soon_threadsafe(_cancel_worker)
            except RuntimeError:
                pass
            raise

    async def _ensure_session_on_worker(self) -> ClientSession:
        if self._session is not None and self._session_owner_task is not None and not self._session_owner_task.done():
            return self._session
        await self._reset_unlocked()
        cmd, args = self._command_finder()
        params = StdioServerParameters(command=cmd, args=args)
        ready_ev = asyncio.Event()
        close_ev = asyncio.Event()
        init_err: list[BaseException] = []
        session_box: list[ClientSession] = []

        async def _owner():
            # Enter & exit anyio stdio_client + ClientSession inside ONE dedicated task to prevent cross-task cancel-scope errors & StudioMCP.exe leaks!
            stack = AsyncExitStack()
            try:
                errlog = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
                read, write = await stack.enter_async_context(stdio_client(params, errlog=errlog))
                session = await stack.enter_async_context(ClientSession(read, write))
                await asyncio.wait_for(session.initialize(), timeout=20)
                session_box.append(session)
                ready_ev.set()
                await close_ev.wait()
            except BaseException as exc:
                if not ready_ev.is_set():
                    init_err.append(exc)
                    ready_ev.set()
            finally:
                try:
                    await stack.aclose()
                except BaseException:
                    pass

        owner_task = asyncio.create_task(_owner())
        self._session_owner_task = owner_task
        self._session_close_ev = close_ev
        await ready_ev.wait()
        if init_err or not session_box:
            await self._reset_unlocked()
            raise init_err[0] if init_err else RuntimeError("StudioMCP session failed to initialize")
        self._session = session_box[0]
        return self._session

    async def _reset_unlocked(self) -> None:
        self._session = None
        self._cached_tools = None
        self._cached_studios = (0.0, [])
        close_ev = self._session_close_ev
        owner_task = self._session_owner_task
        self._session_close_ev = None
        self._session_owner_task = None
        if close_ev is not None:
            close_ev.set()
        if owner_task is not None and not owner_task.done():
            try:
                await asyncio.wait_for(owner_task, timeout=4.0)
            except BaseException:
                owner_task.cancel()
                try:
                    await asyncio.wait_for(owner_task, timeout=1.5)
                except BaseException:
                    pass

    async def close(self) -> None:
        with self._thread_lock:
            loop = self._loop
            thread = self._thread
        if loop is None or thread is None or not thread.is_alive():
            self._session = None
            return
        try:
            await self._run_on_worker(self._reset_unlocked)
        except Exception:
            pass
        finally:
            with self._thread_lock:
                self._closing = True
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                pass
            thread.join(timeout=5)
            with self._thread_lock:
                self._loop = None
                self._thread = None
                self._op_lock = None
                self._closing = False

    async def _with_retry_on_worker(self, fn, *, allow_retry: bool = True, reset_on_timeout: bool = True):
        last_exc: Exception | None = None
        attempts = 2 if allow_retry else 1
        for attempt in range(attempts):
            try:
                session = await self._ensure_session_on_worker()
                return await fn(session)
            except Exception as exc:
                last_exc = exc
                is_timeout = isinstance(exc, (asyncio.TimeoutError, TimeoutError))
                # Do not kill the live StudioMCP worker when a slow write/save_place times out
                if not is_timeout or reset_on_timeout:
                    await self._reset_unlocked()
                if attempt + 1 >= attempts:
                    break
        assert last_exc is not None
        raise last_exc

    async def list_tools(self, refresh: bool = False) -> list[dict[str, Any]]:
        if self._cached_tools is not None and not refresh:
            return self._cached_tools

        async def _job():
            async def _op(session: ClientSession):
                res = await asyncio.wait_for(session.list_tools(), timeout=15)
                return [
                    {
                        "name": t.name,
                        "description": t.description or "",
                        "inputSchema": getattr(t, "inputSchema", None) or getattr(t, "input_schema", None) or {},
                        "readOnly": t.name in STUDIO_READ_TOOLS,
                    }
                    for t in res.tools
                ]

            self._cached_tools = await self._with_retry_on_worker(_op)
            return self._cached_tools

        return await self._run_on_worker(_job)

    async def call_raw(self, tool_name: str, arguments: dict[str, Any] | None = None, *, timeout: float = 60.0):
        args = dict(arguments or {})
        is_read_only = tool_name in STUDIO_READ_TOOLS

        async def _job():
            async def _op(session: ClientSession):
                return await asyncio.wait_for(session.call_tool(tool_name, args), timeout=timeout)

            return await self._with_retry_on_worker(_op, allow_retry=is_read_only, reset_on_timeout=is_read_only)

        return await self._run_on_worker(_job)

    async def list_studios(self, poll_attempts: int = 8, poll_delay: float = 0.35, *, use_cache_ttl: float = 0.0) -> list[dict[str, Any]]:
        now = time.monotonic()
        if use_cache_ttl > 0.0 and self._cached_studios[1] and (now - self._cached_studios[0] <= use_cache_ttl):
            return list(self._cached_studios[1])
        for idx in range(poll_attempts):
            res = await self.call_raw("list_roblox_studios", {}, timeout=12)
            parsed = decode_text_result(res)
            found = parsed.get("studios", []) if isinstance(parsed, dict) else []
            if found:
                self._cached_studios = (time.monotonic(), list(found))
                return found
            if idx + 1 < poll_attempts:
                await asyncio.sleep(poll_delay)
        self._cached_studios = (0.0, [])
        return []

    async def resolve_studio_id(self, explicit_id: str | None = None, target_place: str | None = None) -> tuple[str, dict[str, Any]]:
        studios = await self.list_studios(use_cache_ttl=2.5)
        if not studios:
            studios = await self.list_studios(poll_attempts=4, poll_delay=0.3, use_cache_ttl=0.0)
        if not studios:
            raise RuntimeError("未检测到已连接的 Roblox Studio，请先打开 place1.rbxl 并开启 Studio Assistant/MCP。")
        if explicit_id:
            for st in studios:
                if st.get("id") == explicit_id:
                    return explicit_id, st
            # Refresh once before refusing so we never silently mutate the wrong open Studio place
            studios = await self.list_studios(poll_attempts=2, poll_delay=0.2, use_cache_ttl=0.0)
            for st in studios:
                if st.get("id") == explicit_id:
                    return explicit_id, st
            raise RuntimeError(f"指定的 Roblox Studio 实例 `{explicit_id}` 已断开或不存在，已中止操作以防误改其他场景。")
        # Studio may list idle launchers or disconnected ghost entries alongside an open place.
        # The live viewport and the workbench must resolve the same reachable instance.
        studios = [s for s in studios if is_studio_reachable(s)]
        if not studios:
            raise RuntimeError("请先在 Roblox Studio 打开一个工程。")
        if target_place and len(studios) > 1:
            target = Path(target_place).name.casefold()
            for st in studios:
                name = str(st.get("file") or st.get("name") or "").casefold()
                if target in name:
                    return st["id"], st
        return studios[0]["id"], studios[0]

    async def execute_luau(
        self,
        script: str,
        studio_id: str | None = None,
        timeout: float = 45.0,
        *,
        datamodel_type: str = "Edit",
        capture_warnings: bool = False,
    ) -> Any:
        sid, _ = await self.resolve_studio_id(studio_id)
        exec_script, wrapped = wrap_luau_with_warn_capture(script) if capture_warnings else (script, False)
        # Match StudioMCP live schema (code + datamodel_type), while falling back cleanly if older script-key binary is used.
        use_legacy_script = False
        if self._cached_tools:
            meta = next((t for t in self._cached_tools if t.get("name") == "execute_luau"), None)
            props = ((meta or {}).get("inputSchema") or {}).get("properties") or {}
            if "script" in props and "code" not in props:
                use_legacy_script = True
        args = (
            {"studio_id": sid, "script": exec_script}
            if use_legacy_script
            else {"studio_id": sid, "code": exec_script, "datamodel_type": datamodel_type}
        )
        res = await self.call_raw("execute_luau", args, timeout=timeout)
        console_warnings: list[str] = []
        decoded = decode_text_result(res)
        if wrapped:
            unwrapped_val, cw, matched_env = unwrap_warn_envelope(decoded)
            if matched_env:
                console_warnings = cw
                decoded = unwrapped_val
                if isinstance(decoded, str) and decoded.strip().startswith(("{", "[")):
                    try:
                        decoded = json.loads(decoded)
                    except ValueError:
                        pass
            elif isinstance(decoded, dict):
                for key in ("result", "output", "return_value"):
                    v = decoded.get(key)
                    if isinstance(v, str):
                        uv, cw, me = unwrap_warn_envelope(v)
                        if me:
                            console_warnings = cw
                            decoded = uv
                            break
        if wrapped and console_warnings:
            self._last_console_warnings = list(console_warnings)
        else:
            self._last_console_warnings = []
        if getattr(res, "isError", False):
            if isinstance(decoded, str):
                text_err = _detect_bridge_text_error(decoded)
                code = text_err[0] if text_err else "luau_error"
                return {
                    "ok": False,
                    "isError": True,
                    "errorCode": code,
                    "error": decoded if decoded.startswith("[Luau Error]") else f"[Luau Error] {decoded}",
                    "result": decoded,
                }
            if decoded is None:
                return {
                    "ok": False,
                    "isError": True,
                    "errorCode": "mcp_error",
                    "error": "[Luau Error] StudioMCP execute_luau returned isError=true",
                }
            if isinstance(decoded, dict):
                err_detail = str(
                    decoded.get("error")
                    or decoded.get("message")
                    or json.dumps(decoded, ensure_ascii=False)
                )
                text_err = _detect_bridge_text_error(err_detail)
                out: dict[str, Any] = {
                    "ok": False,
                    "isError": True,
                    "errorCode": text_err[0] if text_err else "luau_error",
                    "error": err_detail if err_detail.startswith("[Luau Error]") else f"[Luau Error] {err_detail}",
                    "raw": decoded,
                }
                return out
            return {
                "ok": False,
                "isError": True,
                "errorCode": "mcp_error",
                "error": f"[Luau Error] {decoded}",
            }
        if isinstance(decoded, str):
            text_err = _detect_bridge_text_error(decoded)
            if text_err:
                code, raw_text = text_err
                return {
                    "ok": False,
                    "error": raw_text,
                    "errorCode": code,
                    "result": raw_text,
                }
        elif isinstance(decoded, dict) and decoded.get("ok") is not False:
            # Inspect string error/result envelopes when StudioMCP wraps failures without isError=True
            for field in ("result", "output", "error", "message"):
                val = decoded.get(field)
                if isinstance(val, str):
                    text_err = _detect_bridge_text_error(val)
                    if text_err:
                        code, raw_text = text_err
                        return {
                            "ok": False,
                            "error": raw_text,
                            "errorCode": code,
                            "result": raw_text,
                        }
        return decoded

    async def capture_edit_viewport(self) -> bytes:
        """Read only Studio's own 3D view, without a desktop screenshot or disk file."""
        available = [s for s in await self.list_studios(poll_attempts=1, use_cache_ttl=1.5)
                     if is_studio_reachable(s)]
        if len(available) != 1 or available[0].get("mode") != "Edit":
            raise RuntimeError("请只打开一个 Studio 编辑工程")
        response = await self.call_raw("screen_capture", {
            "studio_id": available[0]["id"], "capture_id": "GameCraftViewport",
            "datamodel_type": "Edit",
        }, timeout=6.0)
        for item in getattr(response, "content", ()):
            if isinstance(item, ImageContent):
                return base64.b64decode(item.data)
        raise RuntimeError("Studio 未返回当前编辑视口")

    async def capture_image(
        self,
        save_to: Path,
        studio_id: str | None = None,
        *,
        capture_id: str | None = None,
        camera_position: list[float] | None = None,
        look_at_position: list[float] | None = None,
        datamodel_type: str | None = None,
    ) -> Path:
        sid, studio_meta = await self.resolve_studio_id(studio_id)
        mode = str((studio_meta or {}).get("mode") or "").strip().lower()
        dm = datamodel_type or ("Client" if mode in {"play", "client", "run"} else "Edit")
        args: dict[str, Any] = {
            "studio_id": sid,
            "capture_id": capture_id or f"GAS_{uuid.uuid4().hex[:8]}",
            "datamodel_type": dm,
        }
        if camera_position and len(camera_position) == 3:
            args["camera_position"] = [float(x) for x in camera_position]
        if look_at_position and len(look_at_position) == 3:
            args["look_at_position"] = [float(x) for x in look_at_position]
        res = await self.call_raw("screen_capture", args, timeout=35.0)
        for block in getattr(res, "content", ()):
            if isinstance(block, ImageContent):
                raw = base64.b64decode(block.data)
                save_to.parent.mkdir(parents=True, exist_ok=True)
                save_to.write_bytes(raw)
                return save_to
        txt = decode_text_result(res)
        if datamodel_type is None:
            alt_dm = "Client" if dm == "Edit" else "Edit"
            alt_args = dict(args, datamodel_type=alt_dm, capture_id=f"{args['capture_id']}_alt")
            res2 = await self.call_raw("screen_capture", alt_args, timeout=35.0)
            for block in getattr(res2, "content", ()):
                if isinstance(block, ImageContent):
                    raw = base64.b64decode(block.data)
                    save_to.parent.mkdir(parents=True, exist_ok=True)
                    save_to.write_bytes(raw)
                    return save_to
            txt = decode_text_result(res2) or txt
        raise RuntimeError(f"screen_capture did not return an image: {txt}")

    async def save_place(
        self,
        studio_id: str | None = None,
        *,
        notes: str = "",
        timeout: float = 90.0,
    ) -> dict[str, Any]:
        """Save the active Roblox Studio place with a generous timeout and explicit error inspection."""
        sid, _ = await self.resolve_studio_id(studio_id)
        args: dict[str, Any] = {"studio_id": sid}
        if notes:
            args["notes"] = str(notes)[:200]
        res = await self.call_raw("save_place", args, timeout=timeout)
        decoded = decode_text_result(res)
        is_err = bool(getattr(res, "isError", False))
        raw_str = decoded if isinstance(decoded, str) else json.dumps(decoded, ensure_ascii=False)
        low = raw_str.lower()
        if not is_err and any(tok in low for tok in ("target is not reachable", "dmn_id_edit", "failed to save", "error:")):
            is_err = True
        return {
            "ok": not is_err,
            "saved": not is_err,
            "raw": raw_str[:300],
            "error": raw_str[:300] if is_err else "",
        }

    async def get_studio_state(self, studio_id: str | None = None) -> Any:
        sid, _ = await self.resolve_studio_id(studio_id)
        res = await self.call_raw("get_studio_state", {"studio_id": sid}, timeout=15.0)
        return decode_text_result(res)

    async def start_stop_play(self, is_start: bool, studio_id: str | None = None) -> Any:
        sid, _ = await self.resolve_studio_id(studio_id)
        res = await self.call_raw("start_stop_play", {"studio_id": sid, "is_start": bool(is_start)}, timeout=45.0)
        return decode_text_result(res)

    async def get_console_output(self, studio_id: str | None = None) -> Any:
        sid, _ = await self.resolve_studio_id(studio_id)
        res = await self.call_raw("get_console_output", {"studio_id": sid}, timeout=15.0)
        decoded = decode_text_result(res)
        if getattr(res, "isError", False) or getattr(res, "is_error", False):
            err = decoded.get("error") or decoded.get("message") if isinstance(decoded, dict) else decoded
            return {
                "ok": False,
                "isError": True,
                "error": str(err or "get_console_output returned isError=true"),
            }
        return decoded

    async def character_navigation(
        self,
        *,
        instance_path: str = "",
        position: list[float] | None = None,
        speed_multiplier: float = 1.0,
        studio_id: str | None = None,
    ) -> Any:
        sid, _ = await self.resolve_studio_id(studio_id)
        args: dict[str, Any] = {
            "studio_id": sid,
            "datamodel_type": "Client",
            "speed_multiplier": float(speed_multiplier),
        }
        if instance_path:
            args["instance_path"] = instance_path
        elif position and len(position) == 3:
            args["x"], args["y"], args["z"] = float(position[0]), float(position[1]), float(position[2])
        res = await self.call_raw("character_navigation", args, timeout=35.0)
        return decode_text_result(res)

    async def user_keyboard_input(
        self,
        actions: list[dict[str, Any]],
        *,
        datamodel_type: str = "Client",
        studio_id: str | None = None,
    ) -> Any:
        sid, _ = await self.resolve_studio_id(studio_id)
        res = await self.call_raw(
            "user_keyboard_input",
            {"studio_id": sid, "datamodel_type": datamodel_type, "actions": actions},
            timeout=25.0,
        )
        return decode_text_result(res)

    async def open_cloud_invoke(
        self,
        *,
        endpoint: str,
        method: str = "GET",
        body: str | None = None,
        body_encoding: str | None = None,
        files: list[dict[str, str]] | None = None,
        scopes: list[str] | None = None,
        studio_id: str | None = None,
        timeout: float = 60.0,
    ) -> Any:
        """Invoke Roblox Open Cloud API via StudioMCP `open_cloud_invoke` (Studio-managed auth)."""
        sid, _ = await self.resolve_studio_id(studio_id)
        args: dict[str, Any] = {
            "studio_id": sid,
            "endpoint": endpoint,
            "method": method.upper(),
        }
        if body is not None:
            args["body"] = body
        if body_encoding:
            args["bodyEncoding"] = body_encoding
        if files:
            args["files"] = files
        if scopes:
            args["scopes"] = scopes
        res = await self.call_raw("open_cloud_invoke", args, timeout=timeout)
        decoded = decode_text_result(res)
        if getattr(res, "isError", False):
            return {"ok": False, "isError": True, "error": str(decoded or "open_cloud_invoke returned isError=true")}
        return decoded

    async def search_asset(
        self,
        *,
        query: str = "",
        asset_type: str = "",
        scope: str = "auto",
        max_results: int = 8,
        studio_id: str | None = None,
    ) -> Any:
        sid, _ = await self.resolve_studio_id(studio_id)
        args: dict[str, Any] = {
            "studio_id": sid,
            "query": str(query or ""),
            "scope": str(scope or "auto"),
            "maxResults": max(1, min(int(max_results or 8), 20)),
        }
        if asset_type:
            args["assetType"] = str(asset_type)
        res = await self.call_raw("search_asset", args, timeout=25.0)
        return decode_text_result(res)

    async def insert_asset(
        self,
        *,
        asset_id: str,
        asset_name: str = "",
        asset_type: str = "",
        parent_path: str = "",
        studio_id: str | None = None,
    ) -> Any:
        sid, _ = await self.resolve_studio_id(studio_id)
        args: dict[str, Any] = {"studio_id": sid, "assetId": str(asset_id)}
        if asset_name:
            args["assetName"] = str(asset_name)
        if asset_type:
            args["assetType"] = str(asset_type)
        if parent_path:
            args["parentPath"] = str(parent_path)
        res = await self.call_raw("insert_asset", args, timeout=45.0)
        decoded = decode_text_result(res)
        if getattr(res, "isError", False):
            raise RuntimeError(str(decoded or "insert_asset failed"))
        return decoded


def decode_text_result(result: Any) -> Any:
    """Decode StudioMCP CallToolResult text blocks into JSON or string."""
    texts = [c.text for c in getattr(result, "content", ()) if isinstance(c, TextContent)]
    joined = "\n".join(texts).strip()
    if not joined:
        return None
    try:
        parsed = json.loads(joined)
        # StudioMCP execute_luau sometimes wraps return string inside {"output": "..."} or {"result": "..."}
        if isinstance(parsed, dict):
            # Preserve explicit outer error envelopes instead of unwrapping an inner {"ok": true}
            if parsed.get("ok") is False or parsed.get("isError") is True:
                return parsed
            for key in ("result", "output", "return_value"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip().startswith(("{", "[")):
                    try:
                        return json.loads(val)
                    except ValueError:
                        pass
        return parsed
    except ValueError:
        # Handle trailing/leading log lines or multiple JSON markers non-greedily (prefer last valid marker block).
        if "@@GAS_JSON@@" in joined and "@@END_GAS_JSON@@" in joined:
            search_end = len(joined)
            while True:
                start_tag = joined.rfind("@@GAS_JSON@@", 0, search_end)
                if start_tag == -1:
                    break
                start = start_tag + len("@@GAS_JSON@@")
                end = joined.find("@@END_GAS_JSON@@", start)
                if end != -1:
                    try:
                        return json.loads(joined[start:end].strip())
                    except ValueError:
                        pass
                search_end = start_tag
        return joined
