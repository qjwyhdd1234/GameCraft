"""GameCraft Phase 1 — Local Model & CLI Execution Fleet Discovery + Authorization Governance."""
from __future__ import annotations

import json, os, shutil, subprocess, time, urllib.request
from pathlib import Path
from typing import Any

CLI_CANDIDATES: tuple[dict[str, str], ...] = (
    {"id": "cli:claude", "bin": "claude", "name": "Claude Code CLI", "role": "L3 深度架构与源码改造"},
    {"id": "cli:codex", "bin": "codex", "name": "OpenAI Codex CLI", "role": "快速代码生成与重构"},
    {"id": "cli:gemini", "bin": "gemini", "name": "Gemini CLI", "role": "长上下文分析与多文件修改"},
    {"id": "cli:opencode", "bin": "opencode", "name": "OpenCode CLI", "role": "本地多模型编码代理"},
    {"id": "cli:aider", "bin": "aider", "name": "Aider CLI", "role": "Git 原子补丁编辑"},
)


_BROKEN_SHIM_MARKERS = ("the system cannot find", "cannot find the path", "is not recognized", "no such file", "not found")


def _probe_cli(entry: dict[str, str]) -> dict[str, Any]:
    path = shutil.which(entry["bin"])
    available = bool(path)
    version = ""
    if available and path:
        try:
            r = subprocess.run([path, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3.0)
            low = ((r.stdout or "") + "\n" + (r.stderr or "")).lower()
            if r.returncode != 0 and (not (r.stdout or "").strip() or any(m in low for m in _BROKEN_SHIM_MARKERS)):
                available = False
            elif r.returncode == 0:
                lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
                version = lines[0][:80] if lines else "installed"
            else:
                version = "installed"
        except subprocess.TimeoutExpired:
            version = "installed"
        except Exception:
            available = False
    return {
        "id": entry["id"],
        "kind": "cli",
        "name": entry["name"],
        "role": entry["role"],
        "available": available,
        "path": path or "",
        "version": version,
    }


def _probe_http_models(url: str, timeout: float = 0.8) -> list[str]:
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if isinstance(data, dict):
            if isinstance(data.get("models"), list):
                return [str(m.get("name") or m.get("model") or "") for m in data["models"] if isinstance(m, dict)][:12]
            if isinstance(data.get("data"), list):
                return [str(m.get("id") or "") for m in data["data"] if isinstance(m, dict)][:12]
    except Exception:
        pass
    return []

class LocalFleetManager:
    def __init__(self, data_dir: Path, settings_provider=None) -> None:
        self.data_dir = Path(data_dir).resolve()
        self._settings_provider = settings_provider
        self.auth_path = self.data_dir / "evolution" / "authorization.json"
        self.auth_path.parent.mkdir(parents=True, exist_ok=True)
        self._cached_fleet: dict[str, Any] | None = None
        self._cached_at: float = 0.0

    def get_authorization(self) -> dict[str, Any]:
        if self.auth_path.is_file():
            try:
                return json.loads(self.auth_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "authorized": False, "policy": "tiered",
            "allowedExecutors": [], "grantedAt": None, "updatedAt": None,
        }

    def update_authorization(
        self, authorized: bool | None = None,
        policy: str | None = None, allowed_executors: list[str] | None = None,
    ) -> dict[str, Any]:
        cur = self.get_authorization()
        now = time.time()
        if authorized is not None:
            cur["authorized"] = bool(authorized)
            if cur["authorized"] and not cur.get("grantedAt"):
                cur["grantedAt"] = now
        if policy in ("tiered", "confirm_all", "autonomous"):
            cur["policy"] = policy
        if allowed_executors is not None:
            cur["allowedExecutors"] = [str(x).strip() for x in allowed_executors if str(x).strip()]
        cur["updatedAt"] = now
        tmp = self.auth_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.auth_path)
        return cur

    def _probe_configured_apis(self) -> list[dict[str, Any]]:
        settings = {}
        if callable(self._settings_provider):
            try:
                settings = self._settings_provider() or {}
            except Exception:
                settings = {}
        items: list[dict[str, Any]] = []
        checks = [
            ("api:gemini", "Gemini API", ("gemini_api_key", "GEMINI_API_KEY")),
            ("api:openai", "OpenAI / 兼容中转 API", ("openai_api_key", "OPENAI_API_KEY")),
            ("api:anthropic", "Anthropic Claude API", ("anthropic_api_key", "ANTHROPIC_API_KEY")),
        ]
        for eid, name, keys in checks:
            ready = any(bool(str(settings.get(k) or os.environ.get(k) or "").strip()) for k in keys)
            items.append({"id": eid, "kind": "api", "name": name, "role": "云端推理与代码生成", "available": ready})
        return items

    def discover(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        if not force and self._cached_fleet and (now - self._cached_at) < 30.0:
            return {**self._cached_fleet, "authorization": self.get_authorization()}
        clis = [_probe_cli(c) for c in CLI_CANDIDATES]
        ollama_models = _probe_http_models("http://127.0.0.1:11434/api/tags")
        lmstudio_models = _probe_http_models("http://127.0.0.1:1234/v1/models")
        local_servers = [
            {"id": "local:ollama", "kind": "local_llm", "name": "Ollama 本地模型",
             "role": "离线推理与轻量代码编辑", "available": bool(ollama_models), "models": ollama_models},
            {"id": "local:lmstudio", "kind": "local_llm", "name": "LM Studio 本地服务",
             "role": "离线推理服务", "available": bool(lmstudio_models), "models": lmstudio_models},
        ]
        apis = self._probe_configured_apis()
        all_execs = clis + local_servers + apis
        ready_ids = [e["id"] for e in all_execs if e.get("available")]
        self._cached_fleet = {
            "scannedAt": now, "executors": all_execs,
            "availableIds": ready_ids, "availableCount": len(ready_ids),
        }
        self._cached_at = now
        return {**self._cached_fleet, "authorization": self.get_authorization()}
