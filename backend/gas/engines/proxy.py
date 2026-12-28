"""Cross-platform OS system proxy auto-detection & resilient HTTP client factory.

Automatically inherits existing VPN / Clash / Surge / Shadowrocket / V2Ray system proxies:
- macOS (`darwin`): parses `scutil --proxy` (HTTP / HTTPS / SOCKS + ExceptionsList) & env vars
- Windows (`win32`): reads WinINet `Internet Settings` registry (`ProxyEnable`, `ProxyServer`) & env vars
- Always bypasses proxy for loopback (`127.0.0.1`, `localhost`, `::1`) so local services never break
- Bundles `certifi` CA roots so frozen macOS `.app` / Python.org installs never fail SSL verification
- Supports HTTP, HTTPS, and SOCKS5 proxies natively (via `httpx[socks]` / `socksio`)
"""

from __future__ import annotations

import fnmatch
import ipaddress
import os
import re
import ssl
import subprocess
import sys
import threading
from typing import Any
from urllib.parse import urlparse
import urllib.request

import httpx

from .clash_ctl import discover_local_proxy_client

try:
    import certifi  # type: ignore
except ImportError:  # pragma: no cover
    certifi = None  # type: ignore

try:
    import socksio  # type: ignore

    _SOCKS_SUPPORTED = True
except ImportError:  # pragma: no cover
    socksio = None  # type: ignore
    _SOCKS_SUPPORTED = False

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})
_DEFAULT_NO_PROXY = "127.0.0.1,localhost,::1,.local"
_PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
_MANAGED_PROXY_LOCK = threading.RLock()
# Tracks exact env values written by apply_system_proxy_to_env() so live detection never reads back stale self-written vars.
_MANAGED_PROXY_ENV: dict[str, str] = {}


def _get_unmanaged_env(key: str) -> str:
    val = os.environ.get(key) or ""
    if not val:
        return ""
    with _MANAGED_PROXY_LOCK:
        if key in _MANAGED_PROXY_ENV and _MANAGED_PROXY_ENV[key] == val:
            return ""
    return val


def _matches_no_proxy(url: str, no_proxy: str) -> bool:
    if not url or not no_proxy:
        return False
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        port = parsed.port
    except Exception:
        return False
    if not host:
        return False
    host_ip = None
    try:
        host_ip = ipaddress.ip_address(host)
    except ValueError:
        host_ip = None

    for raw in re.split(r"[,;\s]+", no_proxy):
        pat = raw.strip().lower()
        if not pat:
            continue
        if pat == "*":
            return True
        if pat == "<local>":
            if "." not in host or host in _LOOPBACK_HOSTS:
                return True
            continue
        # Optional :port suffix (skip IPv6 / CIDR)
        pat_host = pat
        pat_port: int | None = None
        if "/" not in pat and pat.count(":") == 1:
            h_part, p_part = pat.rsplit(":", 1)
            if p_part.isdigit():
                pat_host = h_part
                pat_port = int(p_part)
        if pat_port is not None and port is not None and pat_port != port:
            continue
        if host_ip is not None and "/" in pat_host:
            try:
                if host_ip in ipaddress.ip_network(pat_host, strict=False):
                    return True
            except ValueError:
                pass
            continue
        if "*" in pat_host or "?" in pat_host:
            if fnmatch.fnmatch(host, pat_host):
                return True
            continue
        if pat_host.startswith("."):
            if host == pat_host[1:] or host.endswith(pat_host):
                return True
        elif host == pat_host or host.endswith("." + pat_host):
            return True
    return False


def _normalize_proxy_url(raw: str, default_scheme: str = "http") -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = f"{default_scheme}://{s}"
    return s


def _is_loopback_url(url: str) -> bool:
    if not url:
        return False
    try:
        host = (urlparse(url).hostname or "").strip().lower()
        return host in _LOOPBACK_HOSTS or host.endswith(".local")
    except Exception:
        return False


def _merge_no_proxy(*parts: str) -> str:
    seen: list[str] = []
    for raw in (*parts, _DEFAULT_NO_PROXY):
        for item in re.split(r"[,;\s]+", raw or ""):
            v = item.strip()
            if v and v not in seen:
                seen.append(v)
    return ",".join(seen)


def _parse_scutil_proxy_output(text: str) -> dict[str, Any]:
    """Parse macOS `scutil --proxy` text output into structured HTTP/HTTPS/SOCKS URLs."""
    kv: dict[str, str] = {}
    exceptions: list[str] = []
    in_exc = False
    for line in (text or "").splitlines():
        s = line.strip()
        if s.startswith("ExceptionsList"):
            in_exc = True
            continue
        if in_exc:
            if s.startswith("}"):
                in_exc = False
                continue
            m_ex = re.match(r"^\d+\s*:\s*(.+)$", s)
            if m_ex:
                exceptions.append(m_ex.group(1).strip())
            continue
        m = re.match(r"^([A-Za-z0-9_]+)\s*:\s*(.+)$", s)
        if m:
            kv[m.group(1)] = m.group(2).strip()

    http_proxy = ""
    https_proxy = ""
    socks_proxy = ""

    if kv.get("HTTPEnable") == "1" and kv.get("HTTPProxy"):
        port = kv.get("HTTPPort") or "80"
        http_proxy = f"http://{kv['HTTPProxy']}:{port}"
    if kv.get("HTTPSEnable") == "1" and kv.get("HTTPSProxy"):
        port = kv.get("HTTPSPort") or kv.get("HTTPPort") or "443"
        https_proxy = f"http://{kv['HTTPSProxy']}:{port}"
    if kv.get("SOCKSEnable") == "1" and kv.get("SOCKSProxy"):
        port = kv.get("SOCKSPort") or "1080"
        socks_proxy = f"socks5://{kv['SOCKSProxy']}:{port}"

    return {
        "httpProxy": http_proxy,
        "httpsProxy": https_proxy,
        "socksProxy": socks_proxy,
        "noProxy": _merge_no_proxy(",".join(exceptions)),
    }


def _detect_macos_scutil_proxy() -> dict[str, Any]:
    if sys.platform != "darwin":
        return {"httpProxy": "", "httpsProxy": "", "socksProxy": "", "noProxy": _DEFAULT_NO_PROXY}
    try:
        cp = subprocess.run(
            ["scutil", "--proxy"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.5,
        )
        if cp.returncode == 0 and cp.stdout:
            return _parse_scutil_proxy_output(cp.stdout)
    except Exception:
        pass
    return {"httpProxy": "", "httpsProxy": "", "socksProxy": "", "noProxy": _DEFAULT_NO_PROXY}


def _detect_windows_registry_proxy() -> dict[str, Any]:
    if sys.platform != "win32":
        return {"httpProxy": "", "httpsProxy": "", "socksProxy": "", "noProxy": _DEFAULT_NO_PROXY}
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if int(enabled) != 1:
                return {"httpProxy": "", "httpsProxy": "", "socksProxy": "", "noProxy": _DEFAULT_NO_PROXY}
            server = ""
            override = ""
            try:
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            except OSError:
                pass
            try:
                override, _ = winreg.QueryValueEx(key, "ProxyOverride")
            except OSError:
                pass

        server_s = str(server or "").strip()
        http_p = ""
        https_p = ""
        socks_p = ""
        if "=" in server_s:
            for part in server_s.split(";"):
                if "=" not in part:
                    continue
                k, v = part.split("=", 1)
                kl = k.strip().lower()
                if kl == "http":
                    http_p = _normalize_proxy_url(v, "http")
                elif kl == "https":
                    https_p = _normalize_proxy_url(v, "http")
                elif kl in ("socks", "socks5"):
                    socks_p = _normalize_proxy_url(v, "socks5")
        elif server_s:
            http_p = _normalize_proxy_url(server_s, "http")
            https_p = http_p

        no_p = str(override or "").replace("<local>", "localhost,127.0.0.1,::1")
        return {
            "httpProxy": http_p,
            "httpsProxy": https_p,
            "socksProxy": socks_p,
            "noProxy": _merge_no_proxy(no_p),
        }
    except Exception:
        return {"httpProxy": "", "httpsProxy": "", "socksProxy": "", "noProxy": _DEFAULT_NO_PROXY}


def detect_system_proxy() -> dict[str, Any]:
    """Inspect environment variables + OS system proxy settings (macOS scutil / Windows WinINet)."""
    env_https = _normalize_proxy_url(_get_unmanaged_env("HTTPS_PROXY") or _get_unmanaged_env("https_proxy"))
    env_http = _normalize_proxy_url(_get_unmanaged_env("HTTP_PROXY") or _get_unmanaged_env("http_proxy"))
    env_all = _normalize_proxy_url(_get_unmanaged_env("ALL_PROXY") or _get_unmanaged_env("all_proxy"))
    env_no = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""

    os_info = (
        _detect_macos_scutil_proxy()
        if sys.platform == "darwin"
        else _detect_windows_registry_proxy()
        if sys.platform == "win32"
        else {"httpProxy": "", "httpsProxy": "", "socksProxy": "", "noProxy": _DEFAULT_NO_PROXY}
    )

    # On non-Win/macOS platforms, consult stdlib proxy discovery if OS native query returned empty
    if sys.platform not in ("win32", "darwin") and not any((os_info["httpProxy"], os_info["httpsProxy"], os_info["socksProxy"])):
        try:
            gp = urllib.request.getproxies()
            with _MANAGED_PROXY_LOCK:
                managed_vals = set(_MANAGED_PROXY_ENV.values())
            if gp.get("http") and gp["http"] not in managed_vals:
                os_info["httpProxy"] = _normalize_proxy_url(gp["http"], "http")
            if gp.get("https") and gp["https"] not in managed_vals:
                os_info["httpsProxy"] = _normalize_proxy_url(gp["https"], "http")
            if gp.get("socks") and gp["socks"] not in managed_vals:
                os_info["socksProxy"] = _normalize_proxy_url(gp["socks"], "socks5")
        except Exception:
            pass

    # Prefer OS live proxy when it exists (so toggling VPN on/off updates immediately), falling back to env
    http_p = os_info["httpProxy"] or env_http
    https_p = os_info["httpsProxy"] or env_https or http_p
    socks_p = os_info["socksProxy"] or (env_all if env_all.startswith("socks") else "")

    # Prefer HTTP/HTTPS proxy over raw SOCKS when both are active (Clash/Surge exposes both on same port)
    active = https_p or http_p or (socks_p if _SOCKS_SUPPORTED else "") or env_all
    source = "none"
    client_name = ""
    local_client: dict[str, Any] = {}
    if any((os_info["httpsProxy"], os_info["httpProxy"], os_info["socksProxy"])):
        source = "macos_scutil" if sys.platform == "darwin" else "windows_system" if sys.platform == "win32" else "os_system"
    elif any((env_https, env_http, env_all)):
        source = "env"

    # Zero-System-Proxy auto-attach: even when "System Proxy" is OFF in Clash Verge / ClashX / v2rayN,
    # automatically detect the running local loopback proxy port (e.g. 127.0.0.1:7897 / 7890 / 10809)!
    if not active:
        try:
            local_client = discover_local_proxy_client()
            if local_client.get("running") and local_client.get("proxyUrl"):
                active = str(local_client["proxyUrl"])
                http_p = active
                https_p = active
                source = "local_client_auto"
                client_name = str(local_client.get("clientName") or "Local Proxy")
        except Exception:
            local_client = {}
    else:
        try:
            local_client = discover_local_proxy_client()
            client_name = str(local_client.get("clientName") or "")
        except Exception:
            local_client = {}

    return {
        "httpProxy": http_p,
        "httpsProxy": https_p,
        "socksProxy": socks_p,
        "activeProxy": active,
        "noProxy": _merge_no_proxy(os_info.get("noProxy", ""), env_no),
        "source": source,
        "clientName": client_name,
        "localClientRunning": bool(local_client.get("running")),
        "listeners": local_client.get("listeners") or [],
        "socksSupported": _SOCKS_SUPPORTED,
        "certifiPath": certifi.where() if certifi is not None else "",
    }


def resolve_proxy_settings(network_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve effective proxy state from user network config + live OS system proxy."""
    cfg = network_cfg or {}
    mode = str(cfg.get("proxyMode") or "system").strip().lower()
    if mode not in ("system", "manual", "direct"):
        mode = "system"
    sys_det = detect_system_proxy()
    custom_no = str(cfg.get("noProxy") or "")

    if mode == "direct":
        return {
            **sys_det,
            "mode": "direct",
            "effectiveProxy": "",
            "effectiveNoProxy": _merge_no_proxy(custom_no),
        }

    if mode == "manual":
        manual_url = _normalize_proxy_url(str(cfg.get("proxyUrl") or ""), "http")
        return {
            **sys_det,
            "mode": "manual",
            "effectiveProxy": manual_url,
            "effectiveNoProxy": _merge_no_proxy(custom_no, sys_det.get("noProxy", "")),
        }

    return {
        **sys_det,
        "mode": "system",
        "effectiveProxy": sys_det["activeProxy"],
        "effectiveNoProxy": _merge_no_proxy(custom_no, sys_det.get("noProxy", "")),
    }


def _clear_managed_proxy_env(env: dict[str, str] | None = None) -> None:
    target = os.environ if env is None else env
    with _MANAGED_PROXY_LOCK:
        for k, v in list(_MANAGED_PROXY_ENV.items()):
            if target.get(k) == v:
                target.pop(k, None)
        if env is None:
            _MANAGED_PROXY_ENV.clear()


def apply_system_proxy_to_env(network_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Apply resolved proxy & certifi CA bundle into process env (safe for startup & config save)."""
    st = resolve_proxy_settings(network_cfg)
    if certifi is not None:
        ca = certifi.where()
        if ca and os.path.isfile(ca):
            os.environ.setdefault("SSL_CERT_FILE", ca)
            os.environ.setdefault("REQUESTS_CA_BUNDLE", ca)

    os.environ["NO_PROXY"] = st["effectiveNoProxy"]
    os.environ["no_proxy"] = st["effectiveNoProxy"]

    if st["mode"] == "direct":
        with _MANAGED_PROXY_LOCK:
            for k in _PROXY_ENV_KEYS:
                os.environ.pop(k, None)
            _MANAGED_PROXY_ENV.clear()
        return st

    eff = st["effectiveProxy"]
    if eff:
        http_val = st["httpProxy"] if (st["mode"] == "system" and st["httpProxy"]) else eff
        updates = {
            "HTTP_PROXY": http_val,
            "HTTPS_PROXY": eff,
            "http_proxy": http_val,
            "https_proxy": eff,
        }
        # Avoid leaving a raw socks5 ALL_PROXY if HTTP proxy is already set (prevents legacy CLI crashes)
        if not eff.startswith("socks") and str(os.environ.get("ALL_PROXY", "")).startswith("socks"):
            updates["ALL_PROXY"] = eff
            updates["all_proxy"] = eff
        with _MANAGED_PROXY_LOCK:
            for k, old_v in list(_MANAGED_PROXY_ENV.items()):
                if k not in updates and os.environ.get(k) == old_v:
                    os.environ.pop(k, None)
                    _MANAGED_PROXY_ENV.pop(k, None)
            for k, v in updates.items():
                os.environ[k] = v
                _MANAGED_PROXY_ENV[k] = v
    else:
        # VPN/system proxy disconnected: remove any stale proxy vars previously written by GameCraft
        _clear_managed_proxy_env(None)
    return st


def build_subprocess_env(network_cfg: dict[str, Any] | None = None) -> dict[str, str]:
    """Return a subprocess env dict enriched with the LIVE system VPN/proxy and CA certs."""
    st = resolve_proxy_settings(network_cfg)
    env = os.environ.copy()
    if certifi is not None:
        ca = certifi.where()
        if ca and os.path.isfile(ca):
            env.setdefault("SSL_CERT_FILE", ca)
            env.setdefault("REQUESTS_CA_BUNDLE", ca)
    env["NO_PROXY"] = st["effectiveNoProxy"]
    env["no_proxy"] = st["effectiveNoProxy"]

    if st["mode"] == "direct":
        for k in _PROXY_ENV_KEYS:
            env.pop(k, None)
        return env

    eff = st["effectiveProxy"]
    if eff:
        http_val = st["httpProxy"] if (st["mode"] == "system" and st["httpProxy"]) else eff
        env["HTTP_PROXY"] = http_val
        env["HTTPS_PROXY"] = eff
        env["http_proxy"] = http_val
        env["https_proxy"] = eff
        if st["mode"] == "system" and st["socksProxy"] and not http_val:
            env["ALL_PROXY"] = st["socksProxy"]
            env["all_proxy"] = st["socksProxy"]
    else:
        _clear_managed_proxy_env(env)
    return env


def _load_saved_network_cfg() -> dict[str, Any]:
    try:
        from ..config import ConfigStore

        return dict(ConfigStore().load().get("network") or {})
    except Exception:
        return {}


def _build_ssl_verify() -> Any:
    if certifi is not None:
        ca = certifi.where()
        if ca and os.path.isfile(ca):
            try:
                return ssl.create_default_context(cafile=ca)
            except Exception:
                return True
    return True


def create_async_http_client(
    *,
    timeout: float | httpx.Timeout = 120.0,
    target_url: str = "",
    follow_redirects: bool = True,
    limits: httpx.Limits | None = None,
    network_cfg: dict[str, Any] | None = None,
) -> httpx.AsyncClient:
    """Create an httpx.AsyncClient that automatically follows OS/VPN proxy and bypasses loopback."""
    verify: Any = _build_ssl_verify()
    if _is_loopback_url(target_url):
        return httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=follow_redirects, **({"limits": limits} if limits else {}),
            proxy=None,
            trust_env=False,
            verify=verify,
        )

    cfg = network_cfg if network_cfg is not None else _load_saved_network_cfg()
    st = resolve_proxy_settings(cfg)
    eff = st["effectiveProxy"]

    if target_url and _matches_no_proxy(target_url, st.get("effectiveNoProxy") or ""):
        return httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=follow_redirects, **({"limits": limits} if limits else {}),
            proxy=None,
            trust_env=False,
            verify=verify,
        )

    if eff and eff.startswith("socks") and not _SOCKS_SUPPORTED:
        raise RuntimeError(
            f"检测到系统 SOCKS 代理 ({eff})，但当前环境缺少 socksio 依赖。请在终端执行 `pip install httpx[socks]` 或开启代理软件的 HTTP 代理端口。"
        )

    if st["mode"] == "direct" or not eff:
        return httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=follow_redirects, **({"limits": limits} if limits else {}),
            proxy=None,
            trust_env=False,
            verify=verify,
        )

    return httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=follow_redirects, **({"limits": limits} if limits else {}),
        proxy=eff,
        trust_env=False,
        verify=verify,
    )


def format_network_error(exc: BaseException, target_url: str = "", network_cfg: dict[str, Any] | None = None) -> str:
    """Convert raw network/proxy/SSL errors into actionable Chinese guidance."""
    raw = str(exc).strip() or exc.__class__.__name__
    cfg = network_cfg if network_cfg is not None else _load_saved_network_cfg()
    st = resolve_proxy_settings(cfg)
    eff = st["effectiveProxy"]

    if target_url and _matches_no_proxy(target_url, st.get("effectiveNoProxy") or ""):
        proxy_note = "当前命中直连白名单（no_proxy / 本机地址）"
    else:
        proxy_note = f"当前已自动走代理 `{eff}`" if eff else "当前未检测到系统代理（直连模式）"

    lower = raw.lower()
    if isinstance(exc, httpx.ProxyError) or "proxy" in lower:
        return f"代理连接失败（{proxy_note}）：{raw}。请确认 VPN/代理客户端已启动，或在「设置 → 通用 → 网络代理」切换为手动代理/直连。"
    if isinstance(exc, (httpx.ConnectTimeout, httpx.ReadTimeout, TimeoutError)) or "timed out" in lower:
        return f"模型接口请求超时（{proxy_note}）：{raw}。如访问海外模型接口，请开启 VPN/系统代理后点击「重试」。"
    if isinstance(exc, httpx.ConnectError) or "connection refused" in lower or "nodename nor servname" in lower or "getaddrinfo" in lower:
        hint = "请确认 VPN 已连接或检查 API 地址是否正确。" if eff else "未检测到系统代理，若调用海外模型请开启 VPN 系统代理（开启后无需重启软件，直接点重试即可）。"
        return f"无法连接到模型服务 {target_url or ''}（{proxy_note}）：{raw}。{hint}"
    if "certificate_verify_failed" in lower or "ssl" in lower:
        return f"SSL 证书校验失败（{proxy_note}）：{raw}。若使用了开启 HTTPS 解密的代理软件，请确认系统信任根证书或关闭代理 MITM 解密。"
    return raw
