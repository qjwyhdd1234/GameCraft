"""Read-only auto-discovery and live sync adapter for local CC Switch SQLite providers."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
from urllib.parse import urlparse


def find_cc_switch_db(override_path: str = "") -> Path | None:
    """Locate local CC Switch SQLite database (~/.cc-switch/cc-switch.db)."""
    candidates: list[Path] = []
    if override_path and override_path.strip():
        candidates.append(Path(override_path.strip()).expanduser())
    candidates.append(Path.home() / ".cc-switch" / "cc-switch.db")
    candidates.append(Path.home() / "Library" / "Application Support" / "cc-switch" / "cc-switch.db")
    candidates.append(Path.home() / "Library" / "Application Support" / "com.ccswitch.desktop" / "cc-switch.db")
    for p in candidates:
        try:
            if p.is_file():
                return p.resolve()
        except OSError:
            continue
    return None


def _clean_model_id(raw: str) -> str:
    """Normalize CC Switch display suffixes like 'claude-opus-5-5[1M]' -> 'claude-opus-5-5'."""
    s = (raw or "").strip()
    s = re.sub(r"\[[^\]]+\]$", "", s).strip()
    return s


def _normalize_base_url(url: str, protocol: str) -> str:
    u = (url or "").strip().rstrip("/")
    if not u:
        return ""
    if protocol in ("openai", "openai_responses"):
        # Ensure /v1 suffix unless URL already ends with a version segment (/v1, /v1beta, /v2, /v4)
        if not re.search(r"/v\d+[a-z0-9_-]*$", u, flags=re.I):
            u = f"{u}/v1"
    return u


def _mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 10:
        return "***"
    return f"{k[:6]}…{k[-4:]}"


def _extract_provider_row(row: dict[str, Any]) -> dict[str, Any] | None:
    app_type = str(row.get("app_type") or "").strip().lower()
    raw_name = str(row.get("name") or "").strip()
    is_current = bool(row.get("is_current"))

    sc: dict[str, Any] = {}
    meta: dict[str, Any] = {}
    try:
        loaded_sc = json.loads(row.get("settings_config") or "{}")
        if isinstance(loaded_sc, dict):
            sc = loaded_sc
    except ValueError:
        pass
    try:
        loaded_meta = json.loads(row.get("meta") or "{}")
        if isinstance(loaded_meta, dict):
            meta = loaded_meta
    except ValueError:
        pass

    env = sc.get("env") if isinstance(sc.get("env"), dict) else {}
    auth = sc.get("auth") if isinstance(sc.get("auth"), dict) else {}
    opts = sc.get("options") if isinstance(sc.get("options"), dict) else {}
    cfg_toml = sc.get("config") if isinstance(sc.get("config"), str) else ""

    base_url = str(
        env.get("ANTHROPIC_BASE_URL")
        or env.get("GOOGLE_GEMINI_BASE_URL")
        or env.get("GEMINI_BASE_URL")
        or env.get("OPENAI_BASE_URL")
        or opts.get("baseURL")
        or opts.get("baseUrl")
        or ""
    ).strip()
    if not base_url and cfg_toml:
        m = re.search(r'^\s*base_url\s*=\s*["\']([^"\']+)["\']', cfg_toml, flags=re.M)
        if m:
            base_url = m.group(1).strip()

    api_key = str(
        env.get("ANTHROPIC_AUTH_TOKEN")
        or env.get("ANTHROPIC_API_KEY")
        or env.get("GEMINI_API_KEY")
        or env.get("GOOGLE_API_KEY")
        or env.get("OPENAI_API_KEY")
        or auth.get("OPENAI_API_KEY")
        or auth.get("api_key")
        or opts.get("apiKey")
        or ""
    ).strip()

    # Skip unconfigured official placeholders
    if not api_key or not base_url:
        return None

    api_fmt = str(meta.get("apiFormat") or "").strip().lower()
    wire_api = ""
    if cfg_toml:
        mw = re.search(r'^\s*wire_api\s*=\s*["\']([^"\']+)["\']', cfg_toml, flags=re.M)
        if mw:
            wire_api = mw.group(1).strip().lower()

    if api_fmt == "anthropic" or (not api_fmt and app_type in ("claude", "claude-desktop")):
        protocol = "anthropic"
    elif api_fmt == "gemini" or app_type == "gemini":
        protocol = "gemini"
    elif api_fmt == "openai_responses" or (api_fmt != "openai_chat" and wire_api == "responses"):
        protocol = "openai_responses"
    else:
        protocol = "openai"

    norm_url = _normalize_base_url(base_url, protocol)

    # Collect configured models across all CC Switch schema variants
    models: list[str] = []
    for mk in (
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "GEMINI_MODEL",
        "OPENAI_MODEL",
    ):
        val = _clean_model_id(str(env.get(mk) or ""))
        if val and val not in models:
            models.append(val)

    if cfg_toml:
        mm = re.search(r'^\s*model\s*=\s*["\']([^"\']+)["\']', cfg_toml, flags=re.M)
        if mm:
            val = _clean_model_id(mm.group(1))
            if val and val not in models:
                models.append(val)

    mc = sc.get("modelCatalog")
    if isinstance(mc, dict) and isinstance(mc.get("models"), list):
        for item in mc["models"]:
            if isinstance(item, dict):
                val = _clean_model_id(str(item.get("model") or item.get("id") or ""))
                if val and val not in models:
                    models.append(val)

    if isinstance(sc.get("models"), dict):
        for k in sc["models"].keys():
            val = _clean_model_id(str(k))
            if val and val not in models:
                models.append(val)

    if isinstance(meta.get("claudeDesktopModelRoutes"), dict):
        for k in meta["claudeDesktopModelRoutes"].keys():
            val = _clean_model_id(str(k))
            if val and val not in models:
                models.append(val)

    if not models:
        if protocol == "anthropic":
            models = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-sonnet-4-5"]
        elif protocol == "gemini":
            models = ["gemini-2.5-pro", "gemini-2.5-flash"]
        else:
            models = ["gpt-4.1", "gpt-4o"]

    host = urlparse(norm_url).hostname or norm_url
    base_label = raw_name or host
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]
    dedup_key = f"{protocol}|{norm_url.lower()}|{key_hash}"
    stable_id = "cc_" + hashlib.sha256(dedup_key.encode("utf-8")).hexdigest()[:10]

    return {
        "id": stable_id,
        "providerId": f"ccswitch:{stable_id}",
        "dedupKey": dedup_key,
        "source": "cc_switch",
        "appType": app_type or "custom",
        "rawName": base_label,
        "host": host,
        "protocol": protocol,
        "baseUrl": norm_url,
        "apiKey": api_key,
        "hasKey": True,
        "keyHint": _mask_key(api_key),
        "models": models,
        "isCurrent": is_current,
        "enabled": True,
    }


def discover_cc_switch_providers(
    override_path: str = "",
    *,
    include_secrets: bool = True,
) -> list[dict[str, Any]]:
    """Read and deduplicate all configured API providers from CC Switch's SQLite DB (read-only)."""
    db_path = find_cc_switch_db(override_path)
    if not db_path:
        return []

    rows: list[dict[str, Any]] = []
    try:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.execute(
                "SELECT id, app_type, name, settings_config, meta, is_current, sort_index, created_at "
                "FROM providers ORDER BY is_current DESC, sort_index ASC, created_at DESC"
            )
            rows = [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()
    except Exception:
        return []

    merged_by_key: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for row in rows:
        item = _extract_provider_row(row)
        if not item:
            continue
        dk = item["dedupKey"]
        if dk in merged_by_key:
            existing = merged_by_key[dk]
            existing["isCurrent"] = existing["isCurrent"] or item["isCurrent"]
            for m in item["models"]:
                if m not in existing["models"]:
                    existing["models"].append(m)
            if item["appType"] not in existing.get("appTypes", []):
                existing.setdefault("appTypes", [existing["appType"]]).append(item["appType"])
        else:
            item["appTypes"] = [item["appType"]]
            merged_by_key[dk] = item
            order.append(dk)

    items = [merged_by_key[k] for k in order]

    # Disambiguate duplicate display names (e.g. multiple 'aaapi' keys targeting different models)
    name_counts: dict[str, int] = {}
    for it in items:
        name_counts[it["rawName"]] = name_counts.get(it["rawName"], 0) + 1

    out: list[dict[str, Any]] = []
    for it in items:
        label = it["rawName"]
        if name_counts.get(label, 0) > 1:
            hint_model = it["models"][0] if it["models"] else it["protocol"]
            label = f"{label} · {hint_model}"
        if it["isCurrent"]:
            label = f"{label} ★当前"

        entry = {
            "id": it["id"],
            "providerId": it["providerId"],
            "source": "cc_switch",
            "appType": it["appType"],
            "name": label,
            "rawName": it["rawName"],
            "host": it["host"],
            "protocol": it["protocol"],
            "baseUrl": it["baseUrl"],
            "apiKey": it["apiKey"] if include_secrets else "",
            "hasKey": True,
            "keyHint": it["keyHint"],
            "models": it["models"],
            "isCurrent": it["isCurrent"],
            "enabled": True,
        }
        out.append(entry)

    out.sort(key=lambda x: (not x["isCurrent"], x["protocol"], x["name"].lower()))
    return out


def resolve_cc_switch_provider(cc_id: str, override_path: str = "") -> dict[str, Any] | None:
    """Resolve a live CC Switch provider by its stable ID ('cc_...' or 'ccswitch:cc_...')."""
    target = cc_id.split(":", 1)[1] if cc_id.startswith("ccswitch:") else cc_id
    for item in discover_cc_switch_providers(override_path, include_secrets=True):
        if item["id"] == target:
            return item
    return None
