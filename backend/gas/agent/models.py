"""Pluggable multi-model adapters: Antigravity/Codex streaming CLIs, Gemini, OpenAI-compat, and Anthropic."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import base64
from functools import lru_cache
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid
from typing import Any, Awaitable, Callable

import httpx

from ..config import SNAPSHOTS_DIR
from ..engines.proxy import build_subprocess_env, create_async_http_client, format_network_error

ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]

_AGY_MODELS_CACHE: tuple[tuple, float, list[dict[str, str]]] | None = None
_AGY_CATALOG_TASKS: dict[tuple, asyncio.Task] = {}

# Shared cross-turn API key cooldown & round-robin registry
_KEY_COOLDOWNS: dict[str, float] = {}
_KEY_POOL_CURSOR: dict[str, int] = {}


def _key_fp(bucket: str, key: str) -> str:
    return f"{bucket}:{key[:6]}:{key[-6:]}:{len(key)}"


def _select_ordered_keys(bucket: str, keys: list[str], *, exclude_cooled: bool = True) -> list[str]:
    if not keys:
        return []
    now = time.monotonic()
    n = len(keys)
    start = _KEY_POOL_CURSOR.get(bucket, 0) % n if n > 1 else 0
    rotated = [keys[(start + i) % n] for i in range(n)]
    healthy: list[str] = []
    cooled: list[tuple[float, str]] = []
    for k in rotated:
        exp = _KEY_COOLDOWNS.get(_key_fp(bucket, k), 0.0)
        if exp > now:
            cooled.append((exp, k))
        else:
            healthy.append(k)
    if exclude_cooled:
        return healthy
    cooled.sort(key=lambda x: x[0])
    return healthy + [k for _, k in cooled]


def _shortest_cooldown_sec(bucket: str, keys: list[str]) -> float:
    if not keys:
        return 0.0
    now = time.monotonic()
    rem = [max(0.0, _KEY_COOLDOWNS.get(_key_fp(bucket, k), 0.0) - now) for k in keys]
    return min(rem) if rem else 0.0


async def _await_cooldown_keys(bucket: str, keys: list[str], wait_s: float) -> list[str]:
    """Wait until at least one cooled key expires, tolerating coarse timer ticks (e.g. Windows 15.6ms)."""
    deadline = time.monotonic() + max(0.05, wait_s) + 0.25
    sleep_for = max(0.05, wait_s + 0.03)
    while True:
        await asyncio.sleep(sleep_for)
        avail = _select_ordered_keys(bucket, keys, exclude_cooled=True)
        if avail:
            return avail
        rem = _shortest_cooldown_sec(bucket, keys)
        if rem <= 0.0:
            return _select_ordered_keys(bucket, keys, exclude_cooled=True)
        if time.monotonic() >= deadline or rem > 0.25:
            return []
        sleep_for = max(0.02, rem + 0.02)


def _mark_key_cooldown(bucket: str, key: str, status_code: int, retry_after_hdr: str | None = None) -> float:
    ra = 0.0
    if retry_after_hdr:
        try:
            ra = float(retry_after_hdr.strip())
        except ValueError:
            ra = 0.0
    ttl = max(5.0, min(600.0, ra)) if ra > 0 else (45.0 if status_code == 429 else 15.0)
    _KEY_COOLDOWNS[_key_fp(bucket, key)] = time.monotonic() + ttl
    return ttl


def _mark_key_success(bucket: str, orig_keys: list[str], key: str) -> None:
    _KEY_COOLDOWNS.pop(_key_fp(bucket, key), None)
    if orig_keys:
        try:
            _KEY_POOL_CURSOR[bucket] = orig_keys.index(key)
        except ValueError:
            pass


def _encode_image_b64(path: Path, *, max_side: int = 1024, jpeg_quality: int = 80) -> tuple[str, str]:
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    mime = "image/jpeg" if suffix in (".jpg", ".jpeg") else "image/webp" if suffix == ".webp" else "image/png"
    # Downscale / compress raster screenshots & concept art by pixel dimension (even small-byte high-res PNGs cost vision tokens!)
    if suffix in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as im:
                if not getattr(im, "is_animated", False):
                    w, h = im.size
                    need_resize = max(w, h) > max_side
                    need_reencode = need_resize or (suffix in (".png", ".bmp") and len(raw) > 90_000)
                    if need_reencode:
                        work = im
                        if need_resize:
                            scale = max_side / float(max(w, h))
                            nw = max(1, int(round(w * scale)))
                            nh = max(1, int(round(h * scale)))
                            work = work.resize((nw, nh), Image.Resampling.LANCZOS)
                        if work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info):
                            rgba = work.convert("RGBA")
                            bg = Image.new("RGB", rgba.size, (20, 24, 34))
                            bg.paste(rgba, mask=rgba.split()[-1])
                            work = bg
                        elif work.mode != "RGB":
                            work = work.convert("RGB")
                        buf = io.BytesIO()
                        work.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
                        comp = buf.getvalue()
                        if len(comp) < len(raw):
                            return "image/jpeg", base64.b64encode(comp).decode("ascii")
        except Exception:
            pass
    return mime, base64.b64encode(raw).decode("ascii")


def _posix_bin_candidates(name: str) -> list[str]:
    if os.name == "nt":
        return []
    home = Path.home()
    return [
        f"/opt/homebrew/bin/{name}",
        f"/usr/local/bin/{name}",
        str(home / ".local" / "bin" / name),
        str(home / ".npm-global" / "bin" / name),
        str(home / ".volta" / "bin" / name),
    ]


def find_agy_bin(custom: str = "") -> str:
    if custom:
        path = Path(custom).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.absolute())
        raise FileNotFoundError("设置中的 agy CLI 路径无效。")
    cands = [
        shutil.which("agy"),
        shutil.which("agy.EXE"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.EXE") if os.name == "nt" else "",
        *_posix_bin_candidates("agy"),
        str(Path.home() / ".antigravity" / "bin" / "agy"),
        "/Applications/Antigravity.app/Contents/Resources/app/bin/agy",
    ]
    for cand in cands:
        if cand and os.path.isfile(cand):
            return cand
    raise FileNotFoundError("Antigravity CLI (agy) not found. Configure path in Settings or switch model channel.")


def find_codex_bin(custom: str = "") -> str:
    if custom:
        path = Path(custom).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.absolute())
        raise FileNotFoundError("设置中的 Codex CLI 路径无效，请重新选择可执行文件。")
    cands = [
        shutil.which("codex"),
        shutil.which("codex.exe"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe") if os.name == "nt" else "",
        *_posix_bin_candidates("codex"),
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    ]
    for cand in cands:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    raise FileNotFoundError("未找到 Codex CLI，请在设置中选择本机 Codex 可执行文件。")


def find_claude_bin(custom: str = "") -> str:
    if custom and os.path.isfile(custom):
        return custom
    appdata = os.environ.get("APPDATA", "")
    local_app = os.environ.get("LOCALAPPDATA", "")
    cands = [
        str(Path(appdata) / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe") if (os.name == "nt" and appdata) else "",
        str(Path(local_app) / "Programs" / "claude-code" / "claude.exe") if (os.name == "nt" and local_app) else "",
        shutil.which("claude.exe"),
        shutil.which("claude.cmd"),
        shutil.which("claude"),
        *_posix_bin_candidates("claude"),
    ]
    for cand in cands:
        if cand and os.path.isfile(cand):
            return cand
    raise FileNotFoundError("Claude Code CLI (claude) not found. Install @anthropic-ai/claude-code or switch model channel.")


def discover_claude_models() -> list[dict[str, str]]:
    return [
        {"id": "claude-sonnet-4-5", "label": "Claude Sonnet 4.5 (订阅)"},
        {"id": "claude-opus-4-1", "label": "Claude Opus 4.1 (订阅)"},
        {"id": "claude-haiku-4-5", "label": "Claude Haiku 4.5 (快速)"},
    ]


def find_gemini_cli_bin(custom: str = "") -> str:
    if custom and os.path.isfile(custom):
        return custom
    appdata = os.environ.get("APPDATA", "")
    local_app = os.environ.get("LOCALAPPDATA", "")
    cands = [
        shutil.which("gemini.exe"),
        shutil.which("gemini.cmd"),
        shutil.which("gemini"),
        str(Path(appdata) / "npm" / "gemini.cmd") if (os.name == "nt" and appdata) else "",
        str(Path(local_app) / "npm" / "gemini.cmd") if (os.name == "nt" and local_app) else "",
        *_posix_bin_candidates("gemini"),
    ]
    for cand in cands:
        if cand and os.path.isfile(cand):
            return cand
    raise FileNotFoundError(
        "Gemini CLI (gemini) not found. Install via `npm install -g @google/gemini-cli` and run `gemini` once to sign in."
    )


def discover_gemini_cli_models() -> list[dict[str, str]]:
    return [
        {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro (官方 OAuth)"},
        {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash (极速)"},
        {"id": "gemini-3-pro-preview", "label": "Gemini 3 Pro Preview"},
        {"id": "gemini-3-flash-preview", "label": "Gemini 3 Flash Preview"},
        {"id": "auto", "label": "Auto (Gemini CLI 自动路由)"},
    ]


# ---------------------------------------------------------------------------
# Live Local Model Discovery (agy models + codex catalog + remote /models)
# ---------------------------------------------------------------------------

def _discover_agy_models_sync(agy_bin: str = "") -> list[dict[str, str]]:
    try:
        exe = find_agy_bin(agy_bin)
    except FileNotFoundError:
        return []
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [exe, "models"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=build_subprocess_env(),
            **kwargs,
        )
    except Exception:
        return []
    out: list[dict[str, str]] = []
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        if not line or line.lower().startswith("fetching"):
            continue
        if "\t" in line:
            mid, label = line.split("\t", 1)
        else:
            parts = line.split(None, 1)
            mid = parts[0]
            label = parts[1] if len(parts) > 1 else parts[0]
        mid = mid.strip()
        label = label.strip()
        if mid:
            out.append({"id": mid, "label": label or mid})
    return out


def _agy_catalog_scope(agy_bin: str):
    from .runtime.turn_transport import _credentials_for, _stat
    try:
        exe = find_agy_bin(agy_bin)
    except FileNotFoundError:
        exe = agy_bin
    return exe, _stat(Path(exe)) if exe else None, _credentials_for("cli_agy")


async def discover_agy_models(agy_bin: str = "", force: bool = False) -> list[dict[str, str]]:
    """Share concurrent UI/startup scans. Never reuse another login's catalog."""
    scope = await asyncio.to_thread(_agy_catalog_scope, agy_bin)
    cache = _AGY_MODELS_CACHE
    if not force and cache and cache[0] == scope and time.monotonic() - cache[1] < 300:
        return cache[2]

    async def scan():
        global _AGY_MODELS_CACHE
        rows = await asyncio.to_thread(_discover_agy_models_sync, agy_bin)
        if await asyncio.to_thread(_agy_catalog_scope, agy_bin) != scope:
            return []
        if rows:
            _AGY_MODELS_CACHE = (scope, time.monotonic(), rows)
        return rows

    key = (asyncio.get_running_loop(), scope)
    pending = _AGY_CATALOG_TASKS.get(key)
    if pending is None:
        pending = asyncio.create_task(scan())
        _AGY_CATALOG_TASKS[key] = pending
        pending.add_done_callback(lambda _: _AGY_CATALOG_TASKS.pop(key, None))
    return await asyncio.shield(pending)


_EFFORT_ORDER: tuple[str, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "ultra",
    "persistent",
)
_EFFORT_RANK: dict[str, int] = {name: idx for idx, name in enumerate(_EFFORT_ORDER)}
_CODEX_CLI_EFFORTS: frozenset[str] = frozenset(_EFFORT_ORDER)
_API_CLI_ONLY_EFFORTS: frozenset[str] = frozenset(("ultra", "persistent"))
_EFFORT_LABELS: dict[str, str] = {
    "none": "关闭",
    "minimal": "极低",
    "low": "低",
    "medium": "中",
    "high": "高",
    "xhigh": "超高",
    "max": "极限",
    "ultra": "超限",
    "persistent": "持续",
}
_EFFORT_DEFAULT_DESCRIPTIONS: dict[str, str] = {
    "none": "关闭额外思考",
    "minimal": "极轻思考，最快响应",
    "low": "较轻思考，快速响应",
    "medium": "平衡速度与推理深度",
    "high": "更深推理，适合复杂问题",
    "xhigh": "超高深度推理",
    "max": "最大推理深度",
    "ultra": "最大推理并自动拆分委派",
    "persistent": "面向长耗时任务的持续推理",
}
_VENDOR_PREFIX_RULES: tuple[tuple[tuple[str, ...], tuple[str, str]], ...] = (
    (("gpt-", "o1", "o3", "o4", "codex", "chatgpt"), ("openai", "OpenAI")),
    (("gemini", "gemma", "palm"), ("google", "Google")),
    (("claude",), ("anthropic", "Anthropic")),
    (("deepseek",), ("deepseek", "DeepSeek")),
    (("qwen", "qwq"), ("qwen", "通义千问")),
    (("grok",), ("xai", "xAI")),
    (("llama",), ("meta", "Meta")),
    (("mistral", "mixtral", "codestral", "pixtral"), ("mistral", "Mistral")),
    (("glm", "chatglm"), ("zhipu", "智谱 GLM")),
    (("kimi", "moonshot"), ("moonshot", "月之暗面 Kimi")),
    (("minimax", "abab"), ("minimax", "MiniMax")),
)
_AGY_FAMILY_LABEL_SUFFIX_RE = re.compile(
    r"\s*\((?:none|minimal|low|medium|high|xhigh|max)\)\s*$",
    re.IGNORECASE,
)


def infer_model_vendor(model_id: str, provider: str = "", protocol: str = "") -> tuple[str, str]:
    """Classify a model into (vendor_id, vendor_label) using model slug first, then provider/protocol fallback."""
    mid = str(model_id or "").strip().lower()
    prov = str(provider or "").strip().lower()
    proto = str(protocol or "").strip().lower()
    candidates = [mid.rsplit("/", 1)[-1].strip()] if "/" in mid else [mid]
    if "/" in mid:
        candidates.append(mid.split("/", 1)[0].strip())
    for cand in candidates:
        if not cand:
            continue
        for prefixes, vendor in _VENDOR_PREFIX_RULES:
            if cand.startswith(prefixes):
                return vendor
    if prov == "cli_codex" or prov.startswith("openai"):
        return ("openai", "OpenAI")
    if prov in ("gemini", "gemini_api", "cli_gemini") or proto == "gemini":
        return ("google", "Google")
    if prov == "cli_claude" or proto == "anthropic" or "anthropic" in prov:
        return ("anthropic", "Anthropic")
    return ("other", "其他")


def _build_effort_levels(
    efforts: list[str] | tuple[str, ...],
    descriptions: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    desc_map = descriptions or {}
    unique = {
        str(eff).strip().lower()
        for eff in efforts
        if str(eff).strip().lower() in _EFFORT_RANK
    }
    ordered = sorted(unique, key=lambda name: _EFFORT_RANK[name])
    return [
        {
            "value": eff,
            "label": _EFFORT_LABELS.get(eff, eff.upper()),
            "description": desc_map.get(eff) or _EFFORT_DEFAULT_DESCRIPTIONS.get(eff, ""),
        }
        for eff in ordered
    ]


def _pick_default_effort(levels: list[dict[str, str]], preferred: str = "") -> str:
    vals = [str(lv.get("value") or "").lower() for lv in levels if isinstance(lv, dict)]
    if not vals:
        return ""
    pref = str(preferred or "").strip().lower()
    if pref and pref in vals:
        return pref
    for cand in ("high", "medium", "low"):
        if cand in vals:
            return cand
    return vals[-1]


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()


def _codex_model_metadata_map() -> dict[str, dict[str, Any]]:
    """Read real model display names and reasoning effort metadata from local Codex caches."""
    meta: dict[str, dict[str, Any]] = {}
    for name in ("models_cache.json", "cc-switch-model-catalog.json"):
        try:
            data = json.loads((_codex_home() / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("models"), list):
            continue
        for item in data["models"]:
            if not isinstance(item, dict):
                continue
            slug = str(item.get("slug") or item.get("id") or "").strip()
            if not slug:
                continue
            raw_levels = item.get("supported_reasoning_levels")
            seen_effs: set[str] = set()
            norm_levels: list[dict[str, str]] = []
            if isinstance(raw_levels, list):
                for lv in raw_levels:
                    if isinstance(lv, dict):
                        eff = str(lv.get("effort") or lv.get("value") or "").strip().lower()
                        desc = str(lv.get("description") or "").strip()
                    elif isinstance(lv, str):
                        eff = lv.strip().lower()
                        desc = ""
                    else:
                        continue
                    if not eff or eff not in _EFFORT_RANK or eff in seen_effs:
                        continue
                    seen_effs.add(eff)
                    norm_levels.append({"effort": eff, "description": desc})
                norm_levels.sort(key=lambda row: _EFFORT_RANK[row["effort"]])
            entry = {
                "slug": slug,
                "display_name": str(item.get("display_name") or slug).strip() or slug,
                "default_reasoning_level": str(item.get("default_reasoning_level") or "").strip().lower(),
                "supported_reasoning_levels": norm_levels,
                "visibility": str(item.get("visibility") or "list"),
            }
            meta.setdefault(slug, entry)
    return meta


def _lookup_codex_model_metadata(
    model_id: str,
    meta_map: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    mid = str(model_id or "").strip()
    if not mid or not meta_map:
        return None
    if mid in meta_map:
        return meta_map[mid]
    low = mid.lower()
    lower_map = {k.lower(): v for k, v in meta_map.items()}
    if low in lower_map:
        return lower_map[low]
    if "/" in mid:
        leaf = mid.rsplit("/", 1)[-1].strip()
        if leaf in meta_map:
            return meta_map[leaf]
        if leaf.lower() in lower_map:
            return lower_map[leaf.lower()]
    return None


def codex_default_model() -> str:
    try:
        import tomllib
        with (_codex_home() / "config.toml").open("rb") as f:
            return str(tomllib.load(f).get("model") or "").strip()
    except (OSError, ValueError, ImportError):
        return ""


def discover_codex_models() -> list[dict[str, Any]]:
    # A cache can lag behind the account. Never silently replace an explicit model.
    meta_map = _codex_model_metadata_map()
    models: dict[str, str] = {}
    default = codex_default_model()
    if default:
        models[default] = f"{default} (默认)"
    for slug, info in meta_map.items():
        if info.get("visibility", "list") != "list":
            continue
        models.setdefault(slug, str(info.get("display_name") or slug))
    out: list[dict[str, Any]] = []
    for slug, label in models.items():
        info = _lookup_codex_model_metadata(slug, meta_map)
        raw_levels = info.get("supported_reasoning_levels") if info else []
        eff_names = [row["effort"] for row in raw_levels] if isinstance(raw_levels, list) else []
        eff_descs = {row["effort"]: row["description"] for row in raw_levels} if isinstance(raw_levels, list) else {}
        levels = _build_effort_levels(eff_names, eff_descs)
        default_eff = _pick_default_effort(levels, str(info.get("default_reasoning_level") or "") if info else "")
        out.append({
            "id": slug,
            "label": label,
            "defaultEffort": default_eff,
            "effortLevels": levels,
        })
    return out


def _heuristic_effort_spec(model_id: str) -> tuple[list[str], str]:
    mid = str(model_id or "").strip().lower()
    leaf = mid.rsplit("/", 1)[-1].strip() if "/" in mid else mid
    # Explicit non-reasoning families first
    if leaf.startswith(("gpt-4o", "gpt-4.1", "gpt-4-turbo", "gpt-3.5")):
        return ([], "")
    if leaf.startswith(("gemini-2.0", "gemini-1.5")):
        return ([], "")
    if leaf.startswith("claude-haiku"):
        return ([], "")
    if leaf.startswith(("deepseek-chat", "deepseek-v3")):
        return ([], "")
    # Known reasoning families
    if leaf.startswith(("o1", "o3", "o4")):
        return (["low", "medium", "high"], "medium")
    if leaf.startswith(("gpt-5", "gpt-6")):
        return (["low", "medium", "high", "xhigh"], "high")
    if leaf.startswith(("gemini-4",)):
        return (["low", "medium", "high", "xhigh"], "high")
    if leaf == "gemini-3.8-flash":
        return (["low", "medium", "high"], "medium")
    if leaf.startswith(("gemini-2.5-pro", "gemini-2.5-flash", "gemini-3")):
        return (["low", "medium", "high"], "high")
    if leaf.startswith(("claude-opus-4", "claude-opus-5", "claude-sonnet-4", "claude-sonnet-5")):
        return (["low", "medium", "high"], "high")
    if leaf.startswith(("deepseek-r1", "deepseek-reasoner")):
        return (["low", "medium", "high"], "high")
    if leaf.startswith(("qwq", "qwen3")):
        return (["low", "medium", "high"], "high")
    if leaf.startswith(("grok-3-mini", "grok-4")):
        return (["low", "medium", "high"], "high")
    return ([], "")


def enrich_catalog_models(
    provider: str,
    models: list[dict[str, Any]],
    *,
    protocol: str = "",
) -> list[dict[str, Any]]:
    """Enrich catalog model entries with vendor metadata and accurate per-model effort capabilities."""
    prov = str(provider or "").strip()
    proto = str(protocol or "").strip().lower()
    if not proto:
        proto = {"gemini": "gemini", "gemini_api": "gemini", "openai_compat": "openai", "cli_codex": "cli_codex"}.get(prov, "")
    is_cli_codex = prov == "cli_codex"
    is_http_api = not prov.startswith("cli_")
    codex_meta = _codex_model_metadata_map() if (is_cli_codex or is_http_api) else {}

    # Pre-scan cli_agy suffix families so every variant knows its siblings.
    agy_family_maps: dict[str, dict[str, str]] = {}
    agy_family_labels: dict[str, str] = {}
    if prov == "cli_agy":
        for item in models:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            if not mid:
                continue
            label = str(item.get("label") or mid).strip() or mid
            match = _AGY_MODEL_EFFORT_SUFFIX_RE.fullmatch(mid)
            if not match:
                continue
            fam_id = match.group(1)
            eff = match.group(2).lower()
            agy_family_maps.setdefault(fam_id, {})[eff] = mid
            if fam_id not in agy_family_labels:
                clean = _AGY_FAMILY_LABEL_SUFFIX_RE.sub("", label).strip()
                agy_family_labels[fam_id] = clean or fam_id

    out: list[dict[str, Any]] = []
    for raw in models:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        mid = str(item.get("id") or "").strip()
        label = str(item.get("label") or mid).strip() or mid
        vendor, vendor_label = infer_model_vendor(mid, prov, proto)
        item["id"] = mid
        item["label"] = label
        item["vendor"] = vendor
        item["vendorLabel"] = vendor_label

        if prov in ("cli_claude", "cli_gemini"):
            # run_local_cli_turn explicitly rejects effort for these two CLIs.
            item["supportsEffort"] = False
            item["effortLevels"] = []
            item["defaultEffort"] = ""
            out.append(item)
            continue

        if prov == "cli_agy":
            match = _AGY_MODEL_EFFORT_SUFFIX_RE.fullmatch(mid)
            if match:
                fam_id = match.group(1)
                fixed_eff = match.group(2).lower()
                raw_map = agy_family_maps.get(fam_id, {fixed_eff: mid})
                ordered_effs = sorted(
                    (e for e in raw_map.keys() if e in _EFFORT_RANK),
                    key=lambda name: _EFFORT_RANK[name],
                )
                effort_model_map = {e: raw_map[e] for e in ordered_effs}
                levels = _build_effort_levels(ordered_effs)
                item["effortFamilyId"] = fam_id
                item["familyLabel"] = agy_family_labels.get(fam_id, fam_id)
                item["fixedEffort"] = fixed_eff
                item["effortModelMap"] = effort_model_map
                item["effortLevels"] = levels
                item["defaultEffort"] = _pick_default_effort(levels)
                item["supportsEffort"] = bool(levels)
            else:
                levels = _build_effort_levels(["low", "medium", "high"])
                item["effortLevels"] = levels
                item["defaultEffort"] = _pick_default_effort(levels, "high")
                item["supportsEffort"] = True
            out.append(item)
            continue

        # cli_codex or HTTP API providers (ccswitch:*, openai_compat, gemini_api, custom:*)
        meta_info = _lookup_codex_model_metadata(mid, codex_meta) if (is_cli_codex or vendor == "openai") else None
        if meta_info and isinstance(meta_info.get("supported_reasoning_levels"), list) and meta_info["supported_reasoning_levels"]:
            raw_levels = meta_info["supported_reasoning_levels"]
            eff_names = [row["effort"] for row in raw_levels if isinstance(row, dict) and row.get("effort")]
            eff_descs = {
                row["effort"]: str(row.get("description") or "")
                for row in raw_levels
                if isinstance(row, dict) and row.get("effort")
            }
            if is_http_api:
                eff_names = [e for e in eff_names if e not in _API_CLI_ONLY_EFFORTS]
            levels = _build_effort_levels(eff_names, eff_descs)
            default_eff = _pick_default_effort(levels, str(meta_info.get("default_reasoning_level") or ""))
            item["supportsEffort"] = bool(levels)
            item["effortLevels"] = levels
            item["defaultEffort"] = default_eff
        else:
            heur_effs, heur_default = _heuristic_effort_spec(mid)
            if is_http_api:
                heur_effs = [e for e in heur_effs if e not in _API_CLI_ONLY_EFFORTS]
            levels = _build_effort_levels(heur_effs)
            default_eff = _pick_default_effort(levels, heur_default)
            item["supportsEffort"] = bool(levels)
            item["effortLevels"] = levels
            item["defaultEffort"] = default_eff
        out.append(item)
    return out


_API_PROTOCOL_LEGAL_EFFORTS: dict[str, frozenset[str]] = {
    "gemini": frozenset(("low", "medium", "high")),
    "anthropic": frozenset(("low", "medium", "high", "max")),
    "openai_responses": frozenset(("none", "minimal", "low", "medium", "high", "xhigh", "max")),
    "openai": frozenset(("none", "minimal", "low", "medium", "high", "xhigh", "max")),
    "openai_compat": frozenset(("none", "minimal", "low", "medium", "high", "xhigh", "max")),
}


def resolve_api_effort(
    provider: str,
    model_id: str,
    requested_effort: str,
    *,
    protocol: str = "",
) -> str:
    """Resolve the effort string safe to send to an HTTP API adapter for (provider, model, protocol)."""
    req = str(requested_effort or "").strip().lower()
    if not req or req in _API_CLI_ONLY_EFFORTS or req not in _EFFORT_RANK:
        return ""
    enriched = enrich_catalog_models(provider, [{"id": model_id, "label": model_id}], protocol=protocol)
    if not enriched:
        return ""
    info = enriched[0]
    if not info.get("supportsEffort"):
        return ""
    allowed = {
        str(lv.get("value") or "").strip().lower()
        for lv in (info.get("effortLevels") or [])
        if isinstance(lv, dict)
    }
    if req in allowed:
        return req
    eff_proto = str(protocol or "").strip().lower()
    if not eff_proto:
        eff_proto = {"gemini": "gemini", "gemini_api": "gemini", "openai_compat": "openai"}.get(str(provider or "").strip(), "openai")
    legal = _API_PROTOCOL_LEGAL_EFFORTS.get(
        eff_proto,
        frozenset(("none", "minimal", "low", "medium", "high", "xhigh", "max")),
    )
    return req if req in legal else ""


def check_codex_login(exe: str) -> None:
    try:
        status = subprocess.run([exe, "login", "status"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=6, env=build_subprocess_env(),
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("检查 Codex 登录状态超时，请稍后重试。") from exc
    except OSError as exc:
        raise RuntimeError("无法启动 Codex CLI，请检查可执行文件路径。") from exc
    if status.returncode:
        if b"unexpected argument" in status.stderr or b"unrecognized subcommand" in status.stderr:
            raise RuntimeError("Codex CLI 不支持登录检查，请更新 CLI。")
        raise RuntimeError("本机 Codex 登录不可用，请运行 codex login 后重试。")


_CLI_EXPLICIT_AUTH_RE = re.compile(
    r"\b(?:401|403)\b|forbidden|permission[._\s-]?denied|unauthenticated|unauthorized"
    r"|invalid[._\s-]?grant|token[._\s-]?expired|refresh[._\s-]?token|invalid[._\s-]?api[._\s-]?key",
    re.I,
)
_CLI_TIMEOUT_RE = re.compile(
    r"i/o\s+timeout|timeout|timed[._\s-]?out|deadline[._\s-]?exceeded",
    re.I,
)
_CLI_TRANSPORT_EOF_RE = re.compile(
    r"\b(?:unexpected[\s_-]*)?eof\b|broken[\s_-]?pipe|tls|handshake|proxy"
    r"|connection[\s_-]?(?:refused|reset|closed|aborted)|stream[\s_-]?disconnected"
    r"|wsarecv|wsasend|connectex|forcibly\s+closed|dns|certificate|bad[\s_-]?gateway|service[\s_-]?unavailable",
    re.I,
)
_CLI_FALLBACK_AUTH_RE = re.compile(
    r"\b(?:auth(?:\b|enticat\w*|oriz\w*)|reauth\w*|not[\s_-]?logged[\s_-]?in|login|sign[._\s-]?in|credential\w*)\b",
    re.I,
)
_CLI_TRANSIENT_NETWORK_RETRY_DELAY_SEC = 0.8


def _is_transient_cli_network_error(attempt: dict[str, Any]) -> bool:
    if attempt.get("ok") or attempt.get("timed_out"):
        return False
    if attempt.get("planner_tool_attempted") or attempt.get("planner_protocol_rejected"):
        return False
    if attempt.get("tool_events") or attempt.get("ttft_sec") is not None or attempt.get("usage"):
        return False
    err = str(attempt.get("error") or attempt.get("text") or "")
    return "网络连接中断（EOF/代理断开）" in err or "网络连接失败（Network Error）" in err


def _codex_failure(detail: str) -> str:
    for pattern, tip in (
        (r"quota|usage.limit|out of credits|insufficient.credits|credit balance|billing.required", "额度不足，请检查当前账号或工作区的可用额度。"),
        (r"\b429\b|rate.limit|too many requests", "请求过于频繁，请稍后重试。"),
        (r"credits|resource_exhausted", "额度用尽或请求受限，请检查用量后重试。"),
        (r"model.*(?:not found|not supported|does not exist|unavailable|unsupported|not available)|invalid.model|model_not_found", "当前账号无法使用所选模型，请检查模型名称和权限。"),
        (r"unexpected argument|unrecognized subcommand|unknown option|invalid value", "CLI 参数不兼容，请检查 Codex 版本和推理强度。"),
        (_CLI_EXPLICIT_AUTH_RE, "登录失效或无权限，请运行 codex login 并检查账号。"),
        (_CLI_TIMEOUT_RE, "网络连接超时（Timeout），请检查网络和代理。"),
        (_CLI_TRANSPORT_EOF_RE, "网络连接中断（EOF/代理断开），请检查网络和代理。"),
        (_CLI_FALLBACK_AUTH_RE, "登录失效或无权限，请运行 codex login 并检查账号。"),
        (r"connect|network", "网络连接失败（Network Error），请检查网络和代理。"),
    ):
        if re.search(pattern, detail, re.I) if isinstance(pattern, str) else pattern.search(detail):
            return "Codex " + tip
    return "Codex CLI 未成功返回，请检查本机 Codex 配置和服务状态。"


def _cli_failure(provider: str, detail: str) -> str:
    if provider == "cli_codex":
        return _codex_failure(detail)
    name = {"cli_agy": "Antigravity (agy)", "cli_claude": "Claude", "cli_gemini": "Gemini"}.get(provider, "CLI")
    for pattern, message in (
        (r"quota|429|rate.limit|usage.limit|credits|resource.exhausted", "额度用尽或请求受限，请检查用量。"),
        (r"(?:invalid value|invalid argument).*?--?model\b|(?:invalid|unknown)[ _-]model\b",
         "所选模型不可用，请刷新模型列表并重新选择。未自动切换模型。"),
        (r"effort|conflicts with|unknown flag|unknown option", "不支持指定参数，请核对推理强度和 CLI 版本。"),
        (r"invalid.model|unknown.model|model.*(?:not.found|unsupported|unavailable|not.available|not.supported|does.not.exist)", "所选模型不可用，请核对模型名称和权限。"),
        (r"invalid value", "请求参数无效，请刷新模型列表并核对所选模型和强度。"),
        (_CLI_EXPLICIT_AUTH_RE, "登录失效或无权限，请检查账号。"),
        (_CLI_TIMEOUT_RE, "网络连接超时（Timeout），请检查网络或代理节点后重试。"),
        (_CLI_TRANSPORT_EOF_RE, "网络连接中断（EOF/代理断开），请检查网络或代理节点后重试。"),
        (_CLI_FALLBACK_AUTH_RE, "登录失效或无权限，请检查账号。"),
        (r"connect|network", "网络连接失败（Network Error），请检查网络或代理节点后重试。"),
        (r"cancel", "请求已取消。"),
    ):
        if re.search(pattern, detail, re.I) if isinstance(pattern, str) else pattern.search(detail):
            return f"{name} {message}"
    return f"{name} 未成功返回，请检查 CLI 配置和服务状态。"


_CODEX_FLAGS_CACHE: dict[tuple[str, int], frozenset[str]] = {}
_CODEX_FEATURES_CACHE: dict[tuple[str, int], frozenset[str]] = {}
_CODEX_PLANNER_DISABLED_FEATURES = (
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "browser_use",
    "computer_use",
    "image_generation",
    "in_app_browser",
    "sleep_tool",
)
_PLANNER_RETRY_NOTICE = (
    "\n\n[宿主安全提醒 / 严格约束]\n"
    "上一次输出尝试调用了 CLI 内置/本地工具，已被宿主立即停止并丢弃。\n"
    "当前处于严格只读 JSON 规划模式：禁止使用任何内置/本地工具、shell、文件读写、搜索、MCP、网页或子代理；"
    "只能基于本提示已提供的上下文与工具 schema，直接输出单个合法 JSON 决策对象，不要调用任何工具。"
)


def _probe_codex_enabled_features(exe: str) -> frozenset[str]:
    """Probe and cache currently enabled feature flags from `codex features list`."""
    try:
        resolved = str(Path(exe).resolve())
        mtime_ns = Path(resolved).stat().st_mtime_ns
    except OSError:
        return frozenset()
    cache_key = (resolved, mtime_ns)
    cached = _CODEX_FEATURES_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [exe, "features", "list"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=6,
            env=build_subprocess_env(),
            **kwargs,
        )
        if proc.returncode != 0:
            return frozenset()
        out = (proc.stdout or b"").decode("utf-8", errors="replace")
        enabled: set[str] = set()
        for raw_line in out.splitlines():
            parts = raw_line.strip().split()
            if len(parts) >= 2 and parts[-1].lower() == "true":
                enabled.add(parts[0])
        result = frozenset(enabled)
        _CODEX_FEATURES_CACHE[cache_key] = result
        return result
    except (OSError, subprocess.SubprocessError):
        return frozenset()


def _probe_codex_exec_flags(exe: str) -> frozenset[str]:
    """Probe and cache supported flags for `codex exec` from `--help`."""
    try:
        resolved = str(Path(exe).resolve())
        mtime_ns = Path(resolved).stat().st_mtime_ns
    except OSError:
        return frozenset()
    cache_key = (resolved, mtime_ns)
    cached = _CODEX_FLAGS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [exe, "exec", "--help"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=6,
            env=build_subprocess_env(),
            **kwargs,
        )
        out = (proc.stdout or b"").decode("utf-8", errors="replace") + "\n" + (proc.stderr or b"").decode("utf-8", errors="replace")
        flags = frozenset(re.findall(r"--[a-z0-9][a-z0-9-]*", out))
        if flags:
            _CODEX_FLAGS_CACHE[cache_key] = flags
        return flags
    except (OSError, subprocess.SubprocessError):
        return frozenset()


def codex_exec_args(exe: str, model: str, effort: str, mode: str, resume: str = "",
                    editor_only: bool = False, images: list[Path] | None = None,
                    *, supported_flags: frozenset[str] | set[str] | None = None,
                    disabled_features: frozenset[str] | set[str] | None = None) -> list[str]:
    sandbox = "read-only" if editor_only or mode in ("plan", "ask") else "workspace-write"
    args = [exe, "exec", "--sandbox", sandbox]
    if resume:
        args.append("resume")
    args.extend(["--json", "--skip-git-repo-check"])
    if editor_only:
        if resume:
            raise ValueError("只读规划不能续接会话。")
        if images and (len(images) > 4 or not all(img.is_file() for img in images)):
            raise ValueError("Codex 规划最多支持四张有效图片。")
        flags = frozenset(supported_flags) if supported_flags is not None else _probe_codex_exec_flags(exe)
        if flags and "--ephemeral" not in flags:
            raise ValueError("当前 Codex CLI 不支持只读临时隔离（缺少 --ephemeral），已拒绝启动。")
        args.append("--ephemeral")
        if not flags or "--ignore-user-config" in flags:
            args.append("--ignore-user-config")
        if not flags or "--ignore-rules" in flags:
            args.append("--ignore-rules")
        if flags and "--no-subagents" in flags:
            args.append("--no-subagents")
        if flags and "--no-read-memories" in flags:
            args.append("--no-read-memories")
        if flags and "--web-search" in flags:
            args.extend(["--web-search", "disabled"])
        elif "--config" in flags:
            # Versions without a dedicated exec flag accept a config override.
            args.extend(["-c", 'web_search="disabled"'])
        if flags and "--disable" in flags:
            if disabled_features is not None:
                feats_to_disable = sorted(f for f in disabled_features if f)
            elif supported_flags is None:
                enabled_feats = _probe_codex_enabled_features(exe)
                feats_to_disable = [f for f in _CODEX_PLANNER_DISABLED_FEATURES if f in enabled_feats]
            else:
                feats_to_disable = []
            for feat in feats_to_disable:
                args.extend(["--disable", feat])
    if model:
        if model.startswith("-") or re.search(r"\s", model):
            raise ValueError("Codex 模型名称无效，请重新选择。")
        args.extend(["-m", model])
    if effort:
        if effort not in _CODEX_CLI_EFFORTS:
            raise ValueError("Codex 推理强度无效。")
        args.extend(["-c", f'model_reasoning_effort="{effort}"'])
    for img in (images or [])[:4]:
        if img.is_file():
            args.extend(["-i", str(img)])
    if resume:
        args.append(resume)
    args.append("-")
    return args


async def probe_remote_provider(
    *,
    protocol: str,
    base_url: str,
    api_key: str,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """Test connectivity and fetch available models from OpenAI-compat / Anthropic / Gemini endpoints."""
    proto = (protocol or "openai").lower()
    url_base = (base_url or "").rstrip("/")
    key = (api_key or "").strip()
    t0 = time.perf_counter()

    try:
        async with create_async_http_client(timeout=timeout, target_url=url_base) as client:
            if proto == "gemini":
                url_base = url_base or "https://generativelanguage.googleapis.com"
                ep = f"{url_base}/models" if re.search(r"/v\d+[a-z0-9_-]*$", url_base, flags=re.I) else f"{url_base}/v1beta/models"
                resp = await client.get(ep, params={"key": key} if key else {})
                ms = int((time.perf_counter() - t0) * 1000)
                if resp.status_code != 200:
                    return {"ok": False, "latencyMs": ms, "error": f"HTTP {resp.status_code}: {resp.text[:220]}", "models": []}
                raw = resp.json().get("models") or []
                models = []
                for m in raw:
                    name = str(m.get("name") or "").replace("models/", "")
                    if "generateContent" in (m.get("supportedGenerationMethods") or []):
                        models.append({"id": name, "label": str(m.get("displayName") or name)})
                return {"ok": True, "latencyMs": ms, "models": models[:60]}

            if proto == "anthropic":
                url_base = url_base or "https://api.anthropic.com"
                headers = {"anthropic-version": "2023-06-01"}
                if key:
                    headers["x-api-key"] = key
                    headers["Authorization"] = f"Bearer {key}"
                ep = f"{url_base}/v1/models" if not url_base.endswith("/v1") else f"{url_base}/models"
                resp = await client.get(ep, headers=headers)
                ms = int((time.perf_counter() - t0) * 1000)
                if resp.status_code != 200:
                    return {"ok": False, "latencyMs": ms, "error": f"HTTP {resp.status_code}: {resp.text[:220]}", "models": []}
                data = resp.json().get("data") or []
                models = [{"id": str(m.get("id")), "label": str(m.get("display_name") or m.get("id"))} for m in data if m.get("id")]
                return {"ok": True, "latencyMs": ms, "models": models[:60]}

            # Default OpenAI-compatible & OpenAI Responses (/models)
            url_base = url_base or "https://api.openai.com/v1"
            if not re.search(r"/v\d+[a-z0-9_-]*$", url_base, flags=re.I):
                url_base = f"{url_base}/v1"
            headers = {"Authorization": f"Bearer {key or 'local'}"}
            resp = await client.get(f"{url_base}/models", headers=headers)
            ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code != 200:
                return {"ok": False, "latencyMs": ms, "error": f"HTTP {resp.status_code}: {resp.text[:220]}", "models": []}
            body = resp.json()
            raw_list = body.get("data") or body.get("models") or []
            models = []
            for m in raw_list:
                if isinstance(m, str):
                    models.append({"id": m, "label": m})
                elif isinstance(m, dict):
                    mid = str(m.get("id") or m.get("slug") or m.get("name") or "").strip()
                    lbl = str(m.get("display_name") or m.get("name") or mid).strip()
                    if mid:
                        models.append({"id": mid, "label": lbl})
            return {"ok": True, "latencyMs": ms, "models": models[:80]}
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "latencyMs": ms, "error": format_network_error(exc, url_base), "models": []}


# ---------------------------------------------------------------------------
# Gemini Native REST Adapter (Multimodal + Function Calling + Key Failover)
# ---------------------------------------------------------------------------

def _sanitize_gemini_schema(schema: Any) -> Any:
    """Sanitize JSON Schema for Gemini v1beta functionDeclarations (rejects empty OBJECT properties)."""
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in ("additionalProperties", "default", "$schema"):
            continue
        if k == "properties" and isinstance(v, dict):
            cleaned_props = {pk: _sanitize_gemini_schema(pv) for pk, pv in v.items()}
            if cleaned_props:
                out["properties"] = cleaned_props
        elif k == "items":
            out["items"] = _sanitize_gemini_schema(v)
        else:
            out[k] = v
    if out.get("type") == "object" and not out.get("properties"):
        # Gemini v1beta rejects OBJECT schema with empty/missing properties; pass stringified JSON fallback or omit
        out["properties"] = {"_note": {"type": "string", "description": "Optional JSON key-value properties"}}
    return out


def _sanitize_gemini_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    decls: list[dict[str, Any]] = []
    for t in tools:
        decl: dict[str, Any] = {
            "name": t["name"],
            "description": t.get("description", ""),
        }
        params = t.get("parameters")
        if isinstance(params, dict) and isinstance(params.get("properties"), dict) and len(params["properties"]) > 0:
            decl["parameters"] = _sanitize_gemini_schema(params)
        decls.append(decl)
    return decls


def _explicit_model(model: str) -> str:
    if not model or not model.strip():
        raise ValueError("请明确选择模型。")
    return model.strip()


def _checked_response(data: Any) -> dict[str, Any]:
    """HTTP 200 may still carry a provider error, blocked output or a partial answer."""
    if not isinstance(data, dict) or not data:
        raise RuntimeError("模型服务未返回有效对象。")
    if (data.get("error") or data.get("type") == "error"
            or data.get("status") in ("error", "failed", "incomplete", "cancelled", "canceled", "in_progress")
            or data.get("stop_reason") in ("max_tokens", "refusal", "model_context_window_exceeded")
            or (data.get("promptFeedback") or {}).get("blockReason")):
        raise RuntimeError(_provider_error(data))
    for choice in data.get("choices") or data.get("candidates") or []:
        if choice.get("error") or choice.get("finish_reason") in ("error", "length", "content_filter") or (
            choice.get("finishReason") and choice["finishReason"] != "STOP"
        ):
            raise RuntimeError(_provider_error(choice))
    return data


def _provider_error(detail: Any) -> str:
    # Avoid propagating response bodies, prompts or API keys into reports.
    for pattern, reason in (
        (r"quota|rate.limit|429|resource.exhausted", "额度不足或请求受限"),
        (r"401|403|api.key|unauthorized|forbidden|permission", "认证失败或权限不足"),
        (r"model.not.found|unknown.model|invalid.model|model.*not.available", "所选模型不可用"),
        (r"effort|thinkinglevel|unsupported.parameter", "所选参数不受支持"),
        (r"max.tokens|length|incomplete", "返回内容不完整"),
        (r"safety|blocked|refusal|content.filter", "请求被拒绝"),
    ):
        if re.search(pattern, str(detail), re.I):
            return "模型服务错误，" + reason + "。"
    return "模型服务报告错误或未完成响应。"


def _record_http_body(adapter, response):
    # Use exactly the body encoded by httpx. Never capture headers, query
    # strings, or the URL (some channels put credentials there).
    transport = getattr(adapter, "_wire_transport", None)
    if transport and isinstance(response, httpx.Response):
        try:
            transport.record_outbound(response.request.content)
        except (RuntimeError, httpx.RequestNotRead):
            pass  # Test doubles may return a response without a bound request.


@asynccontextmanager
async def _model_http(adapter, timeout):
    scope = getattr(adapter, "_turn_scope", None)
    if not scope:
        async with create_async_http_client(timeout=timeout, target_url=adapter.base_url) as client:
            yield client
        return

    from .runtime.adapters.http_pool import get_http_pool
    from ..engines.proxy import _load_saved_network_cfg, resolve_proxy_settings
    cfg = await asyncio.to_thread(_load_saved_network_cfg)
    network = await asyncio.to_thread(resolve_proxy_settings, cfg)
    keys = adapter._ordered_keys() if isinstance(adapter, GeminiAPIAdapter) else adapter.api_keys
    identity = (scope, type(adapter).__name__, keys, adapter.base_url, network, timeout.as_dict())

    def factory():
        return create_async_http_client(
            timeout=timeout, target_url=adapter.base_url, network_cfg=cfg,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=2, keepalive_expiry=120),
        )

    async with get_http_pool().borrow_compat(identity, factory) as (client, reused):
        adapter.http_client_reused = reused
        yield client


class GeminiAPIAdapter:
    """Direct Google Gemini API adapter with multi-key quota rotation."""

    def __init__(self, api_keys: list[str], model: str = "gemini-2.5-pro", base_url: str = "https://generativelanguage.googleapis.com"):
        self.api_keys = [k.strip() for k in api_keys if k and k.strip()]
        self.model = _explicit_model(model)
        self.base_url = (base_url or "https://generativelanguage.googleapis.com").rstrip("/")
        self._key_idx = 0

    def _ordered_keys(self) -> list[str]:
        if not self.api_keys:
            env_k = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
            if env_k.strip():
                return [env_k.strip()]
            raise ValueError("未配置 Gemini API Key，请在「设置」添加 API Key 或切换 Antigravity / Codex 等其他模型。")
        n = len(self.api_keys)
        return [self.api_keys[(self._key_idx + i) % n] for i in range(n)]

    async def generate(
        self,
        *,
        system_prompt: str,
        contents: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        timeout: float = 240.0,
        max_429_retries: int = 0,
        effort: str = "",
    ) -> dict[str, Any]:
        keys = self._ordered_keys()
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {"temperature": 0.35},
        }
        if effort:
            payload["generationConfig"]["thinkingConfig"] = {"thinkingLevel": effort.upper()}
        if tools:
            payload["tools"] = [{"functionDeclarations": _sanitize_gemini_tools(tools)}]

        base_prefix = self.base_url if re.search(r"/v\d+[a-z0-9_-]*$", self.base_url, flags=re.I) else f"{self.base_url}/v1beta"
        last_err: str = ""
        try:
            bucket = f"gemini:{self.base_url}:{self.model}"
            max_attempts = max(0, int(max_429_retries)) + 1
            max_503_retries = 2
            transient_503_used = 0
            async with _model_http(self, httpx.Timeout(timeout, connect=20.0)) as client:
                attempt = 0
                while attempt < max_attempts:
                    avail = _select_ordered_keys(bucket, keys, exclude_cooled=True)
                    if not avail:
                        wait_s = _shortest_cooldown_sec(bucket, keys)
                        if attempt > 0 or wait_s > 5.0 or max_attempts <= 1:
                            last_err = last_err or f"All keys in cooldown ({wait_s:.1f}s remaining)"
                            break
                        avail = await _await_cooldown_keys(bucket, keys, wait_s)
                        if not avail:
                            last_err = last_err or f"All keys in cooldown ({_shortest_cooldown_sec(bucket, keys):.1f}s remaining)"
                            break
                    elif attempt > 0:
                        await asyncio.sleep(min(4.0, 0.8 * attempt))
                    saw_transient_503 = False
                    for offset, key in enumerate(avail):
                        url = f"{base_prefix}/models/{self.model}:generateContent"
                        resp = await client.post(url, params={"key": key}, json=payload)
                        _record_http_body(self, resp)
                        if resp.status_code == 200:
                            self._key_idx = (self._key_idx + offset) % max(1, len(keys))
                            _mark_key_success(bucket, keys, key)
                            return _checked_response(resp.json())
                        last_err = f"HTTP {resp.status_code}: {_provider_error(resp.text)}"
                        if resp.status_code in (503, 529):
                            saw_transient_503 = True
                            continue
                        if resp.status_code == 429 or "RESOURCE_EXHAUSTED" in resp.text:
                            _mark_key_cooldown(bucket, key, resp.status_code, resp.headers.get("retry-after"))
                            continue
                        raise RuntimeError(f"Gemini API error ({last_err})")
                    if saw_transient_503 and transient_503_used < max_503_retries:
                        transient_503_used += 1
                        await asyncio.sleep(min(3.0, 0.8 * (2 ** (transient_503_used - 1))))
                        # Transient 503 gets bounded extra retry without cooling out a healthy single key
                        continue
                    if saw_transient_503:
                        for key in avail:
                            _mark_key_cooldown(bucket, key, 503, None)
                    attempt += 1
        except httpx.HTTPError as exc:
            raise RuntimeError(format_network_error(exc, self.base_url)) from exc
        raise RuntimeError(f"All Gemini API keys exhausted or unavailable: {last_err}")


def build_gemini_user_parts(text: str, image_paths: list[Path] | None = None) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for p in image_paths or []:
        if p.is_file():
            mime, b64 = _encode_image_b64(p)
            parts.append({"inlineData": {"mimeType": mime, "data": b64}})
    parts.append({"text": text})
    return parts


TOOL_ARG_PARSE_ERROR_KEY = "_arg_parse_error"


def parse_tool_arguments_json(raw: Any) -> dict[str, Any]:
    """Safely parse tool argument JSON into a dict, attaching a structured error marker on failure.

    Never silently coerces malformed, truncated, or non-object JSON into ``{}``.
    """
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {
            TOOL_ARG_PARSE_ERROR_KEY: f"Expected JSON object string or dict, got {type(raw).__name__}",
        }
    text = raw.strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        return {
            TOOL_ARG_PARSE_ERROR_KEY: f"JSON parse error: {exc}",
            "_raw_arguments_preview": text[:240],
        }
    if not isinstance(parsed, dict):
        return {
            TOOL_ARG_PARSE_ERROR_KEY: f"Expected JSON object (dict), got {type(parsed).__name__}",
            "_raw_arguments_preview": text[:240],
        }
    return parsed


def parse_gemini_response(data: dict[str, Any]) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Extract (text, function_calls, raw_model_content) from Gemini generateContent JSON."""
    if not isinstance(data, dict):
        return "", [], {"role": "model", "parts": []}
    cands = data.get("candidates") or []
    if not isinstance(cands, list) or not cands:
        return "", [], {"role": "model", "parts": []}
    first_cand = cands[0] if isinstance(cands[0], dict) else {}
    raw_content = first_cand.get("content")
    content = raw_content if isinstance(raw_content, dict) else {"role": "model", "parts": []}
    raw_parts = content.get("parts") or []
    if not isinstance(raw_parts, list):
        raw_parts = []
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    for part in raw_parts:
        if not isinstance(part, dict):
            continue
        if isinstance(part.get("text"), str) and not part.get("thought"):
            texts.append(part["text"])
        elif isinstance(part.get("functionCall"), dict):
            fc = part["functionCall"]
            fc_name = fc.get("name")
            if not isinstance(fc_name, str) or not fc_name.strip():
                continue
            raw_args = fc.get("args")
            if raw_args is None:
                fc_args: dict[str, Any] = {}
            elif isinstance(raw_args, dict):
                fc_args = raw_args
            else:
                fc_args = {
                    TOOL_ARG_PARSE_ERROR_KEY: f"Expected functionCall.args object (dict), got {type(raw_args).__name__}",
                    "_raw_arguments_preview": str(raw_args)[:240],
                }
            fc_item: dict[str, Any] = {"name": fc_name.strip(), "args": fc_args}
            if fc.get("id"):
                fc_item["id"] = str(fc["id"])
            calls.append(fc_item)
    return "\n".join(texts).strip(), calls, content


# ---------------------------------------------------------------------------
# OpenAI-Compatible Adapter (DeepSeek / OpenRouter / Qwen / Ollama / Bridge)
# ---------------------------------------------------------------------------

_NO_TEMP_MODEL_RE = re.compile(r"(?:^|/)(?:o[134](?:-|$)|gpt-5|gpt-6|deepseek-r1|deepseek-reasoner)", re.IGNORECASE)


class OpenAICompatAdapter:
    """OpenAI-compatible /chat/completions adapter with vision, tools, and multi-key rotation."""

    def __init__(self, api_key: str, base_url: str, model: str):
        self.api_keys = [k.strip() for k in re.split(r"[\r\n,]+", api_key or "") if k.strip()]
        base = (base_url or "https://api.openai.com/v1").rstrip("/")
        if not re.search(r"/v\d+[a-z0-9_-]*$", base, flags=re.I):
            base = f"{base}/v1"
        self.base_url = base
        self.model = _explicit_model(model)

    async def chat(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        timeout: float = 240.0,
        max_429_retries: int = 0,
        effort: str = "",
    ) -> dict[str, Any]:
        is_local = any(h in self.base_url for h in ("127.0.0.1", "localhost", "::1"))
        keys = self.api_keys or (["local"] if is_local else [])
        if not keys:
            raise ValueError("未配置该模型的 API Key，请在「设置」中填入或切换其他模型通道。")

        payload: dict[str, Any] = {"model": self.model, "messages": messages}
        if effort:
            payload["reasoning_effort"] = effort
        if not _NO_TEMP_MODEL_RE.search(self.model):
            payload["temperature"] = 0.35
        if tools:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]

        last_err = ""
        try:
            bucket = f"openai_chat:{self.base_url}:{self.model}"
            max_attempts = max(0, int(max_429_retries)) + 1
            async with _model_http(self, httpx.Timeout(timeout, connect=20.0)) as client:
                for attempt in range(max_attempts):
                    avail = _select_ordered_keys(bucket, keys, exclude_cooled=True)
                    if not avail:
                        wait_s = _shortest_cooldown_sec(bucket, keys)
                        if attempt > 0 or wait_s > 5.0 or max_attempts <= 1:
                            last_err = last_err or f"All keys in cooldown ({wait_s:.1f}s remaining)"
                            break
                        avail = await _await_cooldown_keys(bucket, keys, wait_s)
                        if not avail:
                            last_err = last_err or f"All keys in cooldown ({_shortest_cooldown_sec(bucket, keys):.1f}s remaining)"
                            break
                    elif attempt > 0:
                        await asyncio.sleep(min(4.0, 0.8 * attempt))
                    for key in avail:
                        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                        resp = await client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
                        _record_http_body(self, resp)
                        if resp.status_code == 200:
                            _mark_key_success(bucket, keys, key)
                            return _checked_response(resp.json())
                        last_err = f"HTTP {resp.status_code}: {_provider_error(resp.text)}"
                        if resp.status_code in (429, 503, 529):
                            _mark_key_cooldown(bucket, key, resp.status_code, resp.headers.get("retry-after"))
                            continue
                        raise RuntimeError(f"OpenAI-compatible API error ({last_err})")
        except httpx.HTTPError as exc:
            raise RuntimeError(format_network_error(exc, self.base_url)) from exc
        raise RuntimeError(f"All API keys exhausted or unavailable: {last_err}")


def build_openai_user_content(text: str, image_paths: list[Path] | None = None) -> Any:
    imgs = [p for p in (image_paths or []) if p.is_file()]
    if not imgs:
        return text
    blocks: list[dict[str, Any]] = []
    for p in imgs:
        mime, b64 = _encode_image_b64(p)
        blocks.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    blocks.append({"type": "text", "text": text})
    return blocks


# ---------------------------------------------------------------------------
# OpenAI Responses API Adapter (/v1/responses — Codex & CC Switch Relays)
# ---------------------------------------------------------------------------

class OpenAIResponsesAdapter:
    """OpenAI Responses API (/v1/responses) adapter supporting JSON + SSE, vision, and tool calls."""

    def __init__(self, api_key: str, base_url: str, model: str):
        self.api_keys = [k.strip() for k in re.split(r"[\r\n,]+", api_key or "") if k.strip()]
        raw_base = (base_url or "https://api.openai.com/v1").rstrip("/")
        if not re.search(r"/v\d+[a-z0-9_-]*$", raw_base, flags=re.I):
            raw_base = f"{raw_base}/v1"
        self.base_url = raw_base
        self.model = _explicit_model(model)

    async def respond(
        self,
        *,
        instructions: str,
        input_items: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        timeout: float = 240.0,
        stream: bool = True,
        prompt_cache_key: str = "",
        on_text_delta: Callable[[str], Awaitable[None]] | None = None,
        on_thinking_delta: Callable[[str], Awaitable[None]] | None = None,
        max_429_retries: int = 0,
        effort: str = "",
    ) -> dict[str, Any]:
        is_local = any(h in self.base_url for h in ("127.0.0.1", "localhost", "::1"))
        keys = self.api_keys or (["local"] if is_local else [])
        if not keys:
            raise ValueError("未配置该通道的 API Key，请检查 CC Switch 或「设置」配置。")

        payload: dict[str, Any] = {
            "model": self.model,
            "instructions": instructions,
            "input": input_items,
            "store": False,
        }
        if effort:
            payload["reasoning"] = {"effort": effort}
        if prompt_cache_key:
            payload["prompt_cache_key"] = prompt_cache_key[:64]
        if stream:
            payload["stream"] = True
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("parameters", {"type": "object", "properties": {}}),
                }
                for t in tools
            ]

        last_err = ""
        try:
            async with _model_http(self, httpx.Timeout(timeout, connect=20.0)) as client:
                _rb = f"openai_resp:{self.base_url}:{self.model}"
                max_attempts = max(0, int(max_429_retries)) + 1
                for attempt in range(max_attempts):
                    _avail_r = _select_ordered_keys(_rb, keys, exclude_cooled=True)
                    if not _avail_r:
                        wait_s = _shortest_cooldown_sec(_rb, keys)
                        if attempt > 0 or wait_s > 5.0 or max_attempts <= 1:
                            last_err = last_err or f"All keys in cooldown ({wait_s:.1f}s remaining)"
                            break
                        _avail_r = await _await_cooldown_keys(_rb, keys, wait_s)
                        if not _avail_r:
                            last_err = last_err or f"All keys in cooldown ({_shortest_cooldown_sec(_rb, keys):.1f}s remaining)"
                            break
                    elif attempt > 0:
                        await asyncio.sleep(min(4.0, 0.8 * attempt))
                    for key in _avail_r if max_attempts > 1 else _avail_r[:1]:
                        headers = {
                            "Authorization": f"Bearer {key}",
                            "Content-Type": "application/json",
                            "Accept": "text/event-stream, application/json",
                        }
                        if not stream:
                            resp = await client.post(f"{self.base_url}/responses", headers=headers, json=payload)
                            _record_http_body(self, resp)
                            if resp.status_code == 200:
                                return parse_openai_responses_body(resp)
                            last_err = f"HTTP {resp.status_code}: {_provider_error(resp.text)}"
                            if resp.status_code in (429, 503, 529):
                                _mark_key_cooldown(_rb, key, resp.status_code, resp.headers.get("retry-after"))
                                continue
                            raise RuntimeError(f"OpenAI Responses API error ({last_err})")

                        async with client.stream("POST", f"{self.base_url}/responses", headers=headers, json=payload) as resp:
                            if resp.status_code != 200:
                                last_err = f"HTTP {resp.status_code}: {_provider_error(await resp.aread())}"
                                if resp.status_code in (429, 503, 529):
                                    _mark_key_cooldown(_rb, key, resp.status_code, resp.headers.get("retry-after"))
                                    continue
                                raise RuntimeError(f"OpenAI Responses API error ({last_err})")

                            ctype = (resp.headers.get("content-type") or "").lower()
                            if "application/json" in ctype and "text/event-stream" not in ctype:
                                return _checked_response(json.loads(await resp.aread()))
                            async for raw_line in resp.aiter_lines():
                                if not raw_line.startswith("data:"):
                                    continue
                                body = raw_line[5:].strip()
                                if not body or body == "[DONE]":
                                    continue
                                event = _response_event(body)
                                if event.get("type") == "response.completed":
                                    return _checked_response(event.get("response"))
                                if event.get("type") == "response.output_text.delta" and on_text_delta:
                                    await on_text_delta(event["delta"])
                            raise RuntimeError("Responses 数据流缺少完成事件。")
        except httpx.HTTPError as exc:
            raise RuntimeError(format_network_error(exc, self.base_url)) from exc
        raise RuntimeError(f"All API keys exhausted or unavailable: {last_err}")


def build_responses_user_content(text: str, image_paths: list[Path] | None = None) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for p in image_paths or []:
        if p.is_file():
            mime, b64 = _encode_image_b64(p)
            parts.append({"type": "input_image", "image_url": f"data:{mime};base64,{b64}"})
    parts.append({"type": "input_text", "text": text})
    return parts


def _response_event(body: str) -> dict[str, Any]:
    event = _checked_response(json.loads(body))
    if event.get("type") in ("response.failed", "response.incomplete", "response.cancelled"):
        raise RuntimeError(_provider_error(event))
    return event


def parse_openai_responses_body(resp: httpx.Response) -> dict[str, Any]:
    """Only terminal responses can authorize host decisions."""
    ctype = (resp.headers.get("content-type") or "").lower()
    if "text/event-stream" in ctype or resp.text.lstrip().startswith(("event:", "data:")):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                body = line[5:].strip()
                if body and body != "[DONE]":
                    event = _response_event(body)
                    if event.get("type") == "response.completed":
                        return _checked_response(event.get("response"))
        raise RuntimeError("Responses 数据流缺少完成事件。")
    return _checked_response(resp.json())


def extract_responses_output(data: dict[str, Any]) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract (text, function_calls, output_items) from an OpenAI Responses API payload."""
    out_items = data.get("output") if isinstance(data.get("output"), list) else []
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    for item in out_items:
        if not isinstance(item, dict):
            continue
        itype = item.get("type")
        if itype == "message":
            for blk in item.get("content") or []:
                if isinstance(blk, dict) and blk.get("type") in ("output_text", "text") and isinstance(blk.get("text"), str):
                    texts.append(blk["text"])
        elif itype == "function_call":
            calls.append(
                {
                    "call_id": str(item.get("call_id") or item.get("id") or ""),
                    "name": str(item.get("name") or ""),
                    "arguments": str(item.get("arguments") or "{}"),
                }
            )
    if not texts and isinstance(data.get("output_text"), str):
        texts.append(data["output_text"])
    return "\n".join(texts).strip(), calls, out_items


# ---------------------------------------------------------------------------
# Anthropic Native Messages API Adapter (Claude Vision + Tools)
# ---------------------------------------------------------------------------

class AnthropicAPIAdapter:
    """Native Anthropic /v1/messages adapter supporting Claude vision, tool calling, multi-key failover & SSE streaming."""

    def __init__(self, api_key: str, base_url: str = "https://api.anthropic.com", model: str = "claude-sonnet-4-5"):
        self.api_keys = [k.strip() for k in re.split(r"[\r\n,]+", api_key or "") if k.strip()]
        self.api_key = self.api_keys[0] if self.api_keys else ""
        self.base_url = (base_url or "https://api.anthropic.com").rstrip("/")
        self.model = _explicit_model(model)

    async def messages(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 8192,
        timeout: float = 240.0,
        stream: bool = True,
        enable_prompt_cache: bool = True,
        on_text_delta: Callable[[str], Awaitable[None]] | None = None,
        on_thinking_delta: Callable[[str], Awaitable[None]] | None = None,
        max_429_retries: int = 0,
        effort: str = "",
    ) -> dict[str, Any]:
        if not self.api_keys:
            raise ValueError("未配置 Anthropic API Key，请在「设置」中填入或切换 Antigravity CLI 内的 Claude 模型。")
        ep = f"{self.base_url}/messages" if re.search(r"/v\d+[a-z0-9_-]*$", self.base_url, flags=re.I) else f"{self.base_url}/v1/messages"

        def _build_ant_payload(use_cache: bool) -> dict[str, Any]:
            sys_val: Any = (
                [{"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}]
                if (use_cache and system_prompt)
                else system_prompt
            )
            msg_out: list[dict[str, Any]] = [dict(m) for m in messages]
            if use_cache and msg_out:
                # Place up to 2 user-turn cache breakpoints (current turn + last historical user turn)
                # so multi-turn Anthropic history hits 75-90% KV cache instead of 0%!
                def _mark_user_bp(m_idx: int) -> None:
                    cval = msg_out[m_idx].get("content")
                    if isinstance(cval, str) and cval.strip():
                        msg_out[m_idx]["content"] = [
                            {"type": "text", "text": cval, "cache_control": {"type": "ephemeral"}}
                        ]
                    elif isinstance(cval, list) and cval:
                        copied = [dict(b) if isinstance(b, dict) else b for b in cval]
                        for bi in range(len(copied) - 1, -1, -1):
                            if isinstance(copied[bi], dict) and copied[bi].get("type") in ("text", "tool_result"):
                                copied[bi]["cache_control"] = {"type": "ephemeral"}
                                break
                        msg_out[m_idx]["content"] = copied

                user_indices = [i for i, m in enumerate(msg_out) if m.get("role") == "user"]
                if user_indices:
                    _mark_user_bp(user_indices[-1])
                    if len(user_indices) >= 2:
                        _mark_user_bp(user_indices[-2])
            pl: dict[str, Any] = {
                "model": self.model,
                "max_tokens": max_tokens,
                "system": sys_val,
                "messages": msg_out,
            }
            if effort:
                pl["output_config"] = {"effort": effort}
            if stream:
                pl["stream"] = True
            if tools:
                tlist = [
                    {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "input_schema": t.get("parameters", {"type": "object", "properties": {}}),
                    }
                    for t in tools
                ]
                if use_cache and tlist:
                    tlist[-1]["cache_control"] = {"type": "ephemeral"}
                pl["tools"] = tlist
            return pl

        last_err = ""
        try:
            http_to = httpx.Timeout(timeout, connect=20.0)
            async with _model_http(self, http_to) as client:
                is_official_ant = "api.anthropic.com" in self.base_url.lower()
                _ab = f"anthropic:{self.base_url}:{self.model}"
                max_attempts = max(0, int(max_429_retries)) + 1
                for attempt in range(max_attempts):
                    _avail_a = _select_ordered_keys(_ab, self.api_keys, exclude_cooled=True)
                    if not _avail_a:
                        wait_s = _shortest_cooldown_sec(_ab, self.api_keys)
                        if attempt > 0 or wait_s > 5.0 or max_attempts <= 1:
                            last_err = last_err or f"All keys in cooldown ({wait_s:.1f}s remaining)"
                            break
                        _avail_a = await _await_cooldown_keys(_ab, self.api_keys, wait_s)
                        if not _avail_a:
                            last_err = last_err or f"All keys in cooldown ({_shortest_cooldown_sec(_ab, self.api_keys):.1f}s remaining)"
                            break
                    elif attempt > 0:
                        await asyncio.sleep(min(4.0, 0.8 * attempt))
                    for key in _avail_a if max_attempts > 1 else _avail_a[:1]:
                        headers = {
                            "x-api-key": key,
                            "anthropic-version": "2023-06-01",
                            "Content-Type": "application/json",
                            "Accept": "text/event-stream, application/json",
                        }
                        if not is_official_ant:
                            headers["Authorization"] = f"Bearer {key}"
                        payload = _build_ant_payload(enable_prompt_cache)
                        if not stream:
                            resp = await client.post(ep, headers=headers, json=payload)
                            _record_http_body(self, resp)
                            if resp.status_code == 200:
                                _mark_key_success(_ab, self.api_keys, key)
                                return _checked_response(resp.json())
                            last_err = f"HTTP {resp.status_code}: {_provider_error(resp.text)}"
                            if resp.status_code in (429, 503, 529):
                                _mark_key_cooldown(_ab, key, resp.status_code, resp.headers.get("retry-after"))
                                continue
                            raise RuntimeError(f"Anthropic API error {last_err}")

                        async with client.stream("POST", ep, headers=headers, json=payload) as resp:
                            if resp.status_code != 200:
                                err_body = (await resp.aread()).decode("utf-8", errors="replace")[:400]
                                last_err = f"HTTP {resp.status_code}: {_provider_error(err_body)}"
                                if resp.status_code in (429, 503, 529):
                                    _mark_key_cooldown(_ab, key, resp.status_code, resp.headers.get("retry-after"))
                                    continue
                                raise RuntimeError(f"Anthropic API error {last_err}")

                            ctype = (resp.headers.get("content-type") or "").lower()
                            if "application/json" in ctype and "text/event-stream" not in ctype:
                                return _checked_response(json.loads(await resp.aread()))

                            blocks_by_idx: dict[int, dict[str, Any]] = {}
                            tool_json_bufs: dict[int, list[str]] = {}
                            usage: dict[str, Any] = {}
                            resp_model = None
                            stopped = False
                            async for raw_line in resp.aiter_lines():
                                s = raw_line.strip()
                                if not s.startswith("data:"):
                                    continue
                                body_s = s[5:].strip()
                                if not body_s or body_s == "[DONE]":
                                    break
                                try:
                                    ev = json.loads(body_s)
                                except ValueError as exc:
                                    raise RuntimeError("Anthropic 数据流格式错误。") from exc
                                if not isinstance(ev, dict):
                                    continue
                                etype = str(ev.get("type") or "")
                                if etype == "message_start":
                                    msg_obj = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                                    if msg_obj.get("model"):
                                        resp_model = str(msg_obj["model"])
                                    if isinstance(msg_obj.get("usage"), dict):
                                        usage.update(msg_obj["usage"])
                                elif etype == "content_block_start":
                                    idx = int(ev.get("index", len(blocks_by_idx)))
                                    cb = dict(ev.get("content_block") or {})
                                    if cb.get("type") == "tool_use":
                                        tool_json_bufs[idx] = []
                                    blocks_by_idx[idx] = cb
                                elif etype == "content_block_delta":
                                    idx = int(ev.get("index", 0))
                                    delta = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
                                    dtype = str(delta.get("type") or "")
                                    blk = blocks_by_idx.setdefault(idx, {"type": "text", "text": ""})
                                    if dtype == "text_delta" and isinstance(delta.get("text"), str):
                                        blk["text"] = str(blk.get("text") or "") + delta["text"]
                                        if on_text_delta:
                                            await on_text_delta(delta["text"])
                                    elif dtype == "thinking_delta" and isinstance(delta.get("thinking"), str):
                                        blk["thinking"] = str(blk.get("thinking") or "") + delta["thinking"]
                                    elif dtype == "signature_delta" and isinstance(delta.get("signature"), str):
                                        blk["signature"] = str(blk.get("signature") or "") + delta["signature"]
                                    elif dtype == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                                        tool_json_bufs.setdefault(idx, []).append(delta["partial_json"])
                                elif etype == "content_block_stop":
                                    idx = int(ev.get("index", 0))
                                    if idx in tool_json_bufs and idx in blocks_by_idx:
                                        raw_j = "".join(tool_json_bufs.pop(idx)).strip()
                                        if raw_j:
                                            blocks_by_idx[idx]["input"] = parse_tool_arguments_json(raw_j)
                                elif etype == "message_delta":
                                    _checked_response(ev.get("delta") or {"type": "message_delta"})
                                    if isinstance(ev.get("usage"), dict):
                                        for uk, uv in ev["usage"].items():
                                            if uv is None:
                                                continue
                                            # Never let a relay's placeholder 0 in message_delta wipe non-zero input/cache tokens from message_start!
                                            if isinstance(uv, (int, float)) and uv == 0 and uk in usage and (usage.get(uk) or 0) > 0:
                                                continue
                                            usage[uk] = uv
                                elif etype == "message_stop":
                                    stopped = True
                                    break
                                elif etype == "error":
                                    err_obj = ev.get("error") or ev
                                    raise RuntimeError(_provider_error(err_obj))

                            if not stopped or tool_json_bufs:
                                raise RuntimeError("Anthropic 数据流未完成。")
                            content = [blocks_by_idx[k] for k in sorted(blocks_by_idx)]
                            return {"model": resp_model, "content": content, "usage": usage or None}
        except httpx.HTTPError as exc:
            raise RuntimeError(format_network_error(exc, self.base_url)) from exc
        raise RuntimeError(f"All Anthropic API keys exhausted or unavailable: {last_err}")


def build_anthropic_user_content(text: str, image_paths: list[Path] | None = None) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for p in image_paths or []:
        if p.is_file():
            mime, b64 = _encode_image_b64(p)
            blocks.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": mime, "data": b64},
                }
            )
    blocks.append({"type": "text", "text": text})
    return blocks


# ---------------------------------------------------------------------------
# Streaming Local CLI Adapters (Antigravity agy.EXE & Codex CLI)
# ---------------------------------------------------------------------------

def _collect_extra_cli_dirs(project_root: Path, attached_images: list[Path] | None = None) -> list[str]:
    """Return unique external directories (snapshots, local skills, attached image parents) for CLI --add-dir."""
    root_res = project_root.resolve()
    candidates: list[Path] = []
    try:
        SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        candidates.append(SNAPSHOTS_DIR.resolve())
    except OSError:
        pass
    home = Path.home()
    for skill_dir in (
        home / ".agents" / "skills",
        home / ".codex",
        home / ".gemini",
    ):
        try:
            if skill_dir.is_dir():
                candidates.append(skill_dir.resolve())
        except OSError:
            pass
    for img in (attached_images or [])[:8]:
        try:
            p = img.resolve()
            parent = p if p.is_dir() else p.parent
            if parent.exists():
                candidates.append(parent)
        except OSError:
            continue
    extra: list[Path] = []
    for cand in candidates:
        if cand == root_res or root_res in cand.parents:
            continue
        if any(cand == existing or existing in cand.parents for existing in extra):
            continue
        extra.append(cand)
        if len(extra) >= 10:
            break
    return [str(d) for d in extra]


_AGY_MODEL_EFFORT_SUFFIX_RE = re.compile(r"^(.*)-(none|low|medium|high|xhigh|max)$", re.IGNORECASE)


def _resolve_agy_model_and_effort(model: str, effort: str, *, micro_fast: bool = False) -> tuple[str, str]:
    """A suffixed model already specifies effort. Speed never changes either value."""
    model = model.strip()
    effort = effort.strip()
    if effort and effort not in ("none", "low", "medium", "high", "xhigh", "max"):
        raise ValueError("agy 推理强度无效。")
    match = _AGY_MODEL_EFFORT_SUFFIX_RE.fullmatch(model)
    if match:
        if effort and match.group(2).lower() != effort:
            raise ValueError("agy 模型后缀和请求的推理强度冲突，未发送请求。")
        return model, ""
    return model, effort


def _format_tool_detail(tool_name: str, params: Any) -> str:
    """Produce a concise, human-readable target/argument summary for transparent tool timelines."""
    if not isinstance(params, dict) or not params:
        return ""
    for key in ("Path", "path", "target_path", "rel_path", "file_path", "TargetFile", "file"):
        v = params.get(key)
        if isinstance(v, str) and v.strip():
            name = Path(v.strip()).name or v.strip()
            s_ln = params.get("StartLine") or params.get("start_line")
            e_ln = params.get("EndLine") or params.get("end_line")
            if s_ln and e_ln:
                return f"{name}:{s_ln}-{e_ln}"
            return name[:80]
    for key in ("CommandLine", "command", "cmd", "script"):
        v = params.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip().splitlines()[0][:96]
    if params.get("ServerName") and params.get("ToolName"):
        return f"{params['ServerName']}.{params['ToolName']}"
    for key in ("query", "Query", "pattern", "Pattern", "goal", "prompt", "Prompt", "preset", "camera_preset", "title", "url"):
        v = params.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip().splitlines()[0][:88]
    try:
        raw = json.dumps(params, ensure_ascii=False)
        return raw[:88] + ("…" if len(raw) > 88 else "")
    except Exception:
        return ""


_AGY_BRAIN_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def scan_agy_brain_activity(
    conversation_id: str,
    since_mtime: float,
    *,
    brain_root: Path | None = None,
) -> tuple[float, list[Path]]:
    """Detect active background subagent output in Antigravity CLI brain dir while parent stdout is silent."""
    cid = (conversation_id or "").strip()
    if not cid:
        return since_mtime, []
    broot = brain_root if brain_root is not None else (Path.home() / ".gemini" / "antigravity-cli" / "brain")
    bdir = broot / cid
    if not bdir.is_dir():
        return since_mtime, []
    newest = since_mtime
    new_imgs_pairs: list[tuple[float, Path]] = []
    try:
        for fp in bdir.iterdir():
            if not fp.is_file():
                continue
            try:
                mt = fp.stat().st_mtime
            except OSError:
                continue
            if mt > newest:
                newest = mt
            if mt > since_mtime and fp.suffix.lower() in _AGY_BRAIN_IMG_EXTS:
                new_imgs_pairs.append((mt, fp))
    except OSError:
        pass
    for sub in (
        bdir / ".system_generated" / "logs" / "transcript.jsonl",
        bdir / ".system_generated" / "logs" / "transcript_full.jsonl",
    ):
        try:
            if sub.is_file():
                mt = sub.stat().st_mtime
                if mt > newest:
                    newest = mt
        except OSError:
            pass
    new_imgs_pairs.sort(key=lambda pair: pair[0])
    return newest, [fp for _, fp in new_imgs_pairs]


_NONZERO_EXIT_RE = re.compile(
    r"(?:Command exited with code\s+([1-9]\d*)|Exit code:\s*([1-9]\d*)|Traceback \(most recent call last\):|\b(?:AttributeError|SyntaxError|NameError|TypeError|RuntimeError|ModuleNotFoundError):)",
    flags=re.IGNORECASE,
)


def _studio_connection_blocked(command: str, output: str) -> bool:
    # Only match an actual local bridge failure. Never retry a possibly committed write.
    return bool(re.search(r"\b(?:gamecraft|dreamcraft)(?:\.exe)?[\s\x22\x27]|/api/studio/", command, re.I)
                and re.search(r"无法连接 GameCraft 本地服务|(?:127\.0\.0\.1|localhost).{0,150}"
                              r"(?:operation not permitted|permission denied|connection refused)", output, re.I))


def _detect_command_failure_in_output(text: str) -> str:
    """Return a concise failure tag when tool output reports a non-zero exit code or traceback."""
    s = str(text or "")
    if not s:
        return ""
    m = _NONZERO_EXIT_RE.search(s)
    if not m:
        return ""
    code = m.group(1) or m.group(2)
    if code:
        return f"exit_code_{code}"
    return m.group(0).strip()[:60]


def compute_tool_wall_union_sec(tool_events: list[dict[str, Any]]) -> float:
    """Merge overlapping [start_sec, end_sec] tool intervals into true union wall-clock duration.

    Falls back to sequential sum only when no events carry valid start_sec/end_sec timestamps.
    """
    intervals: list[tuple[float, float]] = []
    has_any_interval = False
    fallback_sum = 0.0
    for te in (tool_events or []):
        if not isinstance(te, dict):
            continue
        s = te.get("start_sec")
        e = te.get("end_sec")
        if isinstance(s, (int, float)) and isinstance(e, (int, float)) and e >= s:
            intervals.append((float(s), float(e)))
            has_any_interval = True
        elif isinstance(te.get("duration_sec"), (int, float)) and float(te["duration_sec"]) > 0:
            fallback_sum += float(te["duration_sec"])
    if not has_any_interval:
        return round(fallback_sum, 2)
    intervals.sort(key=lambda pair: (pair[0], pair[1]))
    cur_s, cur_e = intervals[0]
    total = 0.0
    for ns, ne in intervals[1:]:
        if ns <= cur_e:
            if ne > cur_e:
                cur_e = ne
        else:
            total += cur_e - cur_s
            cur_s, cur_e = ns, ne
    total += cur_e - cur_s
    return round(total, 2)


def classify_tool_failure_recovery(tool_events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split failed tool calls into recoveredFailures vs finalFailedTools.

    A failure is considered recovered when a subsequent call to the same tool name
    (or same base command family) succeeded later in the same turn.
    """
    recovered: list[dict[str, Any]] = []
    final_failed: list[dict[str, Any]] = []
    n = len(tool_events or [])
    for idx, te in enumerate(tool_events or []):
        if not isinstance(te, dict) or te.get("ok") is not False:
            continue
        tname = str(te.get("tool") or "")
        later_ok = any(
            isinstance(later, dict)
            and str(later.get("tool") or "") == tname
            and later.get("ok") is True
            for later in tool_events[idx + 1 : n]
        )
        if later_ok:
            recovered.append(te)
        else:
            final_failed.append(te)
    return recovered, final_failed


def inspect_agy_transcript_metrics(
    conversation_id: str,
    *,
    brain_root: Path | None = None,
) -> dict[str, int]:
    """Read optional inner PLANNER_RESPONSE count and single-call input token peaks from agy transcript."""
    cid = (conversation_id or "").strip()
    if not cid:
        return {}
    broot = brain_root if brain_root is not None else (Path.home() / ".gemini" / "antigravity-cli" / "brain")
    tpath = broot / cid / ".system_generated" / "logs" / "transcript.jsonl"
    if not tpath.is_file():
        return {}
    inner_calls = 0
    peak_in = 0
    last_in = 0
    try:
        with tpath.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                rtype = str(row.get("type") or row.get("step_type") or "").upper()
                if "PLANNER_RESPONSE" in rtype:
                    inner_calls += 1
                usage = row.get("usage") if isinstance(row.get("usage"), dict) else None
                if usage:
                    cnt = _parse_single_call_input_tokens(usage)
                    if cnt > 0:
                        last_in = cnt
                        if cnt > peak_in:
                            peak_in = cnt
    except OSError:
        return {}
    return {
        "inner_llm_calls": inner_calls,
        "peak_single_input_tokens": peak_in,
        "current_context_tokens": last_in,
    }


def normalize_provider_usage(usage_raw: dict[str, Any] | None, source: str) -> dict[str, int | None]:
    """Normalize provider usage keeping explicit 0 distinct from unknown None.

    Strictly separates:
    - `cli_codex`: `input_tokens` ALREADY includes `cached_input_tokens` (never double-count).
    - `cli_agy`: `input_tokens` is uncached; total prompt tokens = uncached + cache_read + cache_write
      (returns None for `prompt_tokens` if `input_tokens` is absent even when cache fields exist).
    """
    src = str(source or "").strip().lower()
    if not isinstance(usage_raw, dict) or not usage_raw:
        return {
            "prompt_tokens": None,
            "uncached_input_tokens": None,
            "completion_tokens": None,
            "cached_tokens": None,
            "cache_write_tokens": None,
            "invisible_tokens": None,
            "usage_source": src or "unknown",
            "usage_known": False,
        }

    def _opt_int(*candidates: Any) -> int | None:
        for val in candidates:
            if val is None or isinstance(val, bool):
                continue
            try:
                if isinstance(val, str) and not val.strip():
                    continue
                if isinstance(val, float) and not val.is_integer():
                    continue
                count = int(val)
                if count >= 0:
                    return count
            except (TypeError, ValueError, OverflowError):
                continue
        return None

    if src in ("gemini", "gemini_api", "gemini_native") or "promptTokenCount" in usage_raw:
        pt = _opt_int(usage_raw.get("promptTokenCount"))
        ct = _opt_int(usage_raw.get("candidatesTokenCount"))
        cat = _opt_int(usage_raw.get("cachedContentTokenCount"))
        inv = _opt_int(usage_raw.get("thoughtsTokenCount"))
        if ct is not None:
            ct += inv or 0
        uncached = max(0, pt - cat) if (pt is not None and cat is not None) else (pt if cat is None else None)
        cw = None
    elif src == "cli_agy":
        uncached = _opt_int(usage_raw.get("input_tokens"))
        cat = _opt_int(usage_raw.get("cache_read_tokens"))
        cw = _opt_int(usage_raw.get("cache_write_tokens"), usage_raw.get("cache_creation_input_tokens"))
        pt = None if uncached is None else uncached + (cat or 0) + (cw or 0)
        ct = _opt_int(usage_raw.get("output_tokens"))
        inv = _opt_int(usage_raw.get("thinking_tokens"))
    elif src == "cli_codex":
        # Codex CLI reports input_tokens inclusive of cached_input_tokens.
        pt = _opt_int(usage_raw.get("input_tokens"))
        raw_cat = _opt_int(usage_raw.get("cached_input_tokens"), usage_raw.get("cache_read_tokens"))
        cat = raw_cat
        cw = _opt_int(usage_raw.get("cache_write_tokens"))
        uncached = max(0, pt - (cat or 0) - (cw or 0)) if pt is not None else None
        ct = _opt_int(usage_raw.get("output_tokens"))
        inv = _opt_int(usage_raw.get("reasoning_output_tokens"), usage_raw.get("thinking_tokens"))
    elif src == "cli_gemini":
        pt = _opt_int(usage_raw.get("input_tokens"), usage_raw.get("prompt_tokens"), usage_raw.get("input"))
        cat = _opt_int(usage_raw.get("cached"), usage_raw.get("cached_tokens"), usage_raw.get("cache_read_tokens"))
        cw = _opt_int(usage_raw.get("cache_write_tokens"))
        uncached = max(0, pt - (cat or 0) - (cw or 0)) if pt is not None else None
        ct = _opt_int(usage_raw.get("output_tokens"), usage_raw.get("completion_tokens"), usage_raw.get("output"))
        inv = _opt_int(usage_raw.get("thoughts"), usage_raw.get("thinking_tokens"))
    elif src in ("anthropic", "cli_claude", "anthropic_messages"):
        uncached = _opt_int(usage_raw.get("input_tokens"))
        cat = _opt_int(usage_raw.get("cache_read_input_tokens"), usage_raw.get("cache_read_tokens"))
        cw = _opt_int(usage_raw.get("cache_creation_input_tokens"), usage_raw.get("cache_write_tokens"))
        pt = None if uncached is None else uncached + (cat or 0) + (cw or 0)
        c_det = usage_raw.get("output_tokens_details") if isinstance(usage_raw.get("output_tokens_details"), dict) else {}
        ct = _opt_int(usage_raw.get("output_tokens"))
        inv = _opt_int(usage_raw.get("thinking_tokens"), c_det.get("thinking_tokens"))
    else:
        p_det = usage_raw.get("prompt_tokens_details") or usage_raw.get("input_tokens_details") or {}
        c_det = usage_raw.get("completion_tokens_details") or usage_raw.get("output_tokens_details") or {}
        pd = p_det if isinstance(p_det, dict) else {}
        cd = c_det if isinstance(c_det, dict) else {}
        pt = _opt_int(usage_raw.get("prompt_tokens"), usage_raw.get("input_tokens"))
        raw_cat = _opt_int(
            pd.get("cached_tokens"),
            usage_raw.get("cached_tokens"),
            usage_raw.get("cached_input_tokens"),
            usage_raw.get("cache_read_input_tokens"),
            usage_raw.get("cache_read_tokens"),
        )
        cat = raw_cat
        cw = _opt_int(pd.get("cache_write_tokens"), usage_raw.get("cache_write_tokens"))
        uncached = max(0, pt - (cat or 0) - (cw or 0)) if pt is not None else None
        ct = _opt_int(usage_raw.get("completion_tokens"), usage_raw.get("output_tokens"))
        inv = _opt_int(
            cd.get("reasoning_tokens"),
            cd.get("thinking_tokens"),
            usage_raw.get("thought_tokens"),
            usage_raw.get("reasoning_tokens"),
            usage_raw.get("reasoning_output_tokens"),
            usage_raw.get("thinking_tokens"),
        )

    known = any(v is not None for v in (pt, ct, cat, cw, inv))
    return {
        "prompt_tokens": pt,
        "uncached_input_tokens": uncached,
        "completion_tokens": ct,
        "cached_tokens": cat,
        "cache_write_tokens": cw,
        "invisible_tokens": inv,
        "usage_source": src or "unknown",
        "usage_known": known,
    }


def _parse_single_call_input_tokens(usage_obj: dict[str, Any], source: str = "") -> int:
    if not isinstance(usage_obj, dict):
        return 0
    src = str(source or "").strip().lower()
    if src in ("cli_agy", "cli_codex"):
        norm = normalize_provider_usage(usage_obj, src)
        return int(norm["prompt_tokens"] or 0)
    inp = usage_obj.get("input_tokens") or usage_obj.get("prompt_tokens") or usage_obj.get("promptTokenCount") or 0
    cached = (
        usage_obj.get("cache_read_input_tokens")
        or usage_obj.get("cached_tokens")
        or usage_obj.get("cachedContentTokenCount")
        or 0
    )
    try:
        v = int(inp or 0)
        c = int(cached or 0)
    except (TypeError, ValueError):
        return 0
    # Avoid double-counting if input_tokens already includes cached tokens
    if usage_obj.get("input_includes_cached"):
        return v
    return v + c if (c > 0 and v < c * 10 and "cache_read_input_tokens" in usage_obj) else max(v, 0)


def _agy_guard_reason(ev: dict[str, Any]) -> str:
    """Reject unrecognized events without attributing them to tool use."""
    event = ev.get("event")
    if event == "step_update":
        payload = ev.get("step_update")
    elif event == "result":
        payload = ev.get("result")
    else:
        payload = {}
    if not isinstance(payload, dict):
        return "unrecognized"
    if any(obj.get(k) for obj in (ev, payload)
           for k in ("tool_info", "tool_name", "tool_calls", "tool_events", "denied_actions")):
        return "tool"
    if event == "step_update":
        step = payload.get("step_type")
        if step in ("tool", "tool_call"):
            return "tool"
        if step not in (
            "user_input", "system_message", "agent_response", "planner_response",
            "thinking", "thought", "planner_thought", "error",
        ):
            return "unrecognized"
    elif event not in ("init", "result", "error", "failed"):
        return "unrecognized"
    return ""


_CODEX_TOOL_ITEM_TYPES = frozenset({
    "command_execution",
    "mcp_tool_call",
    "file_change",
    "function_call",
    "tool_call",
    "web_search",
    "subagent",
    "local_shell_call",
})


_CODEX_TEXT_DELTAS = ("item.delta", "response.output_text.delta")


def _codex_delta_reason(ev: dict[str, Any]) -> str:
    """Accept only an output-text envelope. Never classify the prose itself."""
    item = ev.get("item", {})
    if not isinstance(item, dict):
        return "unrecognized"
    for payload in (ev, item):
        if any(k in payload for k in ("command", "tool", "tool_name", "tool_calls", "tool_info", "function_call")):
            return "tool"
    for kind in (ev.get("item_type", "agent_message"), item.get("type", "agent_message")):
        if not isinstance(kind, str):
            return "unrecognized"
        if kind in _CODEX_TOOL_ITEM_TYPES:
            return "tool"
        if kind not in ("agent_message", "output_text"):
            return "unrecognized"
    if not isinstance(ev.get("delta"), str) or ev.get("event", ev["type"]) != ev["type"]:
        return "unrecognized"
    if any(key not in ("id", "type", "text", "status") or not isinstance(value, str)
           for key, value in item.items()):
        return "unrecognized"
    for key, value in ev.items():
        if key in ("item", "type", "delta", "event"):
            continue
        if key in ("id", "thread_id", "turn_id", "item_id", "request_id", "response_id", "item_type", "model", "obfuscation"):
            if isinstance(value, str):
                continue
        elif key in ("sequence_number", "output_index", "content_index"):
            if type(value) is int and value >= 0:
                continue
        elif key == "logprobs" and value in (None, []):
            continue
        return "unrecognized"
    return ""


def _codex_guard_reason(ev: dict[str, Any]) -> str:
    """Distinguish confirmed Codex tool attempts from unrecognized protocol events."""
    if any(ev.get(k) for k in ("tool_name", "tool_info", "tool_calls")):
        return "tool"
    event = ev.get("type")
    if event in _CODEX_TEXT_DELTAS:
        return _codex_delta_reason(ev)
    if event in ("item.started", "item.updated", "item.completed", "message"):
        item = ev.get("item")
        if not isinstance(item, dict):
            return "unrecognized"
        itype = str(item.get("type") or "")
        if itype in ("agent_message", "reasoning", "error"):
            return ""
        if itype in _CODEX_TOOL_ITEM_TYPES:
            return "tool"
        return "unrecognized"
    if event in ("thread.started", "turn.started", "turn.completed", "turn.failed", "error"):
        return ""
    return "unrecognized"


def _planner_tool_attempt(provider: str, ev: dict[str, Any]) -> bool:
    """Only allow conversation bookkeeping, reasoning and text in the planner stream."""
    if provider == "cli_agy":
        return bool(_agy_guard_reason(ev))
    return bool(_codex_guard_reason(ev))


def _summarize_cli_attempt(att: dict[str, Any], index: int) -> dict[str, Any]:
    usage = att.get("usage")
    usage_source = str(att.get("usage_source") or "unknown")
    reported_model = att.get("reported_model")
    return {
        "attemptIndex": index,
        "process_reused": bool(att.get("process_reused")),
        **({"planner_profile": att["planner_profile"]} if "planner_profile" in att else {}),
        "attemptId": att.get("attempt_id"),
        "ok": bool(att.get("ok")),
        "duration_sec": att.get("duration_sec"),
        "process_spawn_sec": att.get("process_spawn_sec"),
        "first_transport_sec": att.get("first_transport_sec"),
        "ttft_sec": att.get("ttft_sec"),
        "stream_tail_sec": att.get("stream_tail_sec"),
        "terminal_to_exit_sec": att.get("terminal_to_exit_sec"),
        "timeout_phase": att.get("timeout_phase"),
        "intercepted": bool(att.get("planner_tool_attempted") or att.get("planner_protocol_rejected")),
        "intercept_event": att.get("planner_tool_event") or "",
        "usage": usage if isinstance(usage, dict) else None,
        "usage_source": usage_source,
        "usage_normalized": normalize_provider_usage(usage if isinstance(usage, dict) else None, usage_source),
        "usage_visible": bool(usage),
        "resolved_model": att.get("resolved_model"),
        "reported_model": reported_model,
        "reported_model_present": bool(reported_model),
        "cli_process_started": att.get("cli_process_started"),
        "inner_llm_calls": att.get("inner_llm_calls"),
        "provider_request_id": att.get("provider_request_id"),
        "effective_effort": att.get("effective_effort"),
        "error": att.get("error"),
    }


# The CLI supplies transport and model access only. GameCraft owns its own
# tool catalog, authorization, observations, and external side effects.
_AGY_HOST_PROFILE = """---
name: {name}
description: GameCraft planner
excludeDefaultComponents: true
tools: []
model: inherit
commandExecutionPolicy: "off"
---
# GameCraft
You are GameCraft's model. Follow the conversation and tool protocol provided by the host. Return only the requested output. The host executes operations and supplies all observations. Do not run external tools or read the host filesystem.
"""


@lru_cache(maxsize=8)
def _agy_supports_profile_version(exe: str, mtime_ns: int, size: int) -> bool:
    """Use the original isolated transport for old or unrecognized clients."""
    result = subprocess.run(
        [exe, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=3, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    ver = re.search(rb"\b(\d+)\.(\d+)\.(\d+)\b", result.stdout)
    return bool(result.returncode == 0 and ver and tuple(map(int, ver.groups())) >= (1, 6, 4))


def _agy_profile_supported(exe: str) -> bool:
    try:
        stat = Path(exe).stat()
        return _agy_supports_profile_version(exe, stat.st_mtime_ns, stat.st_size)
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


async def run_local_cli_turn(
    provider: str,
    prompt: str,
    project_root: Path,
    *,
    engine_cfg: dict[str, Any],
    model: str = "",
    effort: str = "",
    mode: str = "agent",
    attached_images: list[Path] | None = None,
    cli_conversation_id: str = "",
    micro_fast: bool = False,
    emit: ProgressCallback | None = None,
    timeout: int = 360,
    fresh_prompt: str = "",
    editor_only: bool = False,
    idle_only: bool = False,
    transport=None,
) -> dict[str, Any]:
    """Run a CLI turn. An editor planner has no delegated tool authority.

    For either isolated planner, if the first attempt triggers the
    read-only internal-tool guard, that process is immediately terminated and its
    output discarded; one clean fresh retry is then attempted with an explicit
    no-tools / JSON-only reminder.
    """
    model, effort = model.strip(), effort.strip()

    def _new_attempt() -> dict[str, Any]:
        return {
            "ok": False, "text": "", "attempt_id": uuid.uuid4().hex,
            "requested_model": model, "requested_effort": effort,
            "resolved_model": None, "reported_model": None, "effective_effort": None,
            "provider_request_id": None, "cli_process_started": False, "outer_cli_calls": 0,
            "inner_llm_calls": None, "usage": None, "usage_source": provider,
            "tool_events": [], "cli_conversation_id": "", "stderr": "",
        }

    result = _new_attempt()
    if not project_root.is_dir():
        raise ValueError("当前工程目录已失效，请重新选择工程并新建对话。")
    t_turn_0 = time.perf_counter()
    try:
        if editor_only:
            if provider not in ("cli_agy", "cli_codex"):
                raise ValueError("该 CLI 尚未启用隔离规划。")
            if cli_conversation_id or (attached_images and provider != "cli_codex") or any(project_root.iterdir()):
                raise ValueError("只读规划需要独立空目录，不允许续接会话或挂载文件。")
            if not model or model.lower() == "auto":
                raise ValueError("请先明确选择规划模型。")
            if provider == "cli_agy" and prompt.lstrip().startswith("/"):
                raise ValueError("只读规划禁止斜杠命令。")
            mode = "plan"
        if model.startswith("-") or re.search(r"\s", model):
            raise ValueError("CLI 模型名称无效。")
        if provider == "cli_codex":
            model = model or codex_default_model()
        if provider in ("cli_gemini", "cli_claude") and effort:
            raise ValueError("当前 CLI 适配器不支持指定推理强度，未发送请求。")
        result.update(await _execute_cli(
            provider, prompt, project_root, engine_cfg, model, effort, mode, attached_images,
            cli_conversation_id, micro_fast, emit, timeout, editor_only, result,
            **({"idle_only": True} if idle_only else {}),
            **({"transport": transport} if transport and editor_only and idle_only else {}),
        ))
    except (ValueError, OSError, RuntimeError) as exc:
        message = "CLI 无法启动，请检查程序路径和执行权限。" if isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError) else str(exc)
        result.update(ok=False, error=message, text=message)

    # These host-local perf_counter anchors are consumed only by the turn
    # recorder. They do not go in cli_attempts, the journal or model prompts.
    timing = [(t_turn_0, result.pop("_stream_started_at", None))]
    first_summary = _summarize_cli_attempt(result, 1)
    if editor_only and provider in ("cli_codex", "cli_agy") and (
        result.get("planner_tool_attempted") is True or _is_transient_cli_network_error(result)
    ):
        is_tool_retry = result.get("planner_tool_attempted") is True
        prev_outer_calls = int(result.get("outer_cli_calls") or 0)
        first_event = str(result.get("planner_tool_event") or "")
        first_error = str(result.get("error") or result.get("text") or "")[:200]
        rem_timeout = timeout if idle_only else int(timeout - (time.perf_counter() - t_turn_0))
        if rem_timeout >= 15 and project_root.is_dir() and not any(project_root.iterdir()):
            if not is_tool_retry and _CLI_TRANSIENT_NETWORK_RETRY_DELAY_SEC > 0:
                await asyncio.sleep(_CLI_TRANSIENT_NETWORK_RETRY_DELAY_SEC)
            retry_attempt = _new_attempt()
            retry_prompt = (fresh_prompt or prompt) + (_PLANNER_RETRY_NOTICE if is_tool_retry else "")
            retry_start = time.perf_counter()
            try:
                retry_attempt.update(await _execute_cli(
                    provider, retry_prompt, project_root, engine_cfg, model, effort, mode, attached_images,
                    "", micro_fast, emit, rem_timeout, True, retry_attempt,
                    **({"idle_only": True} if idle_only else {}),
                ))
            except (ValueError, OSError, RuntimeError) as retry_exc:
                message = "CLI 无法启动，请检查程序路径和执行权限。" if isinstance(retry_exc, OSError) and not isinstance(retry_exc, FileNotFoundError) else str(retry_exc)
                retry_attempt.update(ok=False, error=message, text=message)
            retry_attempt["outer_cli_calls"] = prev_outer_calls + int(retry_attempt.get("outer_cli_calls") or 0)
            if is_tool_retry:
                retry_attempt["planner_tool_retry_count"] = 1
                retry_attempt["planner_tool_retry_from_event"] = first_event
                if retry_attempt.get("ok") and not retry_attempt.get("planner_tool_attempted") and not retry_attempt.get("tool_events"):
                    retry_attempt["planner_tool_attempted"] = False
            else:
                retry_attempt["transient_network_retry_count"] = 1
                retry_attempt["transient_network_retry_from_error"] = first_error
            timing.append((retry_start, retry_attempt.pop("_stream_started_at", None)))
            retry_attempt["_cli_timing"] = timing
            retry_summary = _summarize_cli_attempt(retry_attempt, 2)
            retry_attempt["cli_attempts"] = [first_summary, retry_summary]
            retry_attempt["usage_source"] = retry_attempt.get("usage_source") or provider
            retry_attempt["usage_normalized"] = normalize_provider_usage(
                retry_attempt.get("usage") if isinstance(retry_attempt.get("usage"), dict) else None,
                retry_attempt["usage_source"],
            )
            retry_attempt["usage_visible"] = bool(retry_attempt.get("usage"))
            retry_attempt["reported_model_present"] = bool(retry_attempt.get("reported_model"))
            retry_attempt["total_attempts_duration_sec"] = round(
                float(result.get("duration_sec") or 0.0) + float(retry_attempt.get("duration_sec") or 0.0), 3
            )
            return retry_attempt
    result["_cli_timing"] = timing
    result["cli_attempts"] = [first_summary]
    result["usage_source"] = result.get("usage_source") or provider
    result["usage_normalized"] = normalize_provider_usage(
        result.get("usage") if isinstance(result.get("usage"), dict) else None,
        result["usage_source"],
    )
    result["usage_visible"] = bool(result.get("usage"))
    result["reported_model_present"] = bool(result.get("reported_model"))
    result["total_attempts_duration_sec"] = result.get("duration_sec")
    return result


async def _execute_cli(
    provider: str, prompt: str, project_root: Path, engine_cfg: dict[str, Any],
    model: str, effort: str, mode: str, attached_images: list[Path] | None,
    cli_conversation_id: str, micro_fast: bool, emit: ProgressCallback | None,
    timeout: int, editor_only: bool, attempt: dict[str, Any], *, idle_only: bool = False, transport=None,
) -> dict[str, Any]:
    async def invoke(folder: Path, profile: str = "") -> dict[str, Any]:
        return await _stream_cli_process(
            provider, prompt, folder, engine_cfg, model, effort, mode, attached_images,
            cli_conversation_id, micro_fast, emit, timeout, editor_only, attempt,
            idle_only=idle_only, planner_agent=profile, transport=transport,
        )

    if editor_only and provider == "cli_agy":
        exe = find_agy_bin(engine_cfg.get("agyBin") or "")
        if (transport and transport.process) or await asyncio.to_thread(_agy_profile_supported, exe):
            if transport is not None:
                folder = transport.workspace()
                if not transport.profile:
                    transport.profile = "gc-planner-" + uuid.uuid4().hex[:12]
                    path = folder / ".agents" / "agents" / (transport.profile + ".md")
                    path.parent.mkdir(parents=True)
                    path.write_text(_AGY_HOST_PROFILE.format(name=transport.profile), encoding="utf-8")
                attempt["planner_profile"] = "host_only"
                try:
                    return await invoke(folder, transport.profile)
                finally:
                    if not attempt.get("planner_paused"):
                        if transport.process is not None:
                            reason = attempt.pop("_planner_stop", "interrupted")
                            if attempt.get("planner_tool_attempted"):
                                reason = "tool_guard"
                            elif attempt.get("timeout_phase"):
                                reason = "timeout"
                            stops = transport.stats.setdefault("plannerStops", {})
                            stops[reason] = stops.get(reason, 0) + 1
                        await transport.close()

            from .runtime.turn_directory import TurnDirectory

            # Keep the planner root empty. A separate, fresh workspace contains
            # just a static local profile, never a user file, credential or prompt.
            with TurnDirectory(prefix="gc-model-") as tmp:
                folder = Path(tmp)
                name = "gc-planner-" + uuid.uuid4().hex[:12]
                path = folder / ".agents" / "agents" / (name + ".md")
                path.parent.mkdir(parents=True)
                path.write_text(_AGY_HOST_PROFILE.format(name=name), encoding="utf-8")
                attempt["planner_profile"] = "host_only"
                return await invoke(folder, name)
        attempt["planner_profile"] = "legacy_isolated"
    return await invoke(project_root)


async def _drain_cli_stderr(stream, chunks: list[bytearray], on_activity=None) -> None:
    """Drain for the life of the process without retaining the request or its callbacks."""
    if stream is None:
        return
    while chunk := await stream.read(65536):
        if on_activity is not None:
            on_activity()
        if not chunks:
            chunks.append(bytearray())
        room = 256 * 1024 - len(chunks[0])
        if room:
            chunks[0].extend(chunk[:room])


async def _stream_cli_process(
    provider: str, prompt: str, project_root: Path, engine_cfg: dict[str, Any],
    model: str, effort: str, mode: str, attached_images: list[Path] | None,
    cli_conversation_id: str, micro_fast: bool, emit: ProgressCallback | None,
    timeout: int, editor_only: bool, attempt: dict[str, Any], *, idle_only: bool, planner_agent: str, transport=None,
) -> dict[str, Any]:
    async def _emit(ev: dict[str, Any]) -> None:
        if emit:
            await emit(ev)

    if provider == "cli_codex":
        codex_exe = find_codex_bin(engine_cfg.get("codexBin") or "")
        if transport:
            await transport.check_login(codex_exe, check_codex_login)
        else:
            await asyncio.to_thread(check_codex_login, codex_exe)
    live = transport if editor_only and idle_only and planner_agent and provider == "cli_agy" else None
    reused = bool(live and live.process is not None)
    extra_dirs = [] if editor_only or mode in ("plan", "ask") or provider == "cli_codex" else _collect_extra_cli_dirs(project_root, attached_images)
    stdin_payload: bytes | None = None

    def _build_cli_cmd(use_resume_id: str) -> list[str]:
        nonlocal stdin_payload
        stdin_payload = None
        if provider == "cli_agy":
            exe = find_agy_bin(engine_cfg.get("agyBin") or "")
            agy_mode = "plan" if mode in ("plan", "ask") else "accept-edits"
            eff_model, eff_flag = _resolve_agy_model_and_effort(model, effort, micro_fast=micro_fast)
            # Pass the actual prompt, never instructions to open a file outside the sandbox.
            c = [exe]
            if live or (os.name == "nt" and editor_only and len(subprocess.list2cmdline([prompt]).encode("utf-16-le")) > 48000):
                c.extend(["--input-format", "stream-json"])
                stdin_payload = (json.dumps({"event": "user", "message": {"role": "user", "content": prompt}}, ensure_ascii=False) + "\n").encode("utf-8")
            else:
                c.extend(["-p", prompt])
            c.extend(["--mode", agy_mode, "--output-format", "stream-json"])
            if agy_mode == "plan":
                # --disable-slash-commands also disables --mode plan in agy.
                c.append("--sandbox")
                if editor_only:
                    c.append("--no-server")
                    if planner_agent:
                        c.extend(["--agent", planner_agent])
            else:
                c.append("--dangerously-skip-permissions")
                if micro_fast:
                    c.append("--disable-slash-commands")
            for d in extra_dirs:
                c.extend(["--add-dir", d])
            if eff_model:
                c.extend(["--model", eff_model])
            if eff_flag:
                c.extend(["--effort", eff_flag])
            if use_resume_id:
                c.extend(["--resume", use_resume_id])
            return c
        if provider == "cli_codex":
            stdin_payload = prompt.encode("utf-8")
            return codex_exec_args(codex_exe, model, effort, mode, use_resume_id, editor_only, attached_images)
        if provider == "cli_claude":
            exe = find_claude_bin(engine_cfg.get("claudeBin") or "")
            perm = "plan" if mode in ("plan", "ask") else "bypassPermissions"
            # Pass prompt via stdin on Windows .cmd or long prompts to avoid cmd.exe 8KB limit / shell metacharacters
            use_stdin = len(prompt) > 6000 or (os.name == "nt" and exe.lower().endswith((".cmd", ".bat")))
            c = [exe, "-p"]
            if use_stdin:
                stdin_payload = prompt.encode("utf-8")
            else:
                c.append(prompt)
            c.extend(["--output-format", "stream-json", "--verbose", "--permission-mode", perm])
            for d in extra_dirs:
                c.extend(["--add-dir", d])
            if model:
                c.extend(["--model", model])
            if use_resume_id:
                c.extend(["--resume", use_resume_id])
            return c
        if provider == "cli_gemini":
            exe = find_gemini_cli_bin(engine_cfg.get("geminiCliBin") or "")
            use_stdin = len(prompt) > 6000 or (os.name == "nt" and exe.lower().endswith((".cmd", ".bat")))
            c = [exe, "--output-format", "stream-json"]
            if mode not in ("plan", "ask"):
                c.append("--yolo")
            if extra_dirs:
                c.extend(["--include-directories", ",".join(extra_dirs)])
            if model and model.strip().lower() != "auto":
                c.extend(["--model", model.strip()])
            if use_resume_id:
                c.extend(["--resume", use_resume_id])
            if use_stdin:
                stdin_payload = prompt.encode("utf-8")
                c.extend(["-p", ""])
            else:
                c.extend(["-p", prompt])
            return c
        raise ValueError(f"Unsupported CLI provider: {provider}")

    cmd = _build_cli_cmd(cli_conversation_id)

    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True

    env = build_subprocess_env()
    if editor_only:
        env["PWD"] = str(project_root.resolve())
        for key in list(env):
            if key in ("OLDPWD", "INIT_CWD", "CODEX_THREAD_ID") or key.startswith(("GAMECRAFT_", "GAS_", "ROBLOX_")):
                env.pop(key)
    t_spawn_0 = time.perf_counter()
    proc = live.process if reused else await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(project_root),
        stdin=asyncio.subprocess.PIPE if stdin_payload is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=8 * 1024 * 1024,
        env=env,
        **kwargs,
    )
    spawn_elapsed = round(max(0.0, time.perf_counter() - t_spawn_0), 4)
    suffix = _AGY_MODEL_EFFORT_SUFFIX_RE.fullmatch(model) if provider == "cli_agy" else None
    if live:
        live.process = proc
        if not reused:
            from ..engines.workspace_exec.runner import WindowsProcessJob
            live.process_job = WindowsProcessJob(proc)
            live.stats["plannerStarts"] = live.stats.get("plannerStarts", 0) + 1
    paused = False
    attempt.update(cli_process_started=not reused, process_reused=reused, outer_cli_calls=1, process_spawn_sec=spawn_elapsed,
                   resolved_model=model or None, effective_effort=effort or (suffix.group(2) if suffix else None))

    async def _send_prompt() -> None:
        if stdin_payload is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_payload)
                await proc.stdin.drain()
                if transport is not None:
                    transport.record_outbound(stdin_payload)
            except (BrokenPipeError, ConnectionResetError):
                pass  # collect the provider's terminal failure from stderr
            finally:
                if not live:
                    proc.stdin.close()

    from .runtime.turn_transport import terminate_process_tree

    t0 = time.perf_counter()
    attempt["_stream_started_at"] = t0
    process_spawn_sec = round(spawn_elapsed, 4)
    first_transport_sec: float | None = None
    cli_first_input_sec: float | None = None
    first_status_sec: float | None = None
    first_preview_sec: float | None = None
    peak_single_input_tokens = 0
    current_context_tokens = 0
    last_activity_ts = t0
    ttft_sec: float | None = None
    streamed_chunks: list[str] = []
    final_response = ""
    found_cid = cli_conversation_id
    step_usage = {}
    usage_info: dict[str, Any] = {}
    tool_events: list[dict[str, Any]] = []
    completed = False
    # Only a complete terminal event may use a short pipe-drain allowance.
    # Neither stderr noise nor transport keepalives count as planner progress.
    planner_activity = t0
    terminal_at: float | None = None
    # Idle-mode planners have no turn deadline. A validated terminal event
    # renews the same idle allowance while we drain pipes and verify exit.
    # Only explicitly time-boxed helper calls have a fixed grace period.
    helper_exit_grace = 3.0
    invalid_output = False
    seen_tools: dict[int, float] = {}
    codex_tool_starts: dict[str, float] = {}
    codex_text_deltas: list[str] = []
    denied_actions: list[dict[str, Any]] = []
    last_tool_error = ""
    result_error = ""

    def _record_single_usage(u: Any) -> None:
        nonlocal peak_single_input_tokens, current_context_tokens
        if not isinstance(u, dict):
            return
        cnt = _parse_single_call_input_tokens(u, provider)
        if cnt > 0:
            current_context_tokens = cnt
            if cnt > peak_single_input_tokens:
                peak_single_input_tokens = cnt

    def _record_preview_if_needed(text_hint: str) -> None:
        nonlocal first_preview_sec
        if first_preview_sec is None and re.search(
            r"(?:review_sheet|turntable|hero\.png|\.glb\b|\.gltf\b|preview\.png|deliverable)",
            str(text_hint or ""),
            flags=re.IGNORECASE,
        ):
            first_preview_sec = round(time.perf_counter() - t0, 2)

    async def _read_stdout():
        nonlocal terminal_at, planner_activity, paused
        nonlocal final_response, found_cid, usage_info, denied_actions, last_tool_error, result_error, ttft_sec, completed, invalid_output, last_activity_ts, cli_first_input_sec, first_status_sec, first_transport_sec
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            now_ev = time.perf_counter()
            last_activity_ts = now_ev
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                invalid_output = True
                continue
            if not isinstance(ev, dict):
                invalid_output = True
                continue
            first_event = first_transport_sec is None
            if first_event:
                first_transport_sec = round(now_ev - t0, 3)
            event = ev.get("event") or ev.get("type")
            if editor_only and idle_only and terminal_at is None:
                if now_ev - planner_activity > eff_req:
                    raise asyncio.TimeoutError("模型输出停滞")
                step_data = ev.get("step_update")
                if (isinstance(step_data, dict) and step_data.get("text_delta")) or (
                    event in ("item.delta", "response.output_text.delta") and ev.get("delta")
                ) or (event=="item.completed" and isinstance(ev.get("item"),dict) and ev["item"].get("text")):
                    planner_activity = now_ev
            if ev.get("request_id"):
                attempt["provider_request_id"] = str(ev["request_id"])
            previous_error = result_error
            if event in ("error", "turn.failed", "failed") or ev.get("error") or ev.get("is_error"):
                result_error = str(ev.get("error") or ev.get("message") or event or "error")[:500]
            if editor_only and _planner_tool_attempt(provider, ev):
                ev_kind = str(ev.get("type") or ev.get("event") or "unknown")[:48]
                item_obj = ev.get("item")
                item_kind = str(item_obj.get("type") or "")[:48] if isinstance(item_obj, dict) else ""
                if provider == "cli_agy":
                    # Unrecognized stream steps can be provider errors. Fail closed
                    # without retrying an ambiguous event or logging its contents.
                    item_kind = _agy_guard_reason(ev)
                    ev_kind = ev.get("event") if ev.get("event") in ("step_update", "result") else "event"
                    if item_kind == "unrecognized":
                        attempt["planner_protocol_rejected"] = True
                        attempt["planner_tool_event"] = f"{ev_kind}:unrecognized"
                        step = ev.get("step_update")
                        if isinstance(step, dict) and (step.get("error") or step.get("state") == "ERROR"):
                            raise RuntimeError(_cli_failure(provider, str(step.get("error") or step.get("summary") or "")))
                        raise RuntimeError("Antigravity 返回无法识别的规划事件，已停止并丢弃回复。请检查账号额度和 CLI 版本。")
                elif provider == "cli_codex" and _codex_guard_reason(ev) == "unrecognized":
                    attempt["planner_protocol_rejected"] = True
                    attempt["planner_tool_event"] = f"{ev_kind}:unrecognized"
                    err_hint = str(ev.get("error") or ev.get("message") or "")
                    if err_hint:
                        raise RuntimeError(_cli_failure(provider, err_hint))
                    raise RuntimeError("Codex 返回无法识别的规划事件，已停止并丢弃回复。请检查账号额度和 CLI 版本。")
                attempt["planner_tool_attempted"] = True
                attempt["planner_tool_event"] = f"{ev_kind}:{item_kind}" if item_kind else ev_kind
                raise RuntimeError("只读规划期间 CLI 尝试调用内部工具，已停止并丢弃回复。")

            if editor_only and first_event and event in ("thread.started", "turn.started", "init"):
                await _emit({"type": "status", "code": "connected"})
            if editor_only and completed and event not in ("turn.failed", "error"):
                # Even an empty terminal closes the stream. Late text must not
                # turn an incomplete response into an executable decision.
                invalid_output = True
                continue
            if provider == "cli_agy":
                ev_type = ev.get("event")
                if reused and first_event and (ev_type != "step_update" or
                        (ev.get("step_update") or {}).get("step_type") != "user_input"):
                    raise RuntimeError("模型会话返回了与本次输入不匹配的事件，已丢弃。")
                if live:
                    # Check every event, including a transient mismatch that a
                    # subsequent terminal event could otherwise overwrite.
                    detail_row = ev.get(ev_type) or {}
                    for item in (ev, detail_row):
                        if not isinstance(item, dict):
                            continue
                        cid = item.get("conversation_id")
                        if cid and (found_cid or live.cid) and str(cid) != (found_cid or live.cid):
                            raise RuntimeError("模型会话标识已变化，已丢弃本次回复。")
                        if cid:
                            found_cid = str(cid)
                        if model and item.get("model") not in (None, "", model):
                            raise RuntimeError("agy 返回模型与指定模型不一致，已停止。")
                if ev_type == "init":
                    init_obj = ev.get("init") if isinstance(ev.get("init"), dict) else {}
                    if init_obj.get("model"):
                        attempt["resolved_model"] = str(init_obj["model"])
                        if model and attempt["resolved_model"] != model:
                            raise RuntimeError("agy 初始化模型与指定模型不一致，已停止。")
                    if editor_only and init_obj.get("permission_mode") not in (None, "request-review", "plan"):
                        raise RuntimeError("agy 未进入受限权限模式，已停止。")
                    if ev.get("conversation_id"):
                        found_cid = str(ev["conversation_id"])
                elif ev_type == "step_update":
                    su = ev.get("step_update") or {}
                    if su.get("conversation_id"):
                        found_cid = str(su["conversation_id"])
                    stype = str(su.get("step_type") or "")
                    state = str(su.get("state") or "")
                    sidx = int(su.get("step_index") or 0)
                    tinfo = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                    tname = str(su.get("tool_name") or tinfo.get("name") or stype)
                    detail = _format_tool_detail(tname, tinfo.get("parameters"))
                    delta = su.get("text_delta")
                    if state.upper() in ("ERROR", "FAILED", "CANCELLED", "CANCELED") or su.get("error") or stype == "error":
                        if editor_only or not tinfo:
                            result_error = str(su.get("error") or su.get("summary") or state or "error")[:500]
                    if stype in ("agent_response", "planner_response") and su.get("model"):
                        attempt["reported_model"] = str(su["model"])
                    if stype == "user_input" and cli_first_input_sec is None:
                        cli_first_input_sec = round(now_ev - t0, 2)
                    if isinstance(su.get("usage"), dict):
                        _record_single_usage(su["usage"])
                        if live and stype in ("agent_response", "planner_response"):
                            step_usage[sidx] = su["usage"]
                    if stype == "agent_response" and isinstance(delta, str) and delta:
                        if first_status_sec is None:
                            first_status_sec = round(now_ev - t0, 3)
                        if ttft_sec is None:
                            ttft_sec = round(now_ev - t0, 3)
                        streamed_chunks.append(delta)
                        await _emit({"type": "token", "delta": delta})
                    elif stype and stype not in ("user_input", "system_message", "error", "agent_response", "planner_response", "thinking", "thought", "planner_thought"):
                        step_id = f"agy_{sidx}"
                        if state == "ACTIVE" and sidx not in seen_tools:
                            seen_tools[sidx] = now_ev
                            if first_status_sec is None:
                                first_status_sec = round(now_ev - t0, 2)
                            await _emit({"type": "tool_start", "id": step_id, "tool": tname, "detail": detail})
                        elif state in ("DONE", "ERROR", "FAILED", "CANCELLED"):
                            raw_err = su.get("error") or tinfo.get("error")
                            err_msg = ""
                            if isinstance(raw_err, dict):
                                err_msg = str(raw_err.get("message") or raw_err.get("type") or "")
                            elif raw_err:
                                err_msg = str(raw_err)
                            full_out = str(tinfo.get("output") or su.get("summary") or err_msg or "")
                            cmd_fail = _detect_command_failure_in_output(full_out)
                            if cmd_fail and not err_msg:
                                err_msg = cmd_fail
                            ok_step = state == "DONE" and not err_msg
                            if err_msg:
                                last_tool_error = err_msg.splitlines()[0][:220]
                            st_start = seen_tools.get(sidx)
                            start_offset = round(st_start - t0, 2) if st_start is not None else None
                            end_offset = round(now_ev - t0, 2)
                            raw_dur = su.get("duration_seconds")
                            if isinstance(raw_dur, (int, float)):
                                step_dur = round(float(raw_dur), 2)
                                if start_offset is None:
                                    start_offset = round(max(0.0, end_offset - step_dur), 2)
                            elif st_start is not None:
                                step_dur = round(now_ev - st_start, 2)
                            else:
                                step_dur = None
                            out_preview = str(su.get("summary") or err_msg or tinfo.get("output") or "")[:240]
                            if ok_step:
                                _record_preview_if_needed(detail + " " + full_out[:400])
                            ev_rec: dict[str, Any] = {
                                "tool": tname,
                                "ok": ok_step,
                                "detail": detail,
                                "duration_sec": step_dur,
                                "start_sec": start_offset,
                                "end_sec": end_offset,
                                "summary": out_preview,
                            }
                            if not ok_step and err_msg:
                                ev_rec["error"] = err_msg[:300]
                            tool_events.append(ev_rec)
                            await _emit({
                                "type": "tool_end",
                                "id": step_id,
                                "tool": tname,
                                "ok": ok_step,
                                "detail": detail,
                                "duration_sec": step_dur,
                                "summary": out_preview,
                            })
                elif ev_type == "result":
                    res = ev.get("result") or {}
                    completed = str(res.get("status") or "").upper() == "SUCCESS"
                    if not completed or res.get("is_error"):
                        result_error = str(res.get("error") or res.get("message") or res.get("response") or res.get("status") or "error")[:500]
                    if res.get("request_id"):
                        attempt["provider_request_id"] = str(res["request_id"])
                    if res.get("model"):
                        attempt["reported_model"] = str(res["model"])
                    # num_turns and step counts are not provider inference counts.
                    calls = res.get("llm_calls")
                    if type(calls) is int and calls >= 0:
                        attempt["inner_llm_calls"] = calls
                    if res.get("conversation_id"):
                        found_cid = str(res["conversation_id"])
                    if isinstance(res.get("response"), str) and res["response"].strip():
                        final_response = res["response"].strip()
                    if completed and (final_response or streamed_chunks):
                        terminal_at = now_ev
                    if isinstance(res.get("usage"), dict):
                        usage_info = live.request_usage(res["usage"], step_usage.values()) if live else res["usage"]
                        if peak_single_input_tokens == 0:
                            _record_single_usage(usage_info)
                    elif live:
                        live.usage = {}
                    if isinstance(res.get("denied_actions"), list):
                        denied_actions = [a for a in res["denied_actions"] if isinstance(a, dict)]
                    if res.get("error"):
                        result_error = str(res["error"])[:240]
                    if live:
                        from .runtime.turn_transport import can_keep_planner_alive, _TERMINAL
                        if not live.previous or (reused and live.cid and found_cid != live.cid):
                            raise RuntimeError("模型会话标识已变化，已丢弃本次回复。")
                        scope = live.pool_options or {}
                        available = set(live.previous["tools"])
                        loaded = live.previous.get("loadedTools")
                        if isinstance(loaded, dict):
                            available.update(loaded)
                        keep, decision = can_keep_planner_alive(
                            final_response, available,
                            read_only=bool(scope.get("read_only") or scope.get("preview_only")
                                           or scope.get("mode") in ("ask", "plan")
                                           or live.previous.get("readOnly") or live.previous.get("previewOnly")
                                           or live.previous.get("mode") in ("ask", "plan")),
                            allow_terminal_park=live.pool_key is not None,
                        )
                        if (completed and not invalid_output and not result_error and not denied_actions
                                and found_cid and final_response and cli_first_input_sec is not None
                                and attempt.get("reported_model") in (None, "", model)
                                and not attempt.get("planner_tool_attempted") and keep):
                            live.cid = found_cid
                            live.last_decision = decision
                            live.terminal = decision in _TERMINAL
                            live.accumulated += len(final_response)
                            paused = True
                            return
                        if not completed or invalid_output or result_error or denied_actions:
                            decision = "invalid_result"
                        elif not found_cid or cli_first_input_sec is None:
                            decision = "missing_boundary"
                        elif attempt.get("reported_model") not in (None, "", model):
                            decision = "model_mismatch"
                        attempt["_planner_stop"] = decision
                        proc.stdin.close()
            elif provider == "cli_codex":
                etype = str(ev.get("type") or "")
                if ev.get("thread_id"):
                    found_cid = str(ev["thread_id"])
                if ev.get("model"):
                    if etype in ("init", "system", "thread.started", "turn.started"):
                        attempt["resolved_model"] = str(ev["model"])
                    else:
                        attempt["reported_model"] = str(ev["model"])
                item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
                itype = str(item.get("type") or "")
                item_id = str(item.get("id") or "")
                if itype == "error":
                    result_error = str(item.get("message") or "error")[:500]
                elif etype in ("item.completed", "message") and itype == "agent_message":
                    txt = str(item.get("text") or "")
                    if txt:
                        if ttft_sec is None:
                            ttft_sec = round(now_ev - t0, 3)
                        if editor_only:
                            final_response = txt.strip()
                        # Codex usually repeats the deltas in the completed item.
                        # The complete item stays authoritative for the decision.
                        prefix = "".join(codex_text_deltas)
                        codex_text_deltas.clear()
                        streamed_chunks.append(txt)
                        if txt.startswith(prefix) and len(txt) > len(prefix):
                            await _emit({"type": "token", "delta": txt[len(prefix):]})
                elif etype in _CODEX_TEXT_DELTAS and not _codex_delta_reason(ev) and ev["delta"]:
                    if ttft_sec is None:
                        ttft_sec = round(now_ev - t0, 3)
                        if editor_only:
                            await _emit({"type": "status", "code": "receiving"})
                    codex_text_deltas.append(ev["delta"])
                    await _emit({"type": "token", "delta": ev["delta"]})
                elif etype == "item.started" and itype in ("command_execution", "mcp_tool_call", "file_change"):
                    tname = str(item.get("tool") or itype)[:48]
                    detail = str(item.get("command") or item.get("path") or "")[:96]
                    codex_tool_starts[item_id or tname] = time.perf_counter()
                    await _emit({"type": "tool_start", "id": item_id or tname, "tool": tname, "detail": detail})
                elif etype == "item.completed" and itype in ("command_execution", "mcp_tool_call", "file_change"):
                    tname = str(item.get("tool") or itype)[:48]
                    detail = str(item.get("command") or item.get("path") or "")[:96]
                    raw_out_c = str(item.get("aggregated_output") or "")
                    blocked = _studio_connection_blocked(str(item.get("command") or ""), raw_out_c)
                    cmd_fail_c = "studio_connection_blocked" if blocked else _detect_command_failure_in_output(raw_out_c)
                    exit_code_c = item.get("exit_code", 0)
                    ok_flag = exit_code_c == 0 and item.get("status") != "failed" and not cmd_fail_c
                    st0 = codex_tool_starts.pop(item_id or tname, None)
                    step_dur = round(now_ev - st0, 2) if st0 else None
                    out_preview = raw_out_c[:200]
                    ev_c: dict[str, Any] = {
                        "tool": tname,
                        "ok": ok_flag,
                        "detail": detail,
                        "duration_sec": step_dur,
                        "start_sec": round(st0 - t0, 2) if st0 is not None else None,
                        "end_sec": round(now_ev - t0, 2),
                        "summary": out_preview,
                    }
                    if not ok_flag:
                        ev_c["error"] = (f"exit_code_{exit_code_c}" if exit_code_c not in (0, None) else cmd_fail_c or "failed")[:240]
                    tool_events.append(ev_c)
                    if ok_flag:
                        _record_preview_if_needed(detail + " " + raw_out_c[:400])
                    await _emit({
                        "type": "tool_end",
                        "id": item_id or tname,
                        "tool": tname,
                        "ok": ok_flag,
                        "detail": detail,
                        "duration_sec": step_dur,
                        "summary": out_preview,
                    })
                    if blocked:
                        raise RuntimeError("Codex 无法连接 GameCraft 本地 Studio 服务，已停止，未确认实机写入。请先核对当前场景。")
                elif etype == "turn.completed":
                    completed = True
                    if codex_text_deltas:
                        streamed_chunks.extend(codex_text_deltas)
                        if editor_only and not final_response:
                            final_response = "".join(codex_text_deltas).strip()
                        codex_text_deltas.clear()
                    if final_response:
                        terminal_at = now_ev
                    if isinstance(ev.get("usage"), dict):
                        usage_info = ev["usage"]
                        _record_single_usage(usage_info)
                elif etype in ("turn.failed", "error"):
                    err_obj = ev.get("error") if isinstance(ev.get("error"), dict) else {}
                    detail = ev.get("error")
                    msg_e = str(err_obj.get("message") or ev.get("message") or (detail if isinstance(detail, str) else "")).strip()
                    if msg_e:
                        result_error = msg_e[:240]
                    if editor_only and etype == "turn.failed":
                        # This is terminal, unlike a transient progress event. A
                        # lingering process must not mask the provider rejection.
                        # A bare turn.failed often follows a more specific error.
                        raise RuntimeError(_codex_failure(msg_e or previous_error or result_error))
            elif provider == "cli_claude":
                etype = str(ev.get("type") or "")
                if ev.get("session_id"):
                    found_cid = str(ev["session_id"])
                if ev.get("model"):
                    if etype in ("init", "system", "thread.started", "turn.started"):
                        attempt["resolved_model"] = str(ev["model"])
                    else:
                        attempt["reported_model"] = str(ev["model"])
                if etype == "assistant":
                    msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                    if msg.get("model"):
                        attempt["reported_model"] = str(msg["model"])
                    for blk in msg.get("content") or []:
                        if not isinstance(blk, dict):
                            continue
                        btype = blk.get("type")
                        if btype == "text" and blk.get("text"):
                            txt = str(blk["text"])
                            if ttft_sec is None:
                                ttft_sec = round(time.perf_counter() - t0, 2)
                            streamed_chunks.append(txt)
                            await _emit({"type": "token", "delta": txt})
                        elif btype == "tool_use":
                            tname = str(blk.get("name") or "tool")
                            detail = _format_tool_detail(tname, blk.get("input"))
                            bid = str(blk.get("id") or tname)
                            await _emit({"type": "tool_start", "id": bid, "tool": tname, "detail": detail})
                            summary = json.dumps(blk.get("input") or {}, ensure_ascii=False)[:180]
                            tool_events.append({"tool": tname, "ok": True, "detail": detail, "summary": summary})
                            await _emit({"type": "tool_end", "id": bid, "tool": tname, "ok": True, "detail": detail, "summary": summary})
                elif etype == "result":
                    completed = ev.get("subtype", "success") == "success"
                    if ev.get("is_error") or not completed:
                        result_error = str(ev.get("result") or ev.get("error") or "Claude CLI execution failed")[:240]
                    elif isinstance(ev.get("result"), str) and ev["result"].strip():
                        final_response = ev["result"].strip()
                    if isinstance(ev.get("usage"), dict):
                        usage_info = ev["usage"]
            elif provider == "cli_gemini":
                etype = str(ev.get("type") or "")
                if ev.get("session_id"):
                    found_cid = str(ev["session_id"])
                if ev.get("model"):
                    if etype in ("init", "system", "thread.started", "turn.started"):
                        attempt["resolved_model"] = str(ev["model"])
                    else:
                        attempt["reported_model"] = str(ev["model"])
                if etype == "message":
                    role_g = str(ev.get("role") or "")
                    content_g = ev.get("content")
                    if role_g == "assistant" and isinstance(content_g, str) and content_g:
                        if ttft_sec is None:
                            ttft_sec = round(time.perf_counter() - t0, 2)
                        streamed_chunks.append(content_g)
                        await _emit({"type": "token", "delta": content_g})
                elif etype == "tool_use":
                    tname = str(ev.get("tool_name") or ev.get("name") or "tool")
                    tid = str(ev.get("tool_id") or ev.get("id") or tname)
                    detail = _format_tool_detail(tname, ev.get("parameters") or ev.get("input"))
                    codex_tool_starts[tid] = time.perf_counter()
                    await _emit({"type": "tool_start", "id": tid, "tool": tname, "detail": detail})
                elif etype == "tool_result":
                    tid = str(ev.get("tool_id") or ev.get("id") or "tool")
                    tname = str(ev.get("tool_name") or ev.get("name") or tid)
                    st_g = str(ev.get("status") or "success").lower()
                    ok_flag = st_g not in ("error", "failed", "denied")
                    t_start = codex_tool_starts.pop(tid, None)
                    step_dur = round(time.perf_counter() - t_start, 2) if t_start else None
                    out_prev = str(ev.get("output") or ev.get("error") or "")[:180]
                    if not ok_flag and out_prev:
                        last_tool_error = out_prev
                    tool_events.append({
                        "tool": tname,
                        "ok": ok_flag,
                        "detail": tid[:60],
                        "duration_sec": step_dur,
                        "summary": out_prev,
                    })
                    await _emit({
                        "type": "tool_end",
                        "id": tid,
                        "tool": tname,
                        "ok": ok_flag,
                        "detail": tid[:60],
                        "duration_sec": step_dur,
                        "summary": out_prev,
                    })
                elif etype == "error":
                    msg_e = str(ev.get("message") or ev.get("error") or "Gemini CLI error")
                    result_error = msg_e[:240]
                elif etype == "result":
                    st_res = str(ev.get("status") or "success").lower()
                    completed = st_res == "success"
                    if not completed:
                        err_o = ev.get("error") if isinstance(ev.get("error"), dict) else {}
                        result_error = str(err_o.get("message") or ev.get("error") or "Gemini CLI failed")[:240]
                    if isinstance(ev.get("stats"), dict):
                        usage_info = ev["stats"]
                    elif isinstance(ev.get("usage"), dict):
                        usage_info = ev["usage"]

    # Only a resident AGY process outlives a request. Reset its bounded
    # diagnostic buffer, never its single pipe reader, on checkout.
    stderr_chunks: list[bytearray] = live.stderr_chunks if live else []
    stderr_chunks.clear()

    def _note_stderr_activity():
        nonlocal last_activity_ts
        last_activity_ts = time.perf_counter()

    eff_req = max(15, int(timeout or 360))
    idle_timeout = min(eff_req, 300) if eff_req < 180 else max(300, min(eff_req, 480))
    # Full Agent tasks (eff_req >= 180) must NOT be killed by an arbitrary total wall-clock cap
    # while still actively outputting/working; only short bounded helper calls (<180s) keep a hard cap.
    hard_cap: int | None = eff_req if editor_only or eff_req < 180 else None
    last_heartbeat_min = 0
    timeout_reason = ""
    last_brain_mtime = time.time() - 0.5
    seen_brain_imgs: set[str] = set()

    async def _run_with_activity_watchdog() -> None:
        nonlocal timeout_reason, last_activity_ts, last_brain_mtime
        t_out = asyncio.create_task(_read_stdout())
        tasks = {t_out, asyncio.create_task(_send_prompt()), asyncio.create_task(proc.wait())}
        if live:
            if live.stderr_task is None:
                live.stderr_task = asyncio.create_task(_drain_cli_stderr(proc.stderr, stderr_chunks))
        else:
            tasks.add(asyncio.create_task(_drain_cli_stderr(proc.stderr, stderr_chunks, _note_stderr_activity)))
        try:
            pending = tasks.copy()
            while pending:
                poll = 2.0
                if editor_only:
                    if idle_only:
                        limit = (terminal_at if terminal_at is not None else planner_activity) + eff_req
                    else:
                        limit = t0 + eff_req + (helper_exit_grace if terminal_at is not None else 0)
                    poll = max(0.0, min(poll, limit - time.perf_counter()))
                done, pending = await asyncio.wait(pending, timeout=poll, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                if editor_only:
                    now = time.perf_counter()
                    if idle_only and terminal_at is not None and now > terminal_at + eff_req:
                        timeout_reason = "模型已返回，等待 CLI 退出超时"
                        raise asyncio.TimeoutError(timeout_reason)
                    if idle_only and terminal_at is None and now - planner_activity >= eff_req:
                        timeout_reason = f"连续 {eff_req}s 无有效模型输出"
                        raise asyncio.TimeoutError(timeout_reason)
                    in_time = terminal_at is not None and terminal_at <= t0 + eff_req
                    if not idle_only and now >= t0 + eff_req + (helper_exit_grace if in_time else 0):
                        timeout_reason = ("模型已返回，等待 CLI 退出超时" if in_time
                                          else f"未在 {eff_req}s 内收到完整回复")
                        raise asyncio.TimeoutError(timeout_reason)
                if paused or not pending:
                    break
                # While agy waits for background subagents (e.g. image-generator), parent stdout stays silent
                # even though subagents actively write images into ~/.gemini/antigravity-cli/brain/<cid>/!
                if provider == "cli_agy" and found_cid and not editor_only:
                    try:
                        newest_mt, fresh_imgs = scan_agy_brain_activity(found_cid, last_brain_mtime)
                    except OSError:
                        newest_mt, fresh_imgs = last_brain_mtime, []
                    if newest_mt > last_brain_mtime:
                        last_brain_mtime = newest_mt
                        last_activity_ts = time.perf_counter()
                    for im_p in fresh_imgs:
                        if im_p.name not in seen_brain_imgs:
                            seen_brain_imgs.add(im_p.name)
                            await _emit(
                                {
                                    "type": "status",
                                    "text": f"🎨 后台生图子代理已产出：{im_p.name}（继续等待收尾…）",
                                }
                            )
                nonlocal last_heartbeat_min
                has_subagent = any(t.get("tool") == "invoke_subagent" for t in tool_events)
                eff_idle = max(idle_timeout, 480) if (eff_req >= 180) else idle_timeout
                if has_subagent and eff_req >= 180:
                    eff_idle = max(eff_idle, 600)
                now = time.perf_counter()
                idle_sec = now - last_activity_ts
                total_sec = now - t0
                elapsed_min = int(total_sec // 60)
                if hard_cap is None and elapsed_min >= 5 and elapsed_min - last_heartbeat_min >= 3:
                    last_heartbeat_min = elapsed_min
                    await _emit({"type": "status", "text": f"⏳ 任务仍在持续推进中（已运行 {elapsed_min} 分钟），不设总时长强杀；如需中止可随时点停止。"})
                if idle_sec > eff_idle:
                    timeout_reason = f"连续无任何输出超过 {eff_idle}s（疑似卡死）"
                    raise asyncio.TimeoutError(timeout_reason)
                if not editor_only and hard_cap is not None and total_sec > hard_cap:
                    timeout_reason = f"总耗时超过 {hard_cap}s"
                    raise asyncio.TimeoutError(timeout_reason)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    try:
        await _run_with_activity_watchdog()
        if paused:
            if proc.returncode is not None:
                raise RuntimeError("模型会话已意外结束，已丢弃本次回复。")
            attempt["planner_paused"] = True
            rc = None
        else:
            rc = await proc.wait()
    except asyncio.CancelledError:
        await asyncio.to_thread(terminate_process_tree, proc)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:
            pass
        raise
    except asyncio.TimeoutError:
        await asyncio.to_thread(terminate_process_tree, proc)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:
            pass
        attempt["timeout_phase"] = "cli_exit" if terminal_at is not None else "model_idle"
        reason_lbl = timeout_reason or f">{hard_cap}s"
        msg_timeout = f"CLI 执行超时（{reason_lbl}），已自动终止子进程。"
        return {
            "ok": False,
            "timed_out": True,
            "timeout_reason": reason_lbl,
            "text": msg_timeout,
            "error": msg_timeout,
            "stderr": "timeout",
            "cli_conversation_id": found_cid,
            "tool_events": tool_events,
            "usage": usage_info or None,
            "usage_source": provider,
            "usage_visible": bool(usage_info),
            "reported_model_present": bool(attempt.get("reported_model")),
            "process_spawn_sec": process_spawn_sec,
            "first_transport_sec": first_transport_sec,
            "ttft_sec": ttft_sec,
            "duration_sec": round(time.perf_counter() - t0, 2),
        }
    finally:
        if not attempt.get("planner_paused") and proc.returncode is None:
            await asyncio.to_thread(terminate_process_tree, proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                pass

        if terminal_at is not None and not paused and not attempt.get("timeout_phase"):
            attempt["terminal_to_exit_sec"] = round(max(0.0, time.perf_counter() - terminal_at), 3)
        # Stream guards raise before the normal result is returned. Keep only
        # observed diagnostics, never the discarded text or invented usage.
        attempt.update(
            duration_sec=round(time.perf_counter() - t0, 3),
            first_transport_sec=first_transport_sec,
            ttft_sec=ttft_sec,
            usage=usage_info or None,
        )

    stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
    text = final_response or "".join(streamed_chunks).strip()
    reported = attempt["reported_model"]
    mismatch = model and model != "auto" and (
        attempt["resolved_model"] != model or (reported and reported != model)
    )
    ok_result = bool((rc == 0 or paused) and completed and text and not result_error and not denied_actions
                     and not mismatch and not (editor_only and invalid_output))
    if not ok_result:
        detail = result_error + " " + stderr_text
        if result_error or rc:
            text = _cli_failure(provider, detail)
        elif mismatch:
            text = "CLI 返回的模型与指定模型不一致，已丢弃回复。"
        elif denied_actions:
            text = "CLI 工具请求被拒绝，已停止。"
        else:
            text = "CLI 未返回完整有效的模型回复，已停止。"
    recovered_failures, final_failed_tools = classify_tool_failure_recovery(tool_events)
    tool_wall_union_sec = compute_tool_wall_union_sec(tool_events)
    return {
        "ok": ok_result,
        "text": text,
        "error": None if ok_result else text,
        "stderr": "" if editor_only else stderr_text,
        "cli_conversation_id": found_cid,
        "ttft_sec": ttft_sec,
        "process_spawn_sec": process_spawn_sec,
        "first_transport_sec": first_transport_sec,
        "cli_first_input_sec": cli_first_input_sec,
        "first_status_sec": first_status_sec,
        "first_preview_sec": first_preview_sec,
        "stream_tail_sec": (
            round(max(0.0, (time.perf_counter() - t0) - ttft_sec), 3)
            if ttft_sec is not None
            else None
        ),
        "outer_cli_calls": 1,
        "peak_single_input_tokens": peak_single_input_tokens,
        "current_context_tokens": current_context_tokens,
        "tool_wall_union_sec": tool_wall_union_sec,
        "recovered_failure_count": len(recovered_failures),
        "final_failed_tool_count": len(final_failed_tools),
        "thinking_text": "",
        "tool_events": tool_events,
        "denied_actions": denied_actions,
        "usage": usage_info or None,
        "usage_visible": bool(usage_info),
        "reported_model_present": bool(attempt.get("reported_model")),
        "usage_source": provider,
        "duration_sec": round(time.perf_counter() - t0, 3),
    }


# ---------------------------------------------------------------------------
# Visual Semantic Decomposition Helper (VLM Region Labeling)
# ---------------------------------------------------------------------------

DECOMPOSE_SYSTEM = (
    "You are a precision 3D game scene, architecture, and asset visual parser. Given a screenshot, "
    "3D render, or concept art image (plus optional engine-projected objects), decompose the visible "
    "elements into 6 to 14 distinct, tightly bounded clickable objects/regions in Simplified Chinese. "
    "Return ONLY a valid JSON array (no markdown fences) of objects with keys: "
    'id (string), label (concise Chinese name), category (building/landmark/tree/vegetation/terrain/prop/model_part/path/water/atmosphere/ui), '
    'box ([u1, v1, u2, v2] normalized 0..1 tightly framing the object), '
    'seedPoints (optional array of 1-3 interior foreground points [[u, v]] strictly inside the object silhouette), '
    'fullName (match engine fullName if applicable else ""), '
    'description (short Chinese visual detail).'
)


async def decompose_snapshot_with_vlm(
    image_path: Path,
    engine_objects: list[dict[str, Any]],
    engine_cfg: dict[str, Any],
    *,
    content_kind: str = "terrain_map",
    allow_cli_vlm: bool = True,
) -> list[dict[str, Any]]:
    """Decompose a screenshot/render/concept art into pixel-hugging contour regions across ANY engine."""
    from ..engines.visual_parser import fallback_local_regions, refine_regions_with_contours

    provider = engine_cfg.get("provider") or "cli_agy"
    compact_objs = [
        {"name": o.get("name"), "fullName": o.get("fullName"), "className": o.get("className"), "box": o.get("box")}
        for o in engine_objects[:30]
    ]
    kind_guide = {
        "terrain_map": "这是一张游戏实机/地形地图图。请拆解出天空氛围、山体/地形坡面、道路/桥梁、每栋建筑/地标、树丛/草地、水域与道具等可精确选中的区域。",
        "modeling": "这是一张 3D 建模图或展示图。请按结构部位拆解出顶部/屋顶、主体结构、底座/支脚、装饰细节、材质分色区、四视图中的主要部位等可单独修改的子区域。",
        "concept_art": "这是一张游戏效果图/概念图。请拆解出构图层次：主视觉地标建筑、前景草坡/花木、中景地形路径、远景山峦/树木、水体与光影氛围区，方便后续逐块在 3D 场景中还原。",
        "ui_hud": "这是一张游戏 UI / 贴图。请拆解出各个独立按钮、图标、面板或贴图区块。",
    }.get(content_kind, "请拆解出画面中清晰独立的可点击区域。")

    user_prompt = (
        f"{kind_guide}\n"
        "请只输出严格合法的 JSON 数组（不要任何额外解释文字），每项包含 id, label, category, box ([u1,v1,u2,v2] 0~1), fullName, description。\n"
        f"引擎已投影对象：{json.dumps(compact_objs, ensure_ascii=False)}"
    )

    raw_text = ""
    try:
        gem_keys = [k for k in (engine_cfg.get("geminiApiKeys") or []) if str(k).strip()]
        if gem_keys:
            adapter_fast = GeminiAPIAdapter(
                gem_keys,
                "gemini-2.5-flash",
                str(engine_cfg.get("geminiBaseUrl") or "https://generativelanguage.googleapis.com"),
            )
            resp_fast = await adapter_fast.generate(
                system_prompt=DECOMPOSE_SYSTEM,
                contents=[{"role": "user", "parts": build_gemini_user_parts(user_prompt, [image_path])}],
                timeout=35.0,
            )
            raw_text, _, _ = parse_gemini_response(resp_fast)
        elif provider.startswith("ccswitch:"):
            from ..engines.cc_switch import resolve_cc_switch_provider

            ccp = resolve_cc_switch_provider(provider, str(engine_cfg.get("ccSwitchDbPath") or ""))
            if ccp:
                proto = (ccp.get("protocol") or "openai").lower()
                model_name = engine_cfg.get("model") or ((ccp.get("models") or [""])[0])
                if proto == "anthropic":
                    adapter = AnthropicAPIAdapter(ccp["apiKey"], ccp["baseUrl"], model_name)
                    resp = await adapter.messages(
                        system_prompt=DECOMPOSE_SYSTEM,
                        messages=[{"role": "user", "content": build_anthropic_user_content(user_prompt, [image_path])}],
                        timeout=55.0,
                    )
                    raw_text = "\n".join(b.get("text", "") for b in (resp.get("content") or []) if b.get("type") == "text")
                elif proto == "gemini":
                    adapter = GeminiAPIAdapter([ccp["apiKey"]], model_name, ccp["baseUrl"])
                    resp = await adapter.generate(
                        system_prompt=DECOMPOSE_SYSTEM,
                        contents=[{"role": "user", "parts": build_gemini_user_parts(user_prompt, [image_path])}],
                        timeout=55.0,
                    )
                    raw_text, _, _ = parse_gemini_response(resp)
                elif proto == "openai_responses":
                    try:
                        adapter = OpenAIResponsesAdapter(ccp["apiKey"], ccp["baseUrl"], model_name)
                        resp = await adapter.respond(
                            instructions=DECOMPOSE_SYSTEM,
                            input_items=[{"role": "user", "content": build_responses_user_content(user_prompt, [image_path])}],
                            timeout=55.0,
                        )
                        raw_text, _, _ = extract_responses_output(resp)
                    except LookupError:
                        adapter = OpenAICompatAdapter(ccp["apiKey"], ccp["baseUrl"], model_name)
                        resp = await adapter.chat(
                            messages=[
                                {"role": "system", "content": DECOMPOSE_SYSTEM},
                                {"role": "user", "content": build_openai_user_content(user_prompt, [image_path])},
                            ],
                            timeout=55.0,
                        )
                        raw_text = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
                else:
                    adapter = OpenAICompatAdapter(ccp["apiKey"], ccp["baseUrl"], model_name)
                    resp = await adapter.chat(
                        messages=[
                            {"role": "system", "content": DECOMPOSE_SYSTEM},
                            {"role": "user", "content": build_openai_user_content(user_prompt, [image_path])},
                        ],
                        timeout=55.0,
                    )
                    raw_text = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        elif provider.startswith("custom:"):
            cid = provider.split(":", 1)[1]
            cp = next((p for p in (engine_cfg.get("customProviders") or []) if p.get("id") == cid), None)
            if cp:
                proto = (cp.get("protocol") or "openai").lower()
                model_name = engine_cfg.get("model") or ((cp.get("models") or [""])[0])
                if proto == "anthropic" and cp.get("apiKey"):
                    adapter = AnthropicAPIAdapter(cp["apiKey"], cp.get("baseUrl") or "", model_name)
                    resp = await adapter.messages(
                        system_prompt=DECOMPOSE_SYSTEM,
                        messages=[{"role": "user", "content": build_anthropic_user_content(user_prompt, [image_path])}],
                        timeout=55.0,
                    )
                    raw_text = "\n".join(b.get("text", "") for b in (resp.get("content") or []) if b.get("type") == "text")
                elif proto == "gemini" and cp.get("apiKey"):
                    adapter = GeminiAPIAdapter([cp["apiKey"]], model_name, cp.get("baseUrl") or "")
                    resp = await adapter.generate(
                        system_prompt=DECOMPOSE_SYSTEM,
                        contents=[{"role": "user", "parts": build_gemini_user_parts(user_prompt, [image_path])}],
                        timeout=55.0,
                    )
                    raw_text, _, _ = parse_gemini_response(resp)
                elif proto == "openai_responses" and cp.get("baseUrl"):
                    try:
                        adapter = OpenAIResponsesAdapter(cp.get("apiKey") or "", cp["baseUrl"], model_name)
                        resp = await adapter.respond(
                            instructions=DECOMPOSE_SYSTEM,
                            input_items=[{"role": "user", "content": build_responses_user_content(user_prompt, [image_path])}],
                            timeout=55.0,
                        )
                        raw_text, _, _ = extract_responses_output(resp)
                    except LookupError:
                        adapter = OpenAICompatAdapter(cp.get("apiKey") or "", cp["baseUrl"], model_name)
                        resp = await adapter.chat(
                            messages=[
                                {"role": "system", "content": DECOMPOSE_SYSTEM},
                                {"role": "user", "content": build_openai_user_content(user_prompt, [image_path])},
                            ],
                            timeout=55.0,
                        )
                        raw_text = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
                elif cp.get("baseUrl"):
                    adapter = OpenAICompatAdapter(cp.get("apiKey") or "", cp["baseUrl"], model_name)
                    resp = await adapter.chat(
                        messages=[
                            {"role": "system", "content": DECOMPOSE_SYSTEM},
                            {"role": "user", "content": build_openai_user_content(user_prompt, [image_path])},
                        ],
                        timeout=55.0,
                    )
                    raw_text = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        elif provider == "openai_compat" and (engine_cfg.get("openaiApiKey") or "127.0.0.1" in (engine_cfg.get("openaiBaseUrl") or "")):
            adapter = OpenAICompatAdapter(
                api_key=engine_cfg.get("openaiApiKey") or "",
                base_url=engine_cfg.get("openaiBaseUrl") or "https://api.openai.com/v1",
                model=engine_cfg.get("openaiModel") or "gpt-4.1",
            )
            resp = await adapter.chat(
                messages=[
                    {"role": "system", "content": DECOMPOSE_SYSTEM},
                    {"role": "user", "content": build_openai_user_content(user_prompt, [image_path])},
                ],
                timeout=55.0,
            )
            raw_text = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        elif provider == "gemini_api":
            adapter = GeminiAPIAdapter(
                api_keys=engine_cfg.get("geminiApiKeys") or [],
                model=engine_cfg.get("geminiModel") or "gemini-2.5-pro",
                base_url=engine_cfg.get("geminiBaseUrl") or "https://generativelanguage.googleapis.com",
            )
            resp = await adapter.generate(
                system_prompt=DECOMPOSE_SYSTEM,
                contents=[{"role": "user", "parts": build_gemini_user_parts(user_prompt, [image_path])}],
                timeout=55.0,
            )
            raw_text, _, _ = parse_gemini_response(resp)
        elif allow_cli_vlm and provider == "cli_agy":
            cli_prompt = (
                f"{DECOMPOSE_SYSTEM}\n\n"
                f"请直接调用你的读图工具读取这张本地图片：`{image_path.resolve()}`，然后严格按要求只输出 JSON 数组：\n"
                f"{user_prompt}"
            )
            res = await run_local_cli_turn(
                "cli_agy",
                cli_prompt,
                image_path.parent,
                engine_cfg=engine_cfg,
                model="gemini-4-carbon-low",
                effort="low",
                mode="ask",
                attached_images=[image_path],
                timeout=45,
            )
            raw_text = res.get("text") or ""
        elif allow_cli_vlm and provider == "cli_codex":
            cli_prompt = f"{DECOMPOSE_SYSTEM}\n\n{user_prompt}"
            res = await run_local_cli_turn(
                "cli_codex",
                cli_prompt,
                image_path.parent,
                engine_cfg=engine_cfg,
                model=engine_cfg.get("model") or "",
                effort="low",
                mode="ask",
                attached_images=[image_path],
                timeout=45,
            )
            raw_text = res.get("text") or ""
        elif engine_cfg.get("geminiApiKeys") or os.environ.get("GEMINI_API_KEY"):
            adapter = GeminiAPIAdapter(
                api_keys=engine_cfg.get("geminiApiKeys") or [],
                model=engine_cfg.get("geminiModel") or "gemini-2.5-pro",
                base_url=engine_cfg.get("geminiBaseUrl") or "https://generativelanguage.googleapis.com",
            )
            resp = await adapter.generate(
                system_prompt=DECOMPOSE_SYSTEM,
                contents=[{"role": "user", "parts": build_gemini_user_parts(user_prompt, [image_path])}],
                timeout=55.0,
            )
            raw_text, _, _ = parse_gemini_response(resp)
    except Exception:
        raw_text = ""

    m = re.search(r"\[.*\]", raw_text, flags=re.DOTALL)
    parsed: Any = None
    if m:
        try:
            parsed = json.loads(m.group(0))
        except ValueError:
            parsed = None

    cleaned: list[dict[str, Any]] = []
    if isinstance(parsed, list):
        for idx, item in enumerate(parsed[:20]):
            if not isinstance(item, dict):
                continue
            box = item.get("box")
            if not isinstance(box, list) or len(box) != 4:
                continue
            try:
                b = [max(0.0, min(1.0, float(x))) for x in box]
            except (TypeError, ValueError):
                continue
            if b[2] <= b[0] or b[3] <= b[1]:
                continue
            seeds: list[list[float]] = []
            raw_seeds = item.get("seedPoints")
            if isinstance(raw_seeds, list):
                for sp in raw_seeds[:4]:
                    if isinstance(sp, list) and len(sp) == 2:
                        try:
                            seeds.append([max(0.0, min(1.0, float(sp[0]))), max(0.0, min(1.0, float(sp[1])))])
                        except (TypeError, ValueError):
                            pass
            entry: dict[str, Any] = {
                "id": str(item.get("id") or f"vlm_{idx + 1}"),
                "label": str(item.get("label") or f"区域 {idx + 1}")[:40],
                "category": str(item.get("category") or "region")[:24],
                "fullName": str(item.get("fullName") or ""),
                "description": str(item.get("description") or "")[:120],
                "box": [round(x, 4) for x in b],
                "source": "vlm_semantic",
            }
            if seeds:
                entry["seedPoints"] = seeds
            cleaned.append(entry)

    if cleaned:
        return refine_regions_with_contours(image_path, cleaned, studio_objects=engine_objects)
    return fallback_local_regions(image_path, content_kind=content_kind)
