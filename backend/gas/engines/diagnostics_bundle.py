"""Stage 4B real 8-dimension environment health checks & strictly redacted diagnostics ZIP bundle."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
from typing import Any
import zipfile

from .. import __version__
from ..config import bundle_root, get_local_auth_token
from .mcp_client.config import collect_secret_values, load_mcp_server_configs

_MIN_DISK_FREE_BYTES = 3 * 1024 * 1024 * 1024  # 3 GiB
_USAGE_LEDGER_TAIL_LINES = 50
_MAX_LOG_FILES = 5
_MAX_LOG_TAIL_BYTES = 64 * 1024  # 64 KiB

_HOME_TOKEN = "<HOME>"
_DATA_DIR_TOKEN = "<DATA_DIR>"
_PROJECT_ROOT_TOKEN = "<PROJECT_ROOT>"
_REDACTED_TOKEN = "[REDACTED]"

# Pre-compiled redaction regexes
_KNOWN_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgho_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
)

_BEARER_RE = re.compile(r"(\bBearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)

# Matches URL user:pass@host (scheme required to avoid corrupting emails)
_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^\s/@:]+):([^\s/@]+)@")

# Matches URL query secret parameters
_URL_QUERY_SECRET_RE = re.compile(
    r"([?&](?:api[_-]?key|token|secret|password|passwd|access[_-]?token|refresh[_-]?token|auth|signature|sig)=)([^&#\s\"'<>]+)",
    re.IGNORECASE,
)

# Matches JSON key/value secret pairs like "apiKey": "xxx" or "password": "xxx"
_JSON_SECRET_KV_RE = re.compile(
    r'("?(?:apiKey|api_key|api-key|openaiApiKey|anthropicApiKey|geminiApiKey|geminiApiKeys|'
    r'token|namedTunnelToken|access_token|refresh_token|accessToken|refreshToken|'
    r'secret|clashSecret|client_secret|clientSecret|'
    r'password|passwd|authorization|cookie|set-cookie|x-api-key|private_key|privateKey)"?\s*:\s*)'
    r'(\[REDACTED\]|"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|[^\s,}\]\[\r\n]+)',
    re.IGNORECASE,
)

# Matches plain KV pairs like password=abc, api_key=xyz, token=123
_PLAIN_SECRET_KV_RE = re.compile(
    r"(\b(?:apiKey|api_key|api-key|token|secret|password|passwd|authorization|cookie)\s*=\s*)"
    r'(\[REDACTED\]|"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|[^\s&;,)}\]\r\n]+)',
    re.IGNORECASE,
)

# Matches macOS /Users/<name>, Linux /home/<name>, Windows C:\Users\<name> (raw or JSON-escaped)
_MAC_HOME_RE = re.compile(r"(?<![A-Za-z0-9_])/Users/[^/\s\"'`,;:)\]}]+")
_LINUX_HOME_RE = re.compile(r"(?<![A-Za-z0-9_])/home/[^/\s\"'`,;:)\]}]+")
_WIN_HOME_RE = re.compile(r"[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[^\\/\s\"'`,;:)\]}]+")

# Sensitive dictionary key matcher (avoids false positives on token counts like input_tokens / maxTokens)
_SENSITIVE_KEY_EXACT_RE = re.compile(
    r"^(?:api[_-]?keys?|openaiapikey|geminiapikeys?|anthropicapikey|"
    r"token|namedtunneltoken|access[_-]?token|refresh[_-]?token|auth[_-]?token|bearer[_-]?token|github[_-]?token|"
    r"secret|clashsecret|client[_-]?secret|password|passwd|"
    r"authorization|cookie|set-cookie|x-api-key|private[_-]?key|credential|credentials)$",
    re.IGNORECASE,
)
_SENSITIVE_KEY_SUFFIX_RE = re.compile(
    r"(?:[_-](?:api[_-]?keys?|token|secret|password|passwd|private[_-]?key)|"
    r"(?:ApiKeys?|Secret|Password|Passwd|PrivateKey|Token))$",
)


def _is_sensitive_key(key: str) -> bool:
    if not key:
        return False
    if _SENSITIVE_KEY_EXACT_RE.match(key):
        return True
    low = key.lower()
    if low in ("token_count", "tokencount", "max_tokens", "maxtokens", "input_tokens", "output_tokens", "total_tokens"):
        return False
    if low.endswith(("tokens", "tokencount")):
        return False
    return bool(_SENSITIVE_KEY_SUFFIX_RE.search(key))


def _home_path_variants() -> list[str]:
    variants: set[str] = set()
    try:
        home = Path.home()
        raw = str(home)
        if len(raw) > 1:
            variants.add(raw)
            variants.add(home.as_posix())
            variants.add(raw.replace("\\", "\\\\"))
        resolved = home.resolve()
        res_raw = str(resolved)
        if len(res_raw) > 1:
            variants.add(res_raw)
            variants.add(resolved.as_posix())
            variants.add(res_raw.replace("\\", "\\\\"))
    except Exception:
        pass
    return sorted(variants, key=len, reverse=True)


def _path_variants(path_val: Path | str | None) -> list[str]:
    if not path_val:
        return []
    variants: set[str] = set()

    def _record(candidate: Path) -> None:
        raw = str(candidate)
        if len(raw) <= 3:
            return
        variants.add(raw)
        posix = candidate.as_posix()
        variants.add(posix)
        variants.add(raw.replace("\\", "\\\\"))
        for prefix in ("/private/var/", "/private/tmp/"):
            if posix.startswith(prefix):
                short = posix[len("/private"):]
                variants.add(short)

    try:
        p = Path(path_val)
        _record(p)
        try:
            _record(p.resolve())
        except OSError:
            pass
    except Exception:
        pass
    return sorted(variants, key=len, reverse=True)


def _collect_host_path_replacements(
    cfg: dict[str, Any],
    *,
    data_dir: Path | None = None,
    project_root: Path | None = None,
) -> list[tuple[str, str]]:
    """Collect host-local data/project root paths so diagnostics ZIP never leaks non-HOME paths."""
    home_variants = set(_home_path_variants())
    pairs: dict[str, str] = {}

    def _add(path_val: Path | str | None, token: str) -> None:
        for variant in _path_variants(path_val):
            if variant in home_variants:
                continue
            pairs.setdefault(variant, token)

    _add(project_root, _PROJECT_ROOT_TOKEN)
    projects = cfg.get("projects")
    if isinstance(projects, list):
        for item in projects:
            if not isinstance(item, dict):
                continue
            for key in ("root", "path", "projectRoot", "rootDir"):
                val = item.get(key)
                if isinstance(val, str) and val.strip():
                    _add(val.strip(), _PROJECT_ROOT_TOKEN)
    _add(data_dir, _DATA_DIR_TOKEN)
    return sorted(pairs.items(), key=lambda kv: len(kv[0]), reverse=True)


def redact_diagnostics_text(
    text: str,
    *,
    extra_secrets: list[str] | None = None,
    extra_path_replacements: list[tuple[str, str]] | None = None,
) -> str:
    """Strictly redact credentials, API keys, tokens, cookies, and personal/host paths from text."""
    out = str(text or "")
    if not out:
        return out

    # 1. Explicit secrets first (longest first so substrings never leave fragments)
    if extra_secrets:
        cleaned = sorted(
            {str(s).strip() for s in extra_secrets if isinstance(s, str) and len(str(s).strip()) >= 4},
            key=len,
            reverse=True,
        )
        for secret in cleaned:
            if secret in out:
                out = out.replace(secret, _REDACTED_TOKEN)

    # 2. Bearer headers & URL userinfo/query secrets
    out = _BEARER_RE.sub(lambda m: f"{m.group(1)}{_REDACTED_TOKEN}", out)
    out = _URL_USERINFO_RE.sub(lambda m: f"{m.group(1)}{_REDACTED_TOKEN}:{_REDACTED_TOKEN}@", out)
    out = _URL_QUERY_SECRET_RE.sub(lambda m: f"{m.group(1)}{_REDACTED_TOKEN}", out)

    # 3. Known credential token formats
    for pat in _KNOWN_KEY_PATTERNS:
        out = pat.sub(_REDACTED_TOKEN, out)

    # 4. JSON / KV credential fields
    def _replace_json_kv(match: re.Match[str]) -> str:
        prefix, val = match.group(1), match.group(2)
        if val in ("null", "true", "false", '""', "''", _REDACTED_TOKEN) or val.lower() == "bearer":
            return match.group(0)
        if val.startswith('"') and val.endswith('"'):
            return f'{prefix}"{_REDACTED_TOKEN}"'
        if val.startswith("'") and val.endswith("'"):
            return f"{prefix}'{_REDACTED_TOKEN}'"
        return f"{prefix}{_REDACTED_TOKEN}"

    out = _JSON_SECRET_KV_RE.sub(_replace_json_kv, out)

    def _replace_plain_kv(match: re.Match[str]) -> str:
        prefix, val = match.group(1), match.group(2)
        if val == _REDACTED_TOKEN:
            return match.group(0)
        if val.startswith('"') and val.endswith('"'):
            return f'{prefix}"{_REDACTED_TOKEN}"'
        if val.startswith("'") and val.endswith("'"):
            return f"{prefix}'{_REDACTED_TOKEN}'"
        return f"{prefix}{_REDACTED_TOKEN}"

    out = _PLAIN_SECRET_KV_RE.sub(_replace_plain_kv, out)

    # 5. Host-local project/data directories (longest first) & personal home directories
    if extra_path_replacements:
        for raw_path, token in extra_path_replacements:
            if raw_path and raw_path in out:
                out = out.replace(raw_path, token)
    for variant in _home_path_variants():
        if variant in out:
            out = out.replace(variant, _HOME_TOKEN)
    out = _MAC_HOME_RE.sub(_HOME_TOKEN, out)
    out = _LINUX_HOME_RE.sub(_HOME_TOKEN, out)
    out = _WIN_HOME_RE.sub(_HOME_TOKEN, out)

    return out


def sanitize_diagnostics_obj(
    obj: Any,
    *,
    extra_secrets: list[str] | None = None,
    extra_path_replacements: list[tuple[str, str]] | None = None,
) -> Any:
    """Recursively sanitize dicts/lists/strings so sensitive keys become '[REDACTED]' and values are scrubbed."""
    if isinstance(obj, dict):
        sanitized: dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            safe_key = redact_diagnostics_text(
                key_str,
                extra_secrets=extra_secrets,
                extra_path_replacements=extra_path_replacements,
            )
            if _is_sensitive_key(key_str):
                sanitized[safe_key] = _REDACTED_TOKEN
            else:
                sanitized[safe_key] = sanitize_diagnostics_obj(
                    v,
                    extra_secrets=extra_secrets,
                    extra_path_replacements=extra_path_replacements,
                )
        return sanitized
    if isinstance(obj, list):
        return [
            sanitize_diagnostics_obj(
                item,
                extra_secrets=extra_secrets,
                extra_path_replacements=extra_path_replacements,
            )
            for item in obj
        ]
    if isinstance(obj, tuple):
        return [
            sanitize_diagnostics_obj(
                item,
                extra_secrets=extra_secrets,
                extra_path_replacements=extra_path_replacements,
            )
            for item in obj
        ]
    if isinstance(obj, str):
        return redact_diagnostics_text(
            obj,
            extra_secrets=extra_secrets,
            extra_path_replacements=extra_path_replacements,
        )
    if isinstance(obj, Path):
        return redact_diagnostics_text(
            str(obj),
            extra_secrets=extra_secrets,
            extra_path_replacements=extra_path_replacements,
        )
    return obj


def _collect_secrets_from_obj(obj: Any, sink: set[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if _is_sensitive_key(str(k)):
                if isinstance(v, str):
                    val = v.strip()
                    if len(val) >= 4:
                        sink.add(val)
                        if " " in val:
                            tail = val.rsplit(" ", 1)[-1].strip()
                            if len(tail) >= 4:
                                sink.add(tail)
                elif isinstance(v, list):
                    for item in v:
                        if isinstance(item, str) and len(item.strip()) >= 4:
                            sink.add(item.strip())
            else:
                _collect_secrets_from_obj(v, sink)
    elif isinstance(obj, list):
        for item in obj:
            _collect_secrets_from_obj(item, sink)


def _gather_extra_secrets(
    cfg: dict[str, Any],
    *,
    data_dir: Path | None = None,
    project_root: Path | None = None,
) -> list[str]:
    sink: set[str] = set()
    _collect_secrets_from_obj(cfg, sink)
    try:
        tok = get_local_auth_token()
        if isinstance(tok, str) and len(tok.strip()) >= 8:
            sink.add(tok.strip())
    except Exception:
        pass
    try:
        mcp_cfgs = load_mcp_server_configs(data_dir=data_dir, project_root=project_root)
        for srv in mcp_cfgs.values():
            for sec in collect_secret_values(srv):
                if len(sec) >= 4:
                    sink.add(sec)
    except Exception:
        pass
    return sorted(sink, key=len, reverse=True)


def _safe_load_config(cfg_store: Any) -> dict[str, Any]:
    if cfg_store is None:
        return {}
    try:
        loaded = cfg_store.load()
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _resolve_active_project(cfg_store: Any, project_id: str | None) -> tuple[dict[str, Any] | None, Path | None]:
    if cfg_store is None:
        return None, None
    try:
        proj = cfg_store.get_project(project_id or None)
    except Exception:
        proj = None
    if not isinstance(proj, dict):
        return None, None
    raw_root = str(proj.get("root") or "").strip()
    if not raw_root:
        return proj, None
    try:
        return proj, Path(raw_root).resolve()
    except OSError:
        return proj, Path(raw_root)


def _read_version_and_build_info() -> tuple[str, dict[str, Any]]:
    version = str(__version__ or "unknown")
    broot = bundle_root()
    ver_candidates = [
        broot / "version.json",
        Path(__file__).resolve().parents[3] / "version.json",
    ]
    for vp in ver_candidates:
        if vp.is_file():
            try:
                data = json.loads(vp.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and data.get("version"):
                    version = str(data["version"]).strip()
                    break
            except Exception:
                continue

    build_meta: dict[str, Any] = {}
    build_candidates = [
        Path(__file__).resolve().parents[1] / "build_info.json",
        broot / "build_info.json",
        Path(__file__).resolve().parents[3] / "build_info.json",
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        build_candidates.insert(0, Path(meipass) / "build_info.json")
        build_candidates.insert(1, Path(meipass) / "gas" / "build_info.json")
    for bp in build_candidates:
        if bp.is_file():
            try:
                raw = json.loads(bp.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict):
                    build_meta = raw
                    break
            except Exception:
                continue

    git_sha = str(build_meta.get("gitSha") or build_meta.get("buildSha") or "").strip()
    git_dirty = build_meta.get("gitDirty")
    if git_dirty is None and "buildDirty" in build_meta:
        git_dirty = build_meta.get("buildDirty")
    return version, {
        "gitSha": git_sha[:12] if git_sha else "",
        "gitDirty": bool(git_dirty) if git_dirty is not None else None,
        "buildTime": str(build_meta.get("buildTime") or build_meta.get("builtAt") or "").strip(),
    }


def _find_cli_binary(name: str, explicit_path: str = "") -> bool:
    if explicit_path:
        try:
            p = Path(explicit_path).expanduser()
            if p.is_file() and os.access(str(p), os.X_OK):
                return True
        except OSError:
            pass
    if shutil.which(name):
        return True
    if os.name == "nt" and shutil.which(f"{name}.exe"):
        return True
    if os.name != "nt":
        for base in (Path.home() / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
            cand = base / name
            try:
                if cand.is_file() and os.access(str(cand), os.X_OK):
                    return True
            except OSError:
                continue
    return False


def _check_runtime(data_dir: Path) -> dict[str, Any]:
    version, build_info = _read_version_and_build_info()
    py_ver = platform.python_version()
    plat = f"{platform.system()} {platform.machine()}"

    disk_target = data_dir if data_dir.exists() else (data_dir.parent if data_dir.parent.exists() else Path.cwd())
    free_gb: float | None = None
    total_gb: float | None = None
    try:
        usage = shutil.disk_usage(disk_target)
        free_gb = round(usage.free / (1024 ** 3), 2)
        total_gb = round(usage.total / (1024 ** 3), 2)
    except OSError:
        pass

    sha_label = build_info["gitSha"] or "dev"
    dirty_suffix = " (dirty)" if build_info["gitDirty"] is True else ""
    disk_label = f"{free_gb:.1f}GB 可用" if free_gb is not None else "磁盘未知"

    if free_gb is not None and free_gb < (_MIN_DISK_FREE_BYTES / (1024 ** 3)):
        status = "warn"
        fix_hint = "当前磁盘剩余空间低于 3GB，请清理缓存或导出产物以避免写入失败。"
    elif free_gb is None:
        status = "warn"
        fix_hint = "未能读取磁盘剩余空间，请确认数据目录权限正常。"
    else:
        status = "ok"
        fix_hint = ""

    return {
        "id": "runtime",
        "category": "runtime",
        "label": "运行环境与磁盘",
        "status": status,
        "summary": f"v{version} [{sha_label}{dirty_suffix}] · Python {py_ver} · {plat} · {disk_label}",
        "fixHint": fix_hint,
        "details": {
            "version": version,
            "gitSha": build_info["gitSha"],
            "gitDirty": build_info["gitDirty"],
            "pythonVersion": py_ver,
            "platform": plat,
            "diskFreeGb": free_gb,
            "diskTotalGb": total_gb,
        },
    }


def _check_ai_channels(cfg: dict[str, Any]) -> dict[str, Any]:
    eng = cfg.get("engine") if isinstance(cfg.get("engine"), dict) else {}
    agy_ok = _find_cli_binary("agy", str(eng.get("agyBin") or ""))
    codex_ok = _find_cli_binary("codex", str(eng.get("codexBin") or ""))

    openai_ok = bool(str(eng.get("openaiApiKey") or "").strip())
    gkeys = eng.get("geminiApiKeys") if isinstance(eng.get("geminiApiKeys"), list) else []
    gemini_ok = any(isinstance(k, str) and bool(k.strip()) for k in gkeys)
    cprovs = eng.get("customProviders") if isinstance(eng.get("customProviders"), list) else []
    custom_configured = sum(
        1 for p in cprovs if isinstance(p, dict) and bool(str(p.get("apiKey") or "").strip())
    )
    active_provider = str(eng.get("provider") or "cli_agy").strip()

    configured_labels: list[str] = []
    if openai_ok:
        configured_labels.append("OpenAI 兼容 API（已配置）")
    if gemini_ok:
        configured_labels.append("Gemini API（已配置）")
    if custom_configured > 0:
        configured_labels.append(f"自定义提供商 x{custom_configured}（已配置）")

    cli_parts = [
        f"agy={'可用' if agy_ok else '未安装'}",
        f"codex={'可用' if codex_ok else '未安装'}",
    ]
    api_summary = "、".join(configured_labels) if configured_labels else "未配置 API 密钥"
    any_channel = agy_ok or codex_ok or openai_ok or gemini_ok or custom_configured > 0

    active_ready = (
        (active_provider == "cli_agy" and agy_ok)
        or (active_provider == "cli_codex" and codex_ok)
        or (active_provider == "openai_compat" and openai_ok)
        or (active_provider == "gemini_api" and gemini_ok)
        or (active_provider.startswith("custom:") and custom_configured > 0)
    )

    if active_ready:
        status = "ok"
        fix_hint = ""
    elif any_channel:
        status = "warn"
        fix_hint = f"当前选中的通道 {active_provider} 未就绪，请在设置中补齐配置或切换至已可用通道。"
    else:
        status = "missing"
        fix_hint = "未检测到 agy/codex CLI 且未配置任何 API 提供商，请安装 CLI 或在设置中填入 API Key。"

    return {
        "id": "ai_channels",
        "category": "ai",
        "label": "AI 引擎通道",
        "status": status,
        "summary": f"当前通道 {active_provider} · {', '.join(cli_parts)} · {api_summary}",
        "fixHint": fix_hint,
        "details": {
            "activeProvider": active_provider,
            "agyAvailable": agy_ok,
            "codexAvailable": codex_ok,
            "openaiConfigured": openai_ok,
            "geminiConfigured": gemini_ok,
            "customProvidersConfigured": custom_configured,
        },
    }


def _check_vision_voice(data_dir: Path) -> dict[str, Any]:
    ort_ok = importlib.util.find_spec("onnxruntime") is not None
    broot = bundle_root()

    sam_candidates = [
        data_dir / "models" / "mobilesam",
        broot / "models" / "mobilesam",
    ]
    sam_dir_exists = False
    sam_weights_ready = False
    for d in sam_candidates:
        try:
            if d.is_dir():
                sam_dir_exists = True
                enc = d / "mobile_sam_image_encoder.onnx"
                dec = d / "sam_mask_decoder_multi.onnx"
                if enc.is_file() and dec.is_file() and enc.stat().st_size > 1_000_000 and dec.stat().st_size > 1_000_000:
                    sam_weights_ready = True
                    break
        except OSError:
            continue

    voice_candidates = [
        data_dir / "models" / "voice",
        broot / "models" / "voice",
    ]
    voice_onnx_count = 0
    for d in voice_candidates:
        try:
            if d.is_dir():
                for fp in d.rglob("*.onnx"):
                    if fp.is_file() and fp.stat().st_size > 10_000:
                        voice_onnx_count += 1
                if voice_onnx_count > 0:
                    break
        except OSError:
            continue

    voice_ready = voice_onnx_count > 0
    if ort_ok and sam_weights_ready and voice_ready:
        status = "ok"
        fix_hint = ""
    elif ort_ok or sam_weights_ready or voice_ready or sam_dir_exists:
        status = "warn"
        missing_parts: list[str] = []
        if not ort_ok:
            missing_parts.append("onnxruntime")
        if not sam_weights_ready:
            missing_parts.append("MobileSAM 权重")
        if not voice_ready:
            missing_parts.append("语音模型")
        fix_hint = f"部分视觉/语音组件缺失（{', '.join(missing_parts)}），可按需安装或下载对应模型。"
    else:
        status = "missing"
        fix_hint = "未检测到 onnxruntime 及本地视觉/语音模型，安装后可启用点选抠图与实时语音。"

    return {
        "id": "vision_voice",
        "category": "media",
        "label": "视觉与语音模型",
        "status": status,
        "summary": (
            f"onnxruntime={'已安装' if ort_ok else '未安装'} · "
            f"MobileSAM={'就绪' if sam_weights_ready else ('目录存在但权重缺失' if sam_dir_exists else '缺失')} · "
            f"语音模型={f'{voice_onnx_count} 个 onnx' if voice_ready else '缺失'}"
        ),
        "fixHint": fix_hint,
        "details": {
            "onnxruntimeInstalled": ort_ok,
            "mobileSamDirExists": sam_dir_exists,
            "mobileSamReady": sam_weights_ready,
            "voiceModelFiles": voice_onnx_count,
        },
    }


def _detect_browser_binary() -> tuple[bool, str]:
    try:
        from .web.preview import _find_chromium_binary

        found = _find_chromium_binary()
        if found:
            return True, Path(found).name
    except Exception:
        pass
    env_bin = os.environ.get("GAMECRAFT_BROWSER_BIN", "").strip()
    candidates = [
        env_bin,
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        shutil.which("msedge") or "",
        shutil.which("chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("google-chrome") or "",
    ]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return True, Path(cand).name
    return False, ""


def _check_browser() -> dict[str, Any]:
    found, binary_name = _detect_browser_binary()
    return {
        "id": "browser",
        "category": "verification",
        "label": "无头验证浏览器",
        "status": "ok" if found else "missing",
        "summary": f"已检测到 {binary_name}" if found else "未检测到 Chrome / Chromium / Edge",
        "fixHint": "" if found else "安装 Chrome / Edge / Chromium 或设置 GAMECRAFT_BROWSER_BIN 以启用 web.verify。",
        "details": {"installed": found, "binaryName": binary_name},
    }


def _check_cad_3d() -> dict[str, Any]:
    forma_ok = False
    forma_kind = ""
    try:
        from .forma_runner import find_sculta_command

        _cmd, forma_kind = find_sculta_command()
        forma_ok = True
    except Exception:
        forma_ok = bool(shutil.which("forma") or shutil.which("forma-3d") or shutil.which("sculta-3d") or shutil.which("sculta"))
        forma_kind = "forma" if forma_ok else ""

    blender_ok = False
    try:
        from .blender_runner import find_blender_exe

        find_blender_exe()
        blender_ok = True
    except Exception:
        blender_ok = bool(shutil.which("blender"))

    if forma_ok and blender_ok:
        status = "ok"
        fix_hint = ""
    elif forma_ok or blender_ok:
        status = "warn"
        missing_name = "Blender" if forma_ok else "Forma/Sculta"
        fix_hint = f"未检测到 {missing_name}，可按需安装以解锁完整 3D 建模与无头质检管线。"
    else:
        status = "missing"
        fix_hint = "未检测到 Forma/Sculta 与 Blender，安装后可启用本地 3D 模型生成与质检。"

    return {
        "id": "cad_3d",
        "category": "assets3d",
        "label": "3D 建模工具链",
        "status": status,
        "summary": f"Forma/Sculta={'可用' if forma_ok else '未安装'} · Blender={'可用' if blender_ok else '未安装'}",
        "fixHint": fix_hint,
        "details": {
            "formaAvailable": forma_ok,
            "formaEngine": forma_kind,
            "blenderAvailable": blender_ok,
        },
    }


def _probe_roblox_studio() -> bool:
    env_bin = os.environ.get("ROBLOX_STUDIO_MCP_EXE", "").strip()
    if env_bin and Path(env_bin).is_file():
        return True
    if sys.platform == "darwin":
        for cand in (
            Path("/Applications/RobloxStudio.app"),
            Path.home() / "Applications" / "RobloxStudio.app",
        ):
            try:
                if cand.exists():
                    return True
            except OSError:
                continue
        return False
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            try:
                if (Path(local_app) / "Roblox" / "mcp.bat").is_file():
                    return True
            except OSError:
                pass
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Roblox\RobloxStudio"):
                return True
        except OSError:
            return False
    return False


def _probe_godot4_fallback() -> dict[str, Any]:
    candidates = [
        os.environ.get("GODOT4_BIN", "").strip(),
        shutil.which("godot4") or "",
        shutil.which("godot") or "",
        "/Applications/Godot.app/Contents/MacOS/Godot",
        "/Applications/Godot_mono.app/Contents/MacOS/Godot",
    ]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return {"installed": True, "path": cand, "version": None, "major": None, "isGodot4": True}
    return {"installed": False, "path": "", "version": None, "major": None, "isGodot4": False}


def _check_engines() -> dict[str, Any]:
    roblox_ok = _probe_roblox_studio()

    godot_info: dict[str, Any]
    try:
        from .godot4.cli_runner import detect_godot4_cli

        raw = detect_godot4_cli()
        godot_info = raw if isinstance(raw, dict) else _probe_godot4_fallback()
    except Exception:
        godot_info = _probe_godot4_fallback()
    godot_installed = bool(godot_info.get("installed"))
    godot4_ok = bool(godot_info.get("isGodot4"))
    godot_ver = str(godot_info.get("version") or "").strip()

    wx_ok = False
    tt_ok = False
    try:
        from .portable2d.target_probe import _probe_ide

        wx_ok = bool((_probe_ide("mini_wx") or {}).get("installed"))
        tt_ok = bool((_probe_ide("mini_tt") or {}).get("installed"))
    except Exception:
        pass

    installed_count = sum(1 for flag in (roblox_ok, godot4_ok, wx_ok, tt_ok) if flag)
    godot_label = f"Godot {'4' if godot4_ok else '旧版'} ({godot_ver})" if (godot_installed and godot_ver) else (
        "Godot 4" if godot4_ok else ("Godot 旧版" if godot_installed else "未安装")
    )

    if installed_count >= 1:
        status = "ok"
        fix_hint = ""
    elif godot_installed and not godot4_ok:
        status = "warn"
        fix_hint = "检测到旧版 Godot，建议升级至 Godot 4.x 以启用无头工程校验。"
    else:
        status = "missing"
        fix_hint = "未检测到 Roblox Studio / Godot 4 / 微信或抖音小游戏开发者工具，可按目标平台安装。"

    return {
        "id": "engines",
        "category": "engines",
        "label": "目标游戏引擎",
        "status": status,
        "summary": (
            f"Roblox Studio={'已安装' if roblox_ok else '未安装'} · "
            f"Godot={godot_label} · "
            f"微信小游戏工具={'已安装' if wx_ok else '未安装'} · "
            f"抖音小游戏工具={'已安装' if tt_ok else '未安装'}"
        ),
        "fixHint": fix_hint,
        "details": {
            "robloxStudioInstalled": roblox_ok,
            "godotInstalled": godot_installed,
            "godot4Ready": godot4_ok,
            "godotVersion": godot_ver or None,
            "wechatDevtoolsInstalled": wx_ok,
            "douyinDevtoolsInstalled": tt_ok,
        },
    }


def _check_mcp(data_dir: Path, project_root: Path | None) -> dict[str, Any]:
    try:
        cfgs = load_mcp_server_configs(data_dir=data_dir, project_root=project_root)
    except Exception:
        cfgs = {}

    total = len(cfgs)
    enabled = sum(1 for c in cfgs.values() if getattr(c, "enabled", False))
    allow_writes = sum(1 for c in cfgs.values() if getattr(c, "allow_writes", False))

    if enabled >= 1:
        status = "ok"
        fix_hint = ""
    elif total >= 1:
        status = "warn"
        fix_hint = "外部 MCP 服务均已禁用，如需调用外部工具请在配置中启用。"
    else:
        status = "warn"
        fix_hint = "尚未配置外部 MCP 服务（可选，可在需要对接 Godot/Blender/第三方工具时添加）。"

    return {
        "id": "mcp",
        "category": "mcp",
        "label": "外部 MCP 扩展",
        "status": status,
        "summary": f"已配置 {total} 个（启用 {enabled} 个，allowWrites {allow_writes} 个）",
        "fixHint": fix_hint,
        "details": {
            "total": total,
            "enabled": enabled,
            "allowWrites": allow_writes,
        },
    }


def _check_workspace(proj: dict[str, Any] | None, project_root: Path | None) -> dict[str, Any]:
    if not proj or project_root is None:
        return {
            "id": "workspace",
            "category": "workspace",
            "label": "当前工作区",
            "status": "missing",
            "summary": "未找到当前工程配置",
            "fixHint": "请在侧边栏新建或打开一个游戏工程目录。",
            "details": {"reachable": False, "progressLedgerExists": False, "projectId": ""},
        }

    pid = str(proj.get("id") or "").strip()
    kind = str(proj.get("kind") or "unknown").strip()
    try:
        reachable = project_root.is_dir()
    except OSError:
        reachable = False
    ledger_path = project_root / ".gamecraft" / "progress_ledger.json"
    try:
        ledger_exists = reachable and ledger_path.is_file()
    except OSError:
        ledger_exists = False

    if reachable and ledger_exists:
        status = "ok"
        fix_hint = ""
        summary = f"工程 {pid}（{kind}）可达 · 进度账本已存在"
    elif reachable:
        status = "warn"
        fix_hint = "尚未生成 .gamecraft/progress_ledger.json，执行一次任务规划或进度更新后将自动建立。"
        summary = f"工程 {pid}（{kind}）可达 · 进度账本未初始化"
    else:
        status = "missing"
        fix_hint = "当前工程目录不存在或无访问权限，请在工程列表中重新定位。"
        summary = f"工程 {pid}（{kind}）目录不可达"

    return {
        "id": "workspace",
        "category": "workspace",
        "label": "当前工作区",
        "status": status,
        "summary": summary,
        "fixHint": fix_hint,
        "details": {
            "projectId": pid,
            "kind": kind,
            "reachable": reachable,
            "progressLedgerExists": ledger_exists,
        },
    }


def collect_environment_health(
    cfg_store: Any,
    data_dir: Path,
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Run real, honest 8-dimension host environment health checks with strict secret/path redaction."""
    dd = Path(data_dir)
    cfg = _safe_load_config(cfg_store)
    proj, project_root = _resolve_active_project(cfg_store, project_id)
    extra_secrets = _gather_extra_secrets(cfg, data_dir=dd, project_root=project_root)
    path_replacements = _collect_host_path_replacements(cfg, data_dir=dd, project_root=project_root)

    checks = [
        _check_runtime(dd),
        _check_ai_channels(cfg),
        _check_vision_voice(dd),
        _check_browser(),
        _check_cad_3d(),
        _check_engines(),
        _check_mcp(dd, project_root),
        _check_workspace(proj, project_root),
    ]

    ok_count = sum(1 for c in checks if c["status"] == "ok")
    warn_count = sum(1 for c in checks if c["status"] == "warn")
    missing_count = sum(1 for c in checks if c["status"] == "missing")
    total = len(checks)
    readiness_pct = int(round(((ok_count + 0.5 * warn_count) / total) * 100)) if total else 0

    payload: dict[str, Any] = {
        "ok": True,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "platform": f"{platform.system()} {platform.machine()}",
        "readinessPct": readiness_pct,
        "summary": {
            "ok": ok_count,
            "warn": warn_count,
            "missing": missing_count,
            "total": total,
        },
        "checks": checks,
    }
    return sanitize_diagnostics_obj(
        payload,
        extra_secrets=extra_secrets,
        extra_path_replacements=path_replacements,
    )


def _read_tail_bytes(path: Path, max_bytes: int) -> str:
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > max_bytes:
            fh.seek(size - max_bytes)
        raw = fh.read(max_bytes)
    text = raw.decode("utf-8", errors="replace")
    if size > max_bytes:
        return f"[... truncated to last {max_bytes} bytes ...]\n{text}"
    return text


def _collect_redacted_usage_ledger_tail(
    data_dir: Path,
    extra_secrets: list[str],
    extra_path_replacements: list[tuple[str, str]] | None = None,
) -> str | None:
    ledger_path = data_dir / "agent_usage_ledger.jsonl"
    if not ledger_path.is_file():
        return None
    try:
        raw_text = ledger_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = [ln for ln in raw_text.splitlines() if ln.strip()]
    tail = lines[-_USAGE_LEDGER_TAIL_LINES:]
    out_lines: list[str] = []
    for line in tail:
        try:
            parsed = json.loads(line)
            safe_obj = sanitize_diagnostics_obj(
                parsed,
                extra_secrets=extra_secrets,
                extra_path_replacements=extra_path_replacements,
            )
            out_lines.append(json.dumps(safe_obj, ensure_ascii=False))
        except Exception:
            out_lines.append(
                redact_diagnostics_text(
                    line,
                    extra_secrets=extra_secrets,
                    extra_path_replacements=extra_path_replacements,
                )
            )
    return ("\n".join(out_lines) + "\n") if out_lines else ""


def _collect_redacted_recent_logs(
    data_dir: Path,
    extra_secrets: list[str],
    extra_path_replacements: list[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    logs_dir = data_dir / "logs"
    if not logs_dir.is_dir():
        return []
    logs_root = logs_dir.resolve()
    candidates: list[tuple[float, Path]] = []
    try:
        for entry in logs_dir.iterdir():
            if not entry.suffix.lower() in (".log", ".txt"):
                continue
            try:
                resolved = entry.resolve()
                if not resolved.is_relative_to(logs_root) or not resolved.is_file():
                    continue
                candidates.append((resolved.stat().st_mtime, resolved))
            except OSError:
                continue
    except OSError:
        return []

    candidates.sort(key=lambda item: item[0], reverse=True)
    collected: list[tuple[str, str]] = []
    used_names: set[str] = set()
    for _mtime, path in candidates[:_MAX_LOG_FILES]:
        try:
            tail_text = _read_tail_bytes(path, _MAX_LOG_TAIL_BYTES)
        except OSError:
            continue
        redacted = redact_diagnostics_text(
            tail_text,
            extra_secrets=extra_secrets,
            extra_path_replacements=extra_path_replacements,
        )
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", path.name) or "log.log"
        if not safe_name.endswith(".log"):
            safe_name = f"{safe_name}.log"
        arc_name = f"logs/{safe_name}"
        if arc_name in used_names:
            stem = safe_name[:-4]
            idx = 2
            while f"logs/{stem}_{idx}.log" in used_names:
                idx += 1
            arc_name = f"logs/{stem}_{idx}.log"
        used_names.add(arc_name)
        collected.append((arc_name, redacted))
    return collected


def build_redacted_diagnostics_zip(
    cfg_store: Any,
    data_dir: Path,
    *,
    project_id: str | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Build an in-memory strictly redacted diagnostics ZIP bundle and return (zip_bytes, manifest)."""
    dd = Path(data_dir)
    cfg = _safe_load_config(cfg_store)
    proj, project_root = _resolve_active_project(cfg_store, project_id)
    extra_secrets = _gather_extra_secrets(cfg, data_dir=dd, project_root=project_root)
    path_replacements = _collect_host_path_replacements(cfg, data_dir=dd, project_root=project_root)

    health = collect_environment_health(cfg_store, dd, project_id=project_id)
    config_sanitized = sanitize_diagnostics_obj(
        cfg,
        extra_secrets=extra_secrets,
        extra_path_replacements=path_replacements,
    )
    ledger_tail = _collect_redacted_usage_ledger_tail(dd, extra_secrets, path_replacements)
    recent_logs = _collect_redacted_recent_logs(dd, extra_secrets, path_replacements)

    entries: list[tuple[str, bytes]] = [
        (
            "environment_health.json",
            (json.dumps(health, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        ),
        (
            "config_sanitized.json",
            (json.dumps(config_sanitized, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        ),
    ]
    if ledger_tail is not None:
        entries.append(("usage_ledger_tail.jsonl", ledger_tail.encode("utf-8")))
    for arc_name, log_text in recent_logs:
        entries.append((arc_name, log_text.encode("utf-8")))

    # Final safety assertion pass on serialized payloads so extra_secrets can never sneak through
    safe_entries: list[tuple[str, bytes]] = []
    manifest_files: list[dict[str, Any]] = []
    for arc_name, raw_bytes in entries:
        text = redact_diagnostics_text(
            raw_bytes.decode("utf-8", errors="replace"),
            extra_secrets=extra_secrets,
            extra_path_replacements=path_replacements,
        )
        final_bytes = text.encode("utf-8")
        safe_entries.append((arc_name, final_bytes))
        manifest_files.append(
            {
                "path": arc_name,
                "sizeBytes": len(final_bytes),
                "sha256": hashlib.sha256(final_bytes).hexdigest()[:16],
            }
        )

    manifest: dict[str, Any] = sanitize_diagnostics_obj(
        {
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "redacted": True,
            "platform": f"{platform.system()} {platform.machine()}",
            "projectId": str((proj or {}).get("id") or "") if proj else "",
            "files": manifest_files,
            "redactionPolicy": {
                "apiKeysAndTokens": "replaced with [REDACTED]",
                "homeDirectories": "replaced with <HOME>",
                "projectAndDataDirs": "replaced with <PROJECT_ROOT> / <DATA_DIR>",
                "usageLedgerMaxLines": _USAGE_LEDGER_TAIL_LINES,
                "logMaxFiles": _MAX_LOG_FILES,
                "logMaxTailBytes": _MAX_LOG_TAIL_BYTES,
            },
        },
        extra_secrets=extra_secrets,
        extra_path_replacements=path_replacements,
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        for arc_name, data in safe_entries:
            zf.writestr(arc_name, data)

    return buf.getvalue(), manifest
