"""Application configuration, project registry, and dual-engine model settings."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
from typing import Any
import uuid

def _resolve_app_data_dir() -> Path:
    override = os.environ.get("DREAMCRAFT_DATA_DIR") or os.environ.get("GAMECRAFT_DATA_DIR") or os.environ.get("GAME_AGENT_STUDIO_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "GameAgentStudio"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GameAgentStudio"
    xdg = os.environ.get("XDG_DATA_HOME")
    return (Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")) / "GameAgentStudio"


APP_DATA_DIR = _resolve_app_data_dir()
CONFIG_PATH = APP_DATA_DIR / "config.json"
MAP_DIRECTOR_PATH = APP_DATA_DIR / "map_director.json"
DB_PATH = APP_DATA_DIR / "studio.sqlite3"
SNAPSHOTS_DIR = APP_DATA_DIR / "snapshots"
LOGS_DIR = APP_DATA_DIR / "logs"
SERVER_INFO_PATH = APP_DATA_DIR / "server.json"


def bundle_root() -> Path:
    """Return resource root directory (PyInstaller _MEIPASS when frozen, repo root otherwise)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parents[2]


def _default_projects() -> list[dict[str, str]]:
    projects: list[dict[str, str]] = []
    seen_roots: set[str] = set()

    def _add(pid: str, name: str, root: Path, kind: str) -> None:
        if not root.is_dir():
            return
        norm = str(root.resolve()).lower()
        if norm in seen_roots:
            return
        seen_roots.add(norm)
        projects.append({"id": pid, "name": name, "root": str(root.resolve()), "kind": kind})

    def _scan_games_root(root_dir: Path) -> None:
        if not root_dir.is_dir():
            return
        ug = root_dir / "untitled-game"
        _add("untitled-game", "untitled-game (Roblox 主项目)", ug, "roblox")
        for d in sorted(root_dir.iterdir(), key=lambda p: p.stat().st_mtime if p.is_dir() else 0, reverse=True):
            if not d.is_dir() or d.name == "untitled-game":
                continue
            title = d.name
            kind = "game"
            sj = d / "studio.json"
            if sj.is_file():
                try:
                    meta = json.loads(sj.read_text(encoding="utf-8-sig", errors="replace"))
                    t = str(meta.get("title") or "").strip()
                    if t and t.lower() != "untitled game":
                        title = f"{t} ({d.name})"
                    eng = (meta.get("engine") or {}).get("kind")
                    if eng:
                        kind = str(eng)
                except (OSError, ValueError):
                    pass
            if (d / "index.html").is_file():
                kind = "web"
            elif (d / "MODELING_PIPELINE.md").is_file() or any(d.glob("*.rbxl*")):
                kind = "roblox"
            _add(d.name, title, d, kind)

    if sys.platform == "win32":
        _scan_games_root(Path.home() / "AI Games")
        _scan_games_root(Path.home() / "Documents" / "Roblox")
    else:
        _scan_games_root(Path.home() / "AI Games")
        _scan_games_root(Path.home() / "Documents" / "Roblox")
        _add("home-projects", "Projects (本地工作区)", Path.home() / "Projects", "workspace")

    if not projects:
        projects.append({"id": "workspace", "name": "workspace", "root": str(Path.cwd()), "kind": "workspace"})
    return projects


def _default_custom_providers() -> list[dict[str, Any]]:
    providers: list[dict[str, Any]] = []
    bridge_dir = Path(os.environ.get("CCSWITCH_BRIDGE_DIR") or (Path.home() / "ccswitch-genex-bridge"))
    if bridge_dir.is_dir():
        providers.append(
            {
                "id": "ccswitch_bridge",
                "name": "CC-Switch 本地桥接 (4000)",
                "protocol": "openai",
                "baseUrl": "http://127.0.0.1:4000/v1",
                "apiKey": "local-bridge",
                "models": ["claude-sonnet-4-5", "gpt-5", "gemini-2.5-pro"],
                "enabled": True,
            }
        )
    return providers


def default_config() -> dict[str, Any]:
    projects = _default_projects()
    return {
        "activeProjectId": projects[0]["id"],
        "projects": projects,
        "engine": {
            # "cli_agy" | "cli_codex" | "gemini_api" | "openai_compat" | "custom:<id>"
            "provider": "cli_agy",
            "model": "gemini-4-neon-high",
            "effort": "high",
            "geminiApiKeys": [],
            "geminiModel": "gemini-2.5-pro",
            "geminiBaseUrl": "https://generativelanguage.googleapis.com",
            "openaiBaseUrl": "https://api.openai.com/v1",
            "openaiApiKey": "",
            "openaiModel": "gpt-4.1",
            "agyBin": "",
            "codexBin": "",
            "geminiCliBin": "",
            "autoSyncCcSwitch": True,
            "ccSwitchDbPath": "",
            "autoInjectExperience": True,
            "customProviders": _default_custom_providers(),
            "autoCaptureAfterEdit": True,
            "autoSaveStudioAfterEdit": True,
            "autoDecomposeSnapshot": False,
            "roleModels": {
                "lead": {"provider": "", "model": "", "effort": ""},
                "worker": {"provider": "", "model": "", "effort": ""},
                "critic": {"provider": "", "model": "", "effort": ""},
            },
            "workflow": {
                "defaultSpeed": "auto",
                "hardFinishGate": True,
                "maxGateRetries": 2,
                "autoCheckpoint": True,
                "visualCritic": "auto",
                "criticProvider": "",
                "criticModel": "",
                "autoCompactMessages": 16,
            },
        },
        "ui": {
            "theme": "system",
            "splitRatio": 0.36,
        },
        "updater": {
            "autoCheck": True,
            "repoUrl": "https://github.com/qjwyhdd1234/GameCraft",
            "branch": "main",
            "token": "",
            "includePrerelease": False,
            "lastCheckedAt": 0,
        },
        "network": {
            "proxyMode": "system",
            "proxyUrl": "",
            "noProxy": "127.0.0.1,localhost,::1",
            "clashGroup": "",
            "clashControllerUrl": "",
            "clashSecret": "",
        },
        "mcpGateway": {
            "autoStart": False,
            "keepTunnelAlive": True,
            "port": 47891,
            "authMode": "secret_url",
            "permissionMode": "auto",
            "tunnelMode": "quick",
            "namedTunnelToken": "",
            "namedTunnelOrigin": "",
            "autoWatchDownloads": True,
        },
    }


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def resolve_role_model(engine_cfg: dict[str, Any], role: str) -> tuple[str, str, str]:
    """Resolve (provider, model, effort) for lead / worker / critic with clean fallback to active main model."""
    roles = engine_cfg.get("roleModels") if isinstance(engine_cfg.get("roleModels"), dict) else {}
    slot = roles.get(role) if isinstance(roles.get(role), dict) else {}
    prov = str(slot.get("provider") or "").strip()
    mdl = str(slot.get("model") or "").strip()
    eff = str(slot.get("effort") or "").strip()
    if role == "critic" and not prov:
        wf = engine_cfg.get("workflow") if isinstance(engine_cfg.get("workflow"), dict) else {}
        prov = str(wf.get("criticProvider") or "").strip()
        if not mdl:
            mdl = str(wf.get("criticModel") or "").strip()
    if prov:
        return prov, mdl, eff or str(engine_cfg.get("effort") or "high")
    return (
        str(engine_cfg.get("provider") or "cli_agy").strip(),
        str(engine_cfg.get("model") or "").strip(),
        eff or str(engine_cfg.get("effort") or "high").strip(),
    )


class ConfigStore:
    """Thread-safe JSON configuration file store."""

    def __init__(self, path: Path | None = None):
        self.path = path or CONFIG_PATH
        self.map_director_path = self.path.parent / "map_director.json"
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    def _atomic_write_json(self, target: Path, payload: dict[str, Any]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.{uuid.uuid4().hex[:6]}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(target)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def load(self) -> dict[str, Any]:
        with self._lock:
            defaults = default_config()
            if not self.path.is_file():
                self.save(defaults)
                return defaults
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
                if not isinstance(raw, dict):
                    return defaults
                return _deep_merge(defaults, raw)
            except (OSError, ValueError):
                return defaults

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            merged = _deep_merge(default_config(), data)
            self._atomic_write_json(self.path, merged)
            return merged

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cur = self.load()
            return self.save(_deep_merge(cur, patch))

    def get_project(self, project_id: str | None = None) -> dict[str, str]:
        cfg = self.load()
        pid = project_id or cfg.get("activeProjectId")
        for p in cfg.get("projects") or []:
            if p.get("id") == pid:
                return p
        projects = cfg.get("projects") or _default_projects()
        return projects[0]

    def add_project(self, root: str, name: str | None = None, kind: str = "roblox") -> dict[str, Any]:
        import uuid as _uuid

        path = Path(root).expanduser().resolve()
        if not path.is_dir():
            raise ValueError(f"Directory does not exist: {path}")
        cfg = self.load()
        raw_name = (name or path.name).strip() or "project"
        existing_projects = list(cfg.get("projects", []))
        pid = ""
        for p in existing_projects:
            try:
                if Path(str(p.get("root") or "")).expanduser().resolve() == path:
                    pid = str(p.get("id") or "").strip()
                    break
            except Exception:
                continue
        if not pid:
            pid = f"proj_{_uuid.uuid4().hex[:12]}"
        projects = [p for p in existing_projects if p.get("id") != pid]
        entry = {"id": pid, "name": raw_name[:80], "root": str(path), "kind": kind}
        projects.insert(0, entry)
        cfg["projects"] = projects
        cfg["activeProjectId"] = pid
        return self.save(cfg)

    def mask_for_ui(self, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return config safe to send to frontend (keeps keys editable locally on 127.0.0.1)."""
        return cfg if cfg is not None else self.load()

    def get_map_director(self, project_id: str) -> dict[str, Any]:
        """Load per-project reference concept art, palette, and locked Studio camera bookmarks."""
        default = {
            "referenceImagePath": "",
            "referenceTitle": "",
            "referencePalette": None,
            "referenceCamera": None,
            "cameraBookmarks": [],
        }
        with self._lock:
            if not self.map_director_path.is_file():
                return default
            try:
                raw = json.loads(self.map_director_path.read_text(encoding="utf-8-sig"))
                entry = raw.get(project_id) if isinstance(raw, dict) else None
                if isinstance(entry, dict):
                    return {**default, **entry}
            except (OSError, ValueError):
                pass
            return default

    def update_map_director(self, project_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        """Atomically update per-project map director state."""
        with self._lock:
            all_data: dict[str, Any] = {}
            if self.map_director_path.is_file():
                try:
                    loaded = json.loads(self.map_director_path.read_text(encoding="utf-8-sig"))
                    if isinstance(loaded, dict):
                        all_data = loaded
                except (OSError, ValueError):
                    pass
            cur = self.get_map_director(project_id)
            cur.update(patch)
            all_data[project_id] = cur
            self._atomic_write_json(self.map_director_path, all_data)
            return cur
