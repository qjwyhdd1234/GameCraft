r"""Cross-platform local Clash / Mihomo / Clash Verge Rev / ClashX controller & port discovery.

Works WITHOUT requiring the user to turn on OS "System Proxy":
- Discovers local `mixed-port` / `port` / `socks-port` + dedicated `listeners` from standard
  Clash Verge Rev / ClashX / Mihomo / FlClash config files on Windows & macOS.
- Connects to the live Mihomo/Clash External Controller over:
  1. Custom HTTP TCP URL (if configured in Settings)
  2. Windows Named Pipe (`\\.\pipe\verge-mihomo*` or configured `external-controller-pipe`)
  3. macOS Unix Domain Socket (`/tmp/verge/verge-mihomo*.sock` or configured `external-controller-unix`)
  4. Local HTTP TCP controller (`127.0.0.1:9097` / `127.0.0.1:9090`)
- Supports listing all Selector groups & nodes, instant node switching, and concurrent delay tests.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from typing import Any
from urllib.parse import quote

import httpx

_WELL_KNOWN_LOCAL_PROXY_PORTS: tuple[tuple[int, str], ...] = (
    (7897, "Clash Verge"),
    (7890, "Clash / Mihomo"),
    (7877, "Clash Plus"),
    (17877, "Mihomo (Blackbox)"),
    (10809, "v2rayN"),
    (6152, "Surge"),
    (1087, "Shadowrocket / ClashX"),
    (20171, "v2rayA"),
)

_PRIORITY_GROUP_KEYWORDS = (
    "ai",
    "openai",
    "claude",
    "gemini",
    "chatgpt",
    "节点选择",
    "手动选择",
    "选择节点",
    "proxy",
    "google",
)

_META_PROXY_NAMES = frozenset({"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE"})


def _tcp_port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.08) -> bool:
    if port <= 0 or port > 65535:
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            return s.connect_ex((host, int(port))) == 0
    except OSError:
        return False


def _yaml_scalar(text: str, key: str) -> str:
    m = re.search(rf"^{re.escape(key)}\s*:\s*(.*)$", text, flags=re.M)
    if not m:
        return ""
    val = m.group(1).strip()
    if " #" in val:
        val = val.split(" #", 1)[0].strip()
    return val.strip("'\"")


def _parse_clash_listeners(text: str) -> list[dict[str, Any]]:
    """Extract top-level `listeners:` entries (name, port, proxy) without needing PyYAML."""
    lines = text.splitlines()
    in_listeners = False
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None

    for raw in lines:
        if re.match(r"^listeners\s*:\s*$", raw):
            in_listeners = True
            continue
        if in_listeners:
            if raw and not raw.startswith((" ", "\t", "-")):
                break
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("- "):
                if cur and cur.get("port"):
                    out.append(cur)
                cur = {}
                s = s[2:].strip()
            if cur is not None and ":" in s:
                k, v = s.split(":", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                if k == "port" and v.isdigit():
                    cur["port"] = int(v)
                elif k in ("name", "type", "listen", "proxy"):
                    cur[k] = v
    if cur and cur.get("port"):
        out.append(cur)
    return out


def _standard_clash_config_dirs() -> list[tuple[str, Path]]:
    home = Path.home()
    out: list[tuple[str, Path]] = []
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        out.extend(
            [
                ("Clash Verge Rev", appdata / "io.github.clash-verge-rev.clash-verge-rev"),
                ("Clash Verge", appdata / "clash-verge"),
                ("FlClash", appdata / "FlClash"),
                ("Clash for Windows", home / ".config" / "clash"),
                ("Mihomo", home / ".config" / "mihomo"),
            ]
        )
    elif sys.platform == "darwin":
        app_sup = home / "Library" / "Application Support"
        out.extend(
            [
                ("Clash Verge Rev", app_sup / "io.github.clash-verge-rev.clash-verge-rev"),
                ("ClashX Meta", app_sup / "com.metacubex.ClashX.meta"),
                ("ClashX", home / ".config" / "clash"),
                ("Mihomo", home / ".config" / "mihomo"),
                ("Mihomo (Blackbox)", home / ".config" / "blackbox-proxy"),
                ("FlClash", app_sup / "FlClash"),
                ("Clash Verge", app_sup / "clash-verge"),
            ]
        )
    else:
        out.extend(
            [
                ("Clash Verge Rev", home / ".local" / "share" / "io.github.clash-verge-rev.clash-verge-rev"),
                ("Mihomo", home / ".config" / "mihomo"),
                ("Clash", home / ".config" / "clash"),
            ]
        )
    return out


_LOCAL_CLIENT_CACHE: tuple[float, dict[str, Any]] = (0.0, {})


def discover_local_proxy_client(*, force: bool = False) -> dict[str, Any]:
    """Read documented local Clash/Mihomo config files + verify live loopback proxy port (5s cached)."""
    global _LOCAL_CLIENT_CACHE
    now = time.time()
    if not force and _LOCAL_CLIENT_CACHE[1] and (now - _LOCAL_CLIENT_CACHE[0] < 5.0):
        return dict(_LOCAL_CLIENT_CACHE[1])
    info: dict[str, Any] = {
        "clientName": "",
        "configDir": "",
        "mixedPort": 0,
        "httpPort": 0,
        "socksPort": 0,
        "proxyUrl": "",
        "running": False,
        "controllerTcp": "",
        "controllerPipe": "",
        "controllerUnix": "",
        "secret": "",
        "listeners": [],
    }

    fallback_info: dict[str, Any] | None = None
    for client_name, cdir in _standard_clash_config_dirs():
        if not cdir.is_dir():
            continue
        texts: list[str] = []
        for fname in ("clash-verge.yaml", "config.yaml", "verge.yaml"):
            fp = cdir / fname
            if fp.is_file():
                try:
                    texts.append(fp.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    pass
        if not texts:
            continue

        cand = dict(info)
        cand["listeners"] = []
        cand["clientName"] = client_name
        cand["configDir"] = str(cdir)
        for txt in texts:
            if not cand["mixedPort"]:
                mp = _yaml_scalar(txt, "mixed-port") or _yaml_scalar(txt, "verge_mixed_port")
                if mp.isdigit():
                    cand["mixedPort"] = int(mp)
            if not cand["httpPort"]:
                hp = _yaml_scalar(txt, "port") or _yaml_scalar(txt, "verge_port")
                if hp.isdigit():
                    cand["httpPort"] = int(hp)
            if not cand["socksPort"]:
                sp = _yaml_scalar(txt, "socks-port") or _yaml_scalar(txt, "verge_socks_port")
                if sp.isdigit():
                    cand["socksPort"] = int(sp)
            if not cand["controllerTcp"]:
                ec = _yaml_scalar(txt, "external-controller")
                if ec and ":" in ec:
                    cand["controllerTcp"] = ec
            if not cand["controllerPipe"]:
                ep = _yaml_scalar(txt, "external-controller-pipe")
                if ep:
                    cand["controllerPipe"] = ep
            if not cand["controllerUnix"]:
                eu = _yaml_scalar(txt, "external-controller-unix")
                if eu:
                    cand["controllerUnix"] = eu
            if not cand["secret"]:
                sec = _yaml_scalar(txt, "secret")
                if sec:
                    cand["secret"] = sec
            if not cand["listeners"]:
                lns = _parse_clash_listeners(txt)
                if lns:
                    cand["listeners"] = lns
        if fallback_info is None:
            fallback_info = cand
        if any(p and _tcp_port_open(p) for p in (cand["mixedPort"], cand["httpPort"])):
            info = cand
            break
    else:
        if fallback_info is not None:
            info = fallback_info

    # Check configured ports first
    for p in (info["mixedPort"], info["httpPort"]):
        if p and _tcp_port_open(p):
            info["proxyUrl"] = f"http://127.0.0.1:{p}"
            info["running"] = True
            break

    # Filter listeners to those actually listening
    live_listeners: list[dict[str, Any]] = []
    for ln in info["listeners"]:
        lp = int(ln.get("port") or 0)
        if lp and _tcp_port_open(lp):
            live_listeners.append({**ln, "proxyUrl": f"http://127.0.0.1:{lp}"})
    info["listeners"] = live_listeners

    # Fallback: check well-known local proxy daemon ports (Clash Verge 7897 / Clash 7890 / v2rayN 10809 / Surge 6152)
    if not info["running"]:
        for port, label in _WELL_KNOWN_LOCAL_PROXY_PORTS:
            if _tcp_port_open(port):
                info["proxyUrl"] = f"http://127.0.0.1:{port}"
                info["mixedPort"] = port
                info["running"] = True
                if not info["clientName"]:
                    info["clientName"] = label
                break

    _LOCAL_CLIENT_CACHE = (time.time(), dict(info))
    return info


def _find_windows_mihomo_pipes(configured_pipe: str = "") -> list[str]:
    if sys.platform != "win32":
        return []
    cands: list[str] = []
    if configured_pipe:
        cands.append(configured_pipe)
    try:
        for p in sorted(Path(r"\\.\pipe").glob("*mihomo*")):
            sp = str(p)
            if sp not in cands:
                cands.append(sp)
    except OSError:
        pass
    return cands


def _find_macos_mihomo_sockets(configured_unix: str = "", config_dir: str = "") -> list[str]:
    if sys.platform != "darwin":
        return []
    cands: list[str] = []
    for raw in (
        configured_unix,
        "/tmp/verge/verge-mihomo.sock",
        "/tmp/verge-mihomo.sock",
        "/tmp/clash-verge/verge-mihomo.sock",
    ):
        if raw and os.path.exists(raw) and raw not in cands:
            cands.append(raw)
    for base in (Path("/tmp/verge"), Path("/tmp"), Path(config_dir) if config_dir else None):
        if base and base.is_dir():
            try:
                for p in sorted(base.glob("*mihomo*.sock")):
                    sp = str(p)
                    if sp not in cands:
                        cands.append(sp)
            except OSError:
                pass
    return cands


def _normalize_controller_base_url(endpoint: str) -> str:
    ep = (endpoint or "").strip().rstrip("/")
    if not ep:
        return "http://127.0.0.1:9090"
    if ep.startswith(":"):
        ep = f"127.0.0.1{ep}"
    elif ep.startswith("0.0.0.0:"):
        ep = "127.0.0.1:" + ep.split(":", 1)[1]
    elif ep.startswith("[::]:"):
        ep = "127.0.0.1:" + ep[5:]
    return ep if ep.startswith(("http://", "https://")) else f"http://{ep}"


def _win_pipe_http_request(
    pipe_path: str,
    method: str,
    path: str,
    *,
    secret: str = "",
    json_body: dict[str, Any] | None = None,
) -> tuple[int, str]:
    """Minimal HTTP/1.1 JSON request over a Windows Named Pipe (Mihomo IPC) with Content-Length/204 stop."""
    body_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else b""
    hdrs = [
        f"{method.upper()} {path} HTTP/1.1",
        "Host: localhost",
        "Accept: application/json",
        "Connection: close",
    ]
    if secret:
        hdrs.append(f"Authorization: Bearer {secret}")
    if body_bytes:
        hdrs.append("Content-Type: application/json")
        hdrs.append(f"Content-Length: {len(body_bytes)}")
    raw_req = ("\r\n".join(hdrs) + "\r\n\r\n").encode("utf-8") + body_bytes

    buf = bytearray()
    header_end = -1
    content_length: int | None = None
    status_code = 0
    is_chunked = False
    with open(pipe_path, "r+b", buffering=0) as fp:
        fp.write(raw_req)
        while len(buf) < 4 * 1024 * 1024:
            chunk = fp.read(32768)
            if not chunk:
                break
            buf.extend(chunk)
            if header_end < 0:
                idx = buf.find(b"\r\n\r\n")
                if idx >= 0:
                    header_end = idx + 4
                    head_txt = bytes(buf[:idx]).decode("utf-8", errors="replace")
                    lines = head_txt.splitlines()
                    if lines:
                        m = re.search(r"HTTP/\d\.\d\s+(\d{3})", lines[0])
                        status_code = int(m.group(1)) if m else 0
                    for hl in lines[1:]:
                        low = hl.lower()
                        if low.startswith("content-length:"):
                            val = hl.split(":", 1)[1].strip()
                            if val.isdigit():
                                content_length = int(val)
                        elif low.startswith("transfer-encoding:") and "chunked" in low:
                            is_chunked = True
                    if status_code in (204, 304) or method.upper() == "HEAD":
                        break
            if header_end >= 0:
                body_len = len(buf) - header_end
                if content_length is not None and body_len >= content_length:
                    break
                if is_chunked and buf[header_end:].endswith(b"0\r\n\r\n"):
                    break

    raw = bytes(buf)
    if header_end < 0:
        head_s, _, body_s = raw.decode("utf-8", errors="replace").partition("\r\n\r\n")
        status_line = head_s.splitlines()[0] if head_s else ""
        m = re.search(r"HTTP/\d\.\d\s+(\d{3})", status_line)
        return (int(m.group(1)) if m else 0), body_s

    body_bytes_out = raw[header_end : header_end + content_length] if content_length is not None else raw[header_end:]
    if is_chunked:
        # Decode simple HTTP chunked framing
        out_parts: list[bytes] = []
        pos = 0
        while pos < len(body_bytes_out):
            crlf = body_bytes_out.find(b"\r\n", pos)
            if crlf < 0:
                break
            sz_hex = body_bytes_out[pos:crlf].split(b";", 1)[0].strip()
            try:
                sz = int(sz_hex, 16)
            except ValueError:
                break
            if sz == 0:
                break
            start = crlf + 2
            out_parts.append(body_bytes_out[start : start + sz])
            pos = start + sz + 2
        body_bytes_out = b"".join(out_parts)
    return status_code, body_bytes_out.decode("utf-8", errors="replace")


class ClashControllerClient:
    """Unified async client talking to Clash/Mihomo via TCP, macOS Unix socket, or Windows Named Pipe."""

    def __init__(self, network_cfg: dict[str, Any] | None = None):
        self.network_cfg = network_cfg or {}
        self.client_info = discover_local_proxy_client()
        self.secret = str(self.network_cfg.get("clashSecret") or self.client_info.get("secret") or "").strip()
        self._transport_kind: str = ""  # "tcp" | "unix" | "pipe"
        self._endpoint: str = ""

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.secret:
            h["Authorization"] = f"Bearer {self.secret}"
        return h

    async def _request_on(
        self,
        kind: str,
        endpoint: str,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float = 5.0,
    ) -> tuple[int, str]:
        if kind == "pipe":
            return await asyncio.wait_for(
                asyncio.to_thread(
                    _win_pipe_http_request,
                    endpoint,
                    method,
                    path,
                    secret=self.secret,
                    json_body=json_body,
                ),
                timeout=timeout,
            )

        if kind == "unix":
            transport = httpx.AsyncHTTPTransport(uds=endpoint)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=timeout) as c:
                r = await c.request(method, path, headers=self._headers(), json=json_body)
                return r.status_code, r.text

        base = _normalize_controller_base_url(endpoint)
        async with httpx.AsyncClient(base_url=base, timeout=timeout, proxy=None, trust_env=False) as c:
            r = await c.request(method, path, headers=self._headers(), json=json_body)
            return r.status_code, r.text

    async def connect(self) -> bool:
        """Probe available Mihomo/Clash controller transports and lock onto the active one."""
        if self._transport_kind and self._endpoint:
            return True

        candidates: list[tuple[str, str]] = []
        custom_ctrl = str(self.network_cfg.get("clashControllerUrl") or "").strip()
        if custom_ctrl:
            candidates.append(("tcp", custom_ctrl))

        if sys.platform == "win32":
            for pipe in _find_windows_mihomo_pipes(self.client_info.get("controllerPipe") or ""):
                candidates.append(("pipe", pipe))
        elif sys.platform == "darwin":
            for sock in _find_macos_mihomo_sockets(
                self.client_info.get("controllerUnix") or "",
                self.client_info.get("configDir") or "",
            ):
                candidates.append(("unix", sock))

        tcp_cfg = self.client_info.get("controllerTcp") or ""
        if tcp_cfg:
            candidates.append(("tcp", tcp_cfg))
        for default_tcp in ("127.0.0.1:9097", "127.0.0.1:9090"):
            if ("tcp", default_tcp) not in candidates:
                candidates.append(("tcp", default_tcp))

        for kind, ep in candidates:
            try:
                code, _ = await self._request_on(kind, ep, "GET", "/version", timeout=1.2)
                if code == 200:
                    self._transport_kind = kind
                    self._endpoint = ep
                    return True
            except Exception:
                continue
        return False

    async def request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float = 5.0,
    ) -> tuple[int, Any]:
        if not await self.connect():
            return 0, None
        code, body = await self._request_on(
            self._transport_kind,
            self._endpoint,
            method,
            path,
            json_body=json_body,
            timeout=timeout,
        )
        if not body.strip():
            return code, {}
        try:
            return code, json.loads(body)
        except ValueError:
            return code, {"raw": body}

    async def list_selector_groups(self, preferred_group: str = "") -> dict[str, Any]:
        """Fetch live Selector groups, nodes, current selection, and cached latencies."""
        connected = await self.connect()
        if not connected:
            return {
                "connected": False,
                "clientName": self.client_info.get("clientName") or "",
                "proxyUrl": self.client_info.get("proxyUrl") or "",
                "running": bool(self.client_info.get("running")),
                "listeners": self.client_info.get("listeners") or [],
                "groups": [],
                "activeGroup": "",
                "activeNode": "",
                "activeDelayMs": 0,
            }

        code, data = await self.request_json("GET", "/proxies", timeout=4.0)
        if code != 200 or not isinstance(data, dict):
            return {
                "connected": False,
                "clientName": self.client_info.get("clientName") or "",
                "proxyUrl": self.client_info.get("proxyUrl") or "",
                "running": bool(self.client_info.get("running")),
                "listeners": self.client_info.get("listeners") or [],
                "groups": [],
                "activeGroup": "",
                "activeNode": "",
                "activeDelayMs": 0,
            }

        proxies_map: dict[str, Any] = data.get("proxies") or {}

        def _delay_of(node_name: str) -> int:
            nd = proxies_map.get(node_name) or {}
            hist = nd.get("history") or []
            if hist and isinstance(hist[-1], dict):
                return int(hist[-1].get("delay") or 0)
            return 0

        def _group_priority(gname: str) -> tuple[int, int, str]:
            gl = gname.lower()
            if preferred_group and gname == preferred_group:
                return (-1, 0, gname)
            if gname == "GLOBAL":
                return (99, 0, gname)
            for idx, kw in enumerate(_PRIORITY_GROUP_KEYWORDS):
                if gl == kw or kw in gl:
                    return (idx, len(gname), gname)
            return (50, len(gname), gname)

        groups: list[dict[str, Any]] = []
        for gname, gdata in proxies_map.items():
            if not isinstance(gdata, dict) or gdata.get("type") != "Selector":
                continue
            all_names = gdata.get("all") or []
            if not all_names:
                continue
            now_node = str(gdata.get("now") or "")
            nodes: list[dict[str, Any]] = []
            for nname in all_names:
                nd = proxies_map.get(nname) or {}
                ntype = str(nd.get("type") or "")
                delay_ms = _delay_of(nname)
                nodes.append(
                    {
                        "name": nname,
                        "type": ntype,
                        "delayMs": delay_ms,
                        "isGroup": ntype in ("Selector", "URLTest", "Fallback", "LoadBalance"),
                        "isMeta": nname in _META_PROXY_NAMES,
                        "alive": bool(nd.get("alive", True)),
                    }
                )
            groups.append(
                {
                    "name": gname,
                    "now": now_node,
                    "nowDelayMs": _delay_of(now_node),
                    "count": len(nodes),
                    "nodes": nodes,
                }
            )

        groups.sort(key=lambda g: _group_priority(g["name"]))
        primary = groups[0] if groups else None
        return {
            "connected": True,
            "transport": self._transport_kind,
            "clientName": self.client_info.get("clientName") or "Clash / Mihomo",
            "proxyUrl": self.client_info.get("proxyUrl") or "",
            "running": bool(self.client_info.get("running")),
            "listeners": self.client_info.get("listeners") or [],
            "groups": groups,
            "activeGroup": primary["name"] if primary else "",
            "activeNode": primary["now"] if primary else "",
            "activeDelayMs": primary["nowDelayMs"] if primary else 0,
        }

    async def select_node(self, group: str, node: str) -> dict[str, Any]:
        if not group or not node:
            return {"ok": False, "error": "缺少策略组或节点名称"}
        enc_g = quote(group, safe="")
        code, body = await self.request_json("PUT", f"/proxies/{enc_g}", json_body={"name": node}, timeout=5.0)
        if code in (200, 204):
            return {"ok": True, "group": group, "node": node}
        return {"ok": False, "error": f"切换节点失败 (HTTP {code}): {str(body)[:180]}"}

    async def test_group_delays(
        self,
        group: str,
        *,
        nodes: list[str] | None = None,
        timeout_ms: int = 3500,
        test_url: str = "https://www.gstatic.com/generate_204",
    ) -> dict[str, Any]:
        if not await self.connect():
            return {"ok": False, "error": "未连接到 Clash / Mihomo 控制器", "delays": {}}

        target_nodes = list(nodes or [])
        if not target_nodes and group:
            listing = await self.list_selector_groups(preferred_group=group)
            for g in listing.get("groups") or []:
                if g["name"] == group:
                    target_nodes = [n["name"] for n in g["nodes"] if not n.get("isMeta")][:45]
                    break

        sem = asyncio.Semaphore(8)
        delays: dict[str, int] = {}

        async def _ping(nname: str) -> None:
            async with sem:
                enc = quote(nname, safe="")
                qurl = quote(test_url, safe="")
                try:
                    code, data = await self.request_json(
                        "GET",
                        f"/proxies/{enc}/delay?timeout={int(timeout_ms)}&url={qurl}",
                        timeout=(timeout_ms / 1000.0) + 1.5,
                    )
                    if code == 200 and isinstance(data, dict) and isinstance(data.get("delay"), (int, float)):
                        delays[nname] = int(data["delay"])
                    else:
                        delays[nname] = -1
                except Exception:
                    delays[nname] = -1

        await asyncio.gather(*[_ping(n) for n in target_nodes])
        return {"ok": True, "group": group, "delays": delays, "testedAt": int(time.time())}
