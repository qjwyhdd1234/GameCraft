"""Pluggable multi-model adapters: Antigravity/Codex streaming CLIs, Gemini, OpenAI-compat, and Anthropic."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Awaitable, Callable

import httpx

from ..config import SNAPSHOTS_DIR
from ..engines.proxy import build_subprocess_env, create_async_http_client, format_network_error

ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]

_AGY_MODELS_CACHE: tuple[float, list[dict[str, str]]] = (0.0, [])


def _encode_image_b64(path: Path) -> tuple[str, str]:
    suffix = path.suffix.lower()
    mime = "image/jpeg" if suffix in (".jpg", ".jpeg") else "image/webp" if suffix == ".webp" else "image/png"
    return mime, base64.b64encode(path.read_bytes()).decode("ascii")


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
    if custom and os.path.isfile(custom):
        return custom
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
    if custom and os.path.isfile(custom):
        return custom
    cands = [
        shutil.which("codex"),
        shutil.which("codex.exe"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe") if os.name == "nt" else "",
        *_posix_bin_candidates("codex"),
    ]
    for cand in cands:
        if cand and os.path.isfile(cand):
            return cand
    raise FileNotFoundError("Codex CLI (codex) not found. Configure path in Settings or switch model channel.")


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


async def discover_agy_models(agy_bin: str = "", force: bool = False) -> list[dict[str, str]]:
    global _AGY_MODELS_CACHE
    now = time.time()
    if not force and _AGY_MODELS_CACHE[1] and (now - _AGY_MODELS_CACHE[0] < 300):
        return _AGY_MODELS_CACHE[1]
    models = await asyncio.to_thread(_discover_agy_models_sync, agy_bin)
    if models:
        _AGY_MODELS_CACHE = (now, models)
    return models or _AGY_MODELS_CACHE[1]


def discover_codex_models() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    codex_dir = Path.home() / ".codex"

    cat = codex_dir / "cc-switch-model-catalog.json"
    if cat.is_file():
        try:
            data = json.loads(cat.read_text(encoding="utf-8", errors="replace"))
            for m in data.get("models") or []:
                slug = str(m.get("slug") or m.get("id") or "").strip()
                name = str(m.get("display_name") or slug).strip()
                if slug and slug not in seen:
                    seen.add(slug)
                    out.append({"id": slug, "label": name})
        except (OSError, ValueError):
            pass

    cfg = codex_dir / "config.toml"
    if cfg.is_file():
        try:
            txt = cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r'^\s*model\s*=\s*"([^"]+)"', txt, re.MULTILINE)
            if m and m.group(1) not in seen:
                seen.add(m.group(1))
                out.insert(0, {"id": m.group(1), "label": f"{m.group(1)} (默认)"})
        except OSError:
            pass

    if not out:
        out = [
            {"id": "gpt-5.4", "label": "GPT-5.4"},
            {"id": "o3", "label": "o3"},
        ]
    return out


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
                resp = await client.get(f"{url_base}/v1beta/models", params={"key": key} if key else {})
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

class GeminiAPIAdapter:
    """Direct Google Gemini API adapter with multi-key quota rotation."""

    def __init__(self, api_keys: list[str], model: str = "gemini-2.5-pro", base_url: str = "https://generativelanguage.googleapis.com"):
        self.api_keys = [k.strip() for k in api_keys if k and k.strip()]
        self.model = model.strip() or "gemini-2.5-pro"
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
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        keys = self._ordered_keys()
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {"temperature": 0.35},
        }
        if tools:
            payload["tools"] = [{"functionDeclarations": tools}]

        last_err: str = ""
        try:
            async with create_async_http_client(timeout=timeout, target_url=self.base_url) as client:
                for offset, key in enumerate(keys):
                    url = f"{self.base_url}/v1beta/models/{self.model}:generateContent"
                    resp = await client.post(url, params={"key": key}, json=payload)
                    if resp.status_code == 200:
                        self._key_idx = (self._key_idx + offset) % max(1, len(keys))
                        return resp.json()
                    last_err = f"HTTP {resp.status_code}: {resp.text[:400]}"
                    if resp.status_code in (429, 503) or "RESOURCE_EXHAUSTED" in resp.text:
                        continue
                    raise RuntimeError(f"Gemini API error ({last_err})")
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


def parse_gemini_response(data: dict[str, Any]) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Extract (text, function_calls, raw_model_content) from Gemini generateContent JSON."""
    cands = data.get("candidates") or []
    if not cands:
        return "", [], {"role": "model", "parts": []}
    content = cands[0].get("content") or {"role": "model", "parts": []}
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    for part in content.get("parts") or []:
        if isinstance(part.get("text"), str) and not part.get("thought"):
            texts.append(part["text"])
        elif isinstance(part.get("functionCall"), dict):
            fc = part["functionCall"]
            calls.append({"name": fc.get("name"), "args": fc.get("args") or {}})
    return "\n".join(texts).strip(), calls, content


# ---------------------------------------------------------------------------
# OpenAI-Compatible Adapter (DeepSeek / OpenRouter / Qwen / Ollama / Bridge)
# ---------------------------------------------------------------------------

class OpenAICompatAdapter:
    """OpenAI-compatible /chat/completions adapter with vision, tools, and multi-key rotation."""

    def __init__(self, api_key: str, base_url: str, model: str):
        self.api_keys = [k.strip() for k in re.split(r"[\r\n,]+", api_key or "") if k.strip()]
        base = (base_url or "https://api.openai.com/v1").rstrip("/")
        if not re.search(r"/v\d+$", base):
            base = f"{base}/v1"
        self.base_url = base
        self.model = model.strip() or "gpt-4.1"

    async def chat(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        is_local = any(h in self.base_url for h in ("127.0.0.1", "localhost", "::1"))
        keys = self.api_keys or (["local"] if is_local else [])
        if not keys:
            raise ValueError("未配置该模型的 API Key，请在「设置」中填入或切换其他模型通道。")

        payload: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0.35}
        if tools:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]

        last_err = ""
        try:
            async with create_async_http_client(timeout=timeout, target_url=self.base_url) as client:
                for key in keys:
                    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                    resp = await client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
                    if resp.status_code == 200:
                        return resp.json()
                    last_err = f"HTTP {resp.status_code}: {resp.text[:400]}"
                    if resp.status_code in (429, 503):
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
        self.model = model.strip() or "gpt-4.1"

    async def respond(
        self,
        *,
        instructions: str,
        input_items: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        timeout: float = 120.0,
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
            async with create_async_http_client(timeout=timeout, target_url=self.base_url) as client:
                for key in keys:
                    headers = {
                        "Authorization": f"Bearer {key}",
                        "Content-Type": "application/json",
                    }
                    resp = await client.post(f"{self.base_url}/responses", headers=headers, json=payload)
                    if resp.status_code == 200:
                        return parse_openai_responses_body(resp)
                    last_err = f"HTTP {resp.status_code}: {resp.text[:400]}"
                    if resp.status_code in (404, 405, 501):
                        raise LookupError(f"Responses endpoint unavailable ({last_err})")
                    if resp.status_code in (429, 503):
                        continue
                    raise RuntimeError(f"OpenAI Responses API error ({last_err})")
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


def parse_openai_responses_body(resp: httpx.Response) -> dict[str, Any]:
    """Parse either JSON response or SSE text/event-stream returned by /v1/responses relays."""
    ctype = (resp.headers.get("content-type") or "").lower()
    raw_txt = resp.text or ""
    if "text/event-stream" in ctype or raw_txt.lstrip().startswith("event:") or raw_txt.lstrip().startswith("data:"):
        completed: dict[str, Any] | None = None
        deltas: list[str] = []
        fn_calls: list[dict[str, Any]] = []
        for line in raw_txt.splitlines():
            s = line.strip()
            if not s.startswith("data:"):
                continue
            body_s = s[5:].strip()
            if not body_s or body_s == "[DONE]":
                continue
            try:
                ev = json.loads(body_s)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            etype = str(ev.get("type") or "")
            if etype == "response.output_text.delta" and isinstance(ev.get("delta"), str):
                deltas.append(ev["delta"])
            elif etype == "response.completed" and isinstance(ev.get("response"), dict):
                completed = ev["response"]
            elif etype == "response.output_item.done" and isinstance(ev.get("item"), dict):
                if ev["item"].get("type") == "function_call":
                    fn_calls.append(ev["item"])
        if completed is not None:
            return completed
        output: list[dict[str, Any]] = []
        if deltas:
            output.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "".join(deltas)}]})
        output.extend(fn_calls)
        return {"output": output}

    try:
        return resp.json()
    except ValueError:
        return {"output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": raw_txt}]}]}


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
    """Native Anthropic /v1/messages adapter supporting Claude vision & tool calling."""

    def __init__(self, api_key: str, base_url: str = "https://api.anthropic.com", model: str = "claude-sonnet-4-5"):
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or "https://api.anthropic.com").rstrip("/")
        self.model = model.strip() or "claude-sonnet-4-5"

    async def messages(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 4096,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        if not self.api_key:
            raise ValueError("未配置 Anthropic API Key，请在「设置」中填入或切换 Antigravity CLI 内的 Claude 模型。")
        ep = f"{self.base_url}/messages" if self.base_url.endswith("/v1") else f"{self.base_url}/v1/messages"
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": messages,
            "temperature": 0.35,
        }
        if tools:
            payload["tools"] = [
                {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "input_schema": t.get("parameters", {"type": "object", "properties": {}}),
                }
                for t in tools
            ]
        headers = {
            "x-api-key": self.api_key,
            "Authorization": f"Bearer {self.api_key}",
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        try:
            async with create_async_http_client(timeout=timeout, target_url=self.base_url) as client:
                resp = await client.post(ep, headers=headers, json=payload)
                if resp.status_code != 200:
                    raise RuntimeError(f"Anthropic API error HTTP {resp.status_code}: {resp.text[:400]}")
                return resp.json()
        except httpx.HTTPError as exc:
            raise RuntimeError(format_network_error(exc, self.base_url)) from exc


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
    """Return unique external directories (snapshots + attached image parents) for CLI --add-dir."""
    root_res = project_root.resolve()
    candidates: list[Path] = []
    try:
        SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        candidates.append(SNAPSHOTS_DIR.resolve())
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
        if len(extra) >= 6:
            break
    return [str(d) for d in extra]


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
    emit: ProgressCallback | None = None,
    timeout: int = 360,
) -> dict[str, Any]:
    """Execute a turn using locally logged-in Antigravity (agy.EXE) or Codex CLI with live streaming & cancel-kill."""
    async def _emit(ev: dict[str, Any]) -> None:
        if emit:
            await emit(ev)

    extra_dirs = _collect_extra_cli_dirs(project_root, attached_images)

    def _build_cli_cmd(use_resume_id: str) -> list[str]:
        if provider == "cli_agy":
            exe = find_agy_bin(engine_cfg.get("agyBin") or "")
            agy_mode = "plan" if mode in ("plan", "ask") else "accept-edits"
            c = [exe, "-p", prompt, "--mode", agy_mode, "--output-format", "stream-json"]
            for d in extra_dirs:
                c.extend(["--add-dir", d])
            if model:
                c.extend(["--model", model])
            if effort in ("none", "low", "medium", "high", "xhigh", "max"):
                c.extend(["--effort", effort])
            if use_resume_id:
                c.extend(["--resume", use_resume_id])
            return c
        if provider == "cli_codex":
            exe = find_codex_bin(engine_cfg.get("codexBin") or "")
            if use_resume_id:
                c = [exe, "exec", "resume", "--json"]
                if mode not in ("plan", "ask"):
                    c.append("--full-auto")
                if model:
                    c.extend(["-m", model])
                if effort in ("low", "medium", "high", "xhigh"):
                    c.extend(["-c", f"model_reasoning_effort={effort}"])
                for img in (attached_images or [])[:4]:
                    if img.is_file():
                        c.extend(["-i", str(img)])
                c.extend([use_resume_id, prompt])
                return c
            c = [exe, "exec", "--json"]
            if mode in ("plan", "ask"):
                c.extend(["--sandbox", "read-only"])
            else:
                c.append("--full-auto")
            for d in extra_dirs:
                c.extend(["--add-dir", d])
            if model:
                c.extend(["-m", model])
            if effort in ("low", "medium", "high", "xhigh"):
                c.extend(["-c", f"model_reasoning_effort={effort}"])
            for img in (attached_images or [])[:4]:
                if img.is_file():
                    c.extend(["-i", str(img)])
            c.append(prompt)
            return c
        if provider == "cli_claude":
            exe = find_claude_bin(engine_cfg.get("claudeBin") or "")
            perm = "plan" if mode in ("plan", "ask") else "bypassPermissions"
            c = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose", "--permission-mode", perm]
            if model:
                c.extend(["--model", model])
            if use_resume_id:
                c.extend(["--resume", use_resume_id])
            return c
        raise ValueError(f"Unsupported CLI provider: {provider}")

    cmd = _build_cli_cmd(cli_conversation_id)

    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(project_root),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=8 * 1024 * 1024,
        env=build_subprocess_env(),
        **kwargs,
    )

    def _terminate_proc_tree() -> None:
        if proc.returncode is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    t0 = time.perf_counter()
    streamed_chunks: list[str] = []
    final_response = ""
    found_cid = cli_conversation_id
    usage_info: dict[str, Any] = {}
    tool_events: list[dict[str, Any]] = []
    raw_lines: list[str] = []
    seen_tools: set[int] = set()
    denied_actions: list[dict[str, Any]] = []
    last_tool_error = ""
    result_error = ""

    async def _read_stdout():
        nonlocal final_response, found_cid, usage_info, denied_actions, last_tool_error, result_error
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            raw_lines.append(line)
            try:
                ev = json.loads(line)
            except ValueError:
                continue

            if provider == "cli_agy":
                ev_type = ev.get("event")
                if ev_type == "step_update":
                    su = ev.get("step_update") or {}
                    if su.get("conversation_id"):
                        found_cid = str(su["conversation_id"])
                    stype = str(su.get("step_type") or "")
                    state = str(su.get("state") or "")
                    sidx = int(su.get("step_index") or 0)
                    tinfo = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                    tname = str(su.get("tool_name") or tinfo.get("name") or stype)
                    delta = su.get("text_delta")
                    if stype == "agent_response" and isinstance(delta, str) and delta:
                        streamed_chunks.append(delta)
                        await _emit({"type": "token", "delta": delta})
                    elif stype and stype not in ("user_input", "agent_response"):
                        if state == "ACTIVE" and sidx not in seen_tools:
                            seen_tools.add(sidx)
                            await _emit({"type": "tool_start", "tool": tname})
                        elif state in ("DONE", "ERROR", "FAILED", "CANCELLED"):
                            raw_err = su.get("error") or tinfo.get("error")
                            err_msg = ""
                            if isinstance(raw_err, dict):
                                err_msg = str(raw_err.get("message") or raw_err.get("type") or "")
                            elif raw_err:
                                err_msg = str(raw_err)
                            ok_step = state == "DONE" and not err_msg
                            if err_msg:
                                last_tool_error = err_msg.splitlines()[0][:220]
                            tool_events.append({
                                "tool": tname,
                                "ok": ok_step,
                                "summary": str(su.get("summary") or err_msg or "")[:180],
                            })
                            await _emit({"type": "tool_end", "tool": tname, "ok": ok_step})
                elif ev_type == "result":
                    res = ev.get("result") or {}
                    if res.get("conversation_id"):
                        found_cid = str(res["conversation_id"])
                    if isinstance(res.get("response"), str) and res["response"].strip():
                        final_response = res["response"].strip()
                    if isinstance(res.get("usage"), dict):
                        usage_info = res["usage"]
                    if isinstance(res.get("denied_actions"), list):
                        denied_actions = [a for a in res["denied_actions"] if isinstance(a, dict)]
                    if res.get("error"):
                        result_error = str(res["error"])[:240]
            elif provider == "cli_codex":
                etype = str(ev.get("type") or "")
                if ev.get("thread_id"):
                    found_cid = str(ev["thread_id"])
                item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
                itype = str(item.get("type") or "")
                if etype in ("item.completed", "message") and itype == "agent_message":
                    txt = str(item.get("text") or "")
                    if txt:
                        streamed_chunks.append(txt)
                        await _emit({"type": "token", "delta": txt})
                elif etype == "item.started" and itype in ("command_execution", "mcp_tool_call", "file_change"):
                    tname = str(item.get("tool") or item.get("command") or itype)[:48]
                    await _emit({"type": "tool_start", "tool": tname})
                elif etype == "item.completed" and itype in ("command_execution", "mcp_tool_call", "file_change"):
                    tname = str(item.get("tool") or item.get("command") or itype)[:48]
                    ok_flag = item.get("exit_code", 0) == 0 and item.get("status") != "failed"
                    tool_events.append({"tool": tname, "ok": ok_flag, "summary": str(item.get("aggregated_output") or "")[:160]})
                    await _emit({"type": "tool_end", "tool": tname, "ok": ok_flag})
                elif etype == "turn.completed" and isinstance(ev.get("usage"), dict):
                    usage_info = ev["usage"]
            elif provider == "cli_claude":
                etype = str(ev.get("type") or "")
                if ev.get("session_id"):
                    found_cid = str(ev["session_id"])
                if etype == "assistant":
                    msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                    for blk in msg.get("content") or []:
                        if not isinstance(blk, dict):
                            continue
                        btype = blk.get("type")
                        if btype == "text" and blk.get("text"):
                            txt = str(blk["text"])
                            streamed_chunks.append(txt)
                            await _emit({"type": "token", "delta": txt})
                        elif btype == "tool_use":
                            tname = str(blk.get("name") or "tool")
                            await _emit({"type": "tool_start", "tool": tname})
                            tool_events.append({"tool": tname, "ok": True, "summary": json.dumps(blk.get("input") or {}, ensure_ascii=False)[:140]})
                            await _emit({"type": "tool_end", "tool": tname, "ok": True})
                elif etype == "result":
                    if isinstance(ev.get("result"), str) and ev["result"].strip():
                        final_response = ev["result"].strip()
                    if isinstance(ev.get("usage"), dict):
                        usage_info = ev["usage"]

    stderr_chunks: list[bytes] = []

    async def _read_stderr() -> None:
        if not proc.stderr:
            return
        while True:
            chunk = await proc.stderr.read(65536)
            if not chunk:
                break
            if sum(len(c) for c in stderr_chunks) < 256 * 1024:
                stderr_chunks.append(chunk)

    try:
        await asyncio.wait_for(asyncio.gather(_read_stdout(), _read_stderr()), timeout=timeout)
        rc = await proc.wait()
    except asyncio.CancelledError:
        _terminate_proc_tree()
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:
            pass
        raise
    except asyncio.TimeoutError:
        _terminate_proc_tree()
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:
            pass
        return {
            "ok": False,
            "text": f"CLI 执行超时（>{timeout}s），已自动终止子进程。",
            "stderr": "timeout",
            "cli_conversation_id": found_cid,
            "tool_events": tool_events,
            "usage": usage_info,
            "duration_sec": round(time.perf_counter() - t0, 2),
        }
    finally:
        if proc.returncode is None:
            _terminate_proc_tree()

    stderr_bytes = b"".join(stderr_chunks)

    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
    if rc != 0 and cli_conversation_id and not final_response and not streamed_chunks:
        # Stale/expired CLI session id -> fall back cleanly to a fresh session turn
        return await run_local_cli_turn(
            provider,
            prompt,
            project_root,
            engine_cfg=engine_cfg,
            model=model,
            effort=effort,
            mode=mode,
            attached_images=attached_images,
            cli_conversation_id="",
            emit=emit,
            timeout=timeout,
        )
    non_json_lines = [ln for ln in raw_lines if not (ln.startswith("{") and ln.endswith("}"))]
    text = final_response or "".join(streamed_chunks).strip()
    ok_result = rc == 0
    if not text:
        if denied_actions:
            names = "、".join(
                str(a.get("display_name") or a.get("action") or "未授权工具")
                for a in denied_actions
            )
            detail = f"\n详情：{last_tool_error}" if last_tool_error else ""
            text = (
                f"Antigravity CLI 执行被权限策略拦截（{names}），本轮未生成回复。{detail}\n"
                "提示：截图目录已纳入 `--add-dir` 工作区范围；若涉及其他外部路径或受限命令，请调整目标或点击重试。"
            )
            ok_result = False
        elif result_error or last_tool_error:
            text = f"CLI 工具调用异常：{result_error or last_tool_error}"
            ok_result = False
        elif non_json_lines:
            text = "\n".join(non_json_lines[-8:]).strip()
        elif stderr_text:
            text = stderr_text
            ok_result = False
        else:
            text = "(CLI 本轮未返回文本回复，可点击重试)"
            ok_result = False
    if not found_cid:
        m_cid = re.search(r"conversation[_ -]?id[:=]\s*([a-f0-9-]{8,64})", "\n".join(raw_lines) + "\n" + stderr_text, re.IGNORECASE)
        if m_cid:
            found_cid = m_cid.group(1)

    return {
        "ok": ok_result,
        "text": text,
        "stderr": stderr_text,
        "cli_conversation_id": found_cid,
        "tool_events": tool_events,
        "denied_actions": denied_actions,
        "usage": usage_info,
        "duration_sec": round(time.perf_counter() - t0, 2),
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
        if provider.startswith("ccswitch:"):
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
