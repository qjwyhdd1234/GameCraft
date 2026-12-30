"""Application configuration, project registry, and dual-engine model settings."""

from __future__ import annotations

import hmac
import json
import os
import re
from pathlib import Path
import secrets
import sys
import threading
import tempfile
import time
from typing import Any
import urllib.parse
import uuid
import weakref

from .data_paths import configured_data_dir, desktop_data_dir as _desktop_data_dir


def _resolve_app_data_dir() -> Path:
    override = configured_data_dir()
    if override:
        return override
    # A test process must never initialize or update the desktop registry by default.
    if "pytest" in sys.modules or sys.argv[0].endswith(("unittest", "unittest/__main__.py", "unittest\\__main__.py")):
        import atexit
        isolated = tempfile.TemporaryDirectory(prefix="gamecraft-tests-")
        atexit.register(isolated.cleanup)
        os.environ["GAMECRAFT_DATA_DIR"] = isolated.name
        return Path(isolated.name)
    return _desktop_data_dir()


APP_DATA_DIR = _resolve_app_data_dir()
CONFIG_PATH = APP_DATA_DIR / "config.json"
MAP_DIRECTOR_PATH = APP_DATA_DIR / "map_director.json"
DB_PATH = APP_DATA_DIR / "studio.sqlite3"
SNAPSHOTS_DIR = APP_DATA_DIR / "snapshots"
LOGS_DIR = APP_DATA_DIR / "logs"
SERVER_INFO_PATH = APP_DATA_DIR / "server.json"

_LOCAL_AUTH_TOKEN: str | None = None
_LOCAL_AUTH_LOCK = threading.Lock()
_VITE_DEV_PORTS = frozenset({5173, 5174, 5178})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def get_local_auth_token() -> str:
    """Return per-process local auth token (overridable via GAMECRAFT_AUTH_TOKEN)."""
    env_tok = os.environ.get("GAMECRAFT_AUTH_TOKEN", "").strip()
    if env_tok:
        return env_tok
    global _LOCAL_AUTH_TOKEN
    with _LOCAL_AUTH_LOCK:
        if not _LOCAL_AUTH_TOKEN:
            _LOCAL_AUTH_TOKEN = secrets.token_urlsafe(24)
        return _LOCAL_AUTH_TOKEN


def dev_origins_enabled() -> bool:
    """Only a development checkout may opt into credentialed Vite origins."""
    if getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"):
        return False
    setting = os.environ.get("GAMECRAFT_DEV")
    if setting is not None:
        return setting.strip().lower() in ("1", "true", "yes")
    root = Path(__file__).resolve().parents[2]
    return (root / ".git").exists() and (root / "frontend" / "vite.config.ts").is_file()


def is_allowed_local_origin(origin: str, server_port: int | None = None) -> bool:
    """Allow the local server and the configured development origins."""
    raw = str(origin or "").strip()
    if not raw or raw.lower() == "null":
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return False
    if parsed.scheme != "http":
        return False
    if "@" in parsed.netloc or parsed.path or parsed.query or parsed.fragment or raw != parsed.geturl():
        return False
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    authority = f"[{host}]" if host == "::1" else host
    if port is None or parsed.netloc.lower() != f"{authority}:{port}":
        return False
    allowed_server_port = int(server_port) if server_port and int(server_port) > 0 else 47890
    if port == allowed_server_port:
        return True
    if port in _VITE_DEV_PORTS and host in ("127.0.0.1", "localhost") and dev_origins_enabled():
        return True
    return False


def _extract_cookie_token(cookie_header: str, name: str = "gc_token") -> str:
    if not cookie_header:
        return ""
    for part in cookie_header.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == name:
            return v.strip()
    return ""


def _constant_time_token_ok(candidate: str) -> bool:
    if not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), get_local_auth_token().encode("utf-8"))


def validate_http_token_from_scope(scope: Any) -> bool:
    """Validate X-GameCraft-Token header or gc_token cookie from an ASGI HTTP scope."""
    headers = {
        k.decode("latin-1", errors="ignore").lower(): v.decode("latin-1", errors="ignore").strip()
        for k, v in (scope.get("headers") or ())
    }
    tok = headers.get("x-gamecraft-token", "")
    if tok:
        return _constant_time_token_ok(tok)
    cookie_tok = _extract_cookie_token(headers.get("cookie", ""))
    if cookie_tok and _constant_time_token_ok(cookie_tok):
        return True
    return False


def validate_ws_connection(websocket: Any, server_port: int | None = None) -> tuple[bool, str]:
    """Validate WebSocket Origin (always) and local auth token (for real TCP sockets)."""
    headers = getattr(websocket, "headers", None) or {}
    origin = headers.get("origin")
    if origin is not None:
        if not is_allowed_local_origin(str(origin), server_port=server_port):
            return False, "origin_not_allowed"

    client = getattr(websocket, "client", None)
    client_host = str(getattr(client, "host", "") or "").strip() if client is not None else ""
    if client_host == "testclient":
        return True, "testclient"

    qp = getattr(websocket, "query_params", None) or {}
    tok = str(qp.get("token") or "").strip()
    if tok and _constant_time_token_ok(tok):
        return True, "query_token"

    hdr_tok = str(headers.get("x-gamecraft-token") or "").strip()
    if hdr_tok and _constant_time_token_ok(hdr_tok):
        return True, "header_token"

    cookies = getattr(websocket, "cookies", None) or {}
    cookie_tok = str(cookies.get("gc_token") or "").strip()
    if not cookie_tok:
        cookie_tok = _extract_cookie_token(str(headers.get("cookie") or ""))
    if cookie_tok and _constant_time_token_ok(cookie_tok):
        return True, "cookie_token"

    return False, "missing_or_invalid_token"


def _is_masked_secret(value: Any) -> bool:
    return isinstance(value, str) and "****" in value


def _mask_secret(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not raw:
        return ""
    for prefix in ("sk-", "pk-", "AIza", "ghp_", "gho_", "xox"):
        if raw.startswith(prefix) and len(raw) > len(prefix) + 4:
            return f"{prefix}****{raw[-4:]}"
    if len(raw) >= 8:
        return f"****{raw[-4:]}"
    if len(raw) >= 4:
        return f"****{raw[-2:]}"
    return "****"


_SECRET_NAMES = ("apikey", "token", "secret", "password", "passphrase", "authorization", "privatekey")
_PROXY_NAMES = {"proxy", "httpproxy", "httpsproxy", "socksproxy", "activeproxy", "effectiveproxy"}


def _secret_field(name: str) -> bool:
    return name.endswith(_SECRET_NAMES) or name in ("authorizationheader", "bearer")


def _url_has_credentials(value: str) -> bool:
    try:
        url = urllib.parse.urlsplit(value)
        return "@" in value or bool(url.query or url.fragment)
    except ValueError:
        return True


def _key_masks(keys: list) -> list[str]:
    # Preserve the established display format unless two different keys
    # share a suffix. Distinguish those using a process-local opaque tag.
    by_mask: dict[str, set[str]] = {}
    for key in keys:
        if isinstance(key, str):
            by_mask.setdefault(_mask_secret(key), set()).add(key)

    def mask(key):
        masked = _mask_secret(key)
        if len(by_mask.get(masked, ())) > 1:
            tag = hmac.digest(get_local_auth_token().encode(), key.encode(), "sha256").hex()[:16]
            return f"{masked}#{tag}"
        return masked

    return [mask(key) for key in keys]


def _transform_secrets(value, previous=None, *, restore=False, field=""):
    name = re.sub("[^a-z0-9]", "", field.lower())
    if name.endswith("apikeys") and isinstance(value, list):
        if not restore:
            return _key_masks(value)
        keys = previous if isinstance(previous, list) else []
        by_mask = dict(zip(_key_masks(keys), keys))
        result = []
        for item in value:
            if _is_masked_secret(item):
                if item not in by_mask:
                    raise ValueError("密钥列表已变化，请刷新后再保存。")
                item = by_mask[item]
            result.append(item)
        return result
    if isinstance(value, dict):
        prev = previous if isinstance(previous, dict) else {}
        return {k: _transform_secrets(v, prev.get(k), restore=restore, field=k)
                for k, v in value.items()}
    if isinstance(value, list):
        prior = previous if isinstance(previous, list) else []
        by_id = {v["id"]: v for v in prior if isinstance(v, dict) and isinstance(v.get("id"), str)}

        def before(i, item):
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                return by_id.get(item["id"])
            if name != "customproviders" and i < len(prior):
                return prior[i]
            return None

        return [_transform_secrets(item, before(i, item), restore=restore, field=field)
                for i, item in enumerate(value)]
    if not isinstance(value, str):
        return value
    if _secret_field(name) or name in _PROXY_NAMES or name.endswith("url"):
        if restore and _is_masked_secret(value):
            if not isinstance(previous, str) or _transform_secrets(previous, field=field) != value:
                raise ValueError("密钥占位符已失效，请刷新后再保存。")
            return previous
        if not restore:
            if _secret_field(name):
                return _mask_secret(value)
            if _url_has_credentials(value):
                return "****"
    return value


def _mask_config_secrets(cfg: dict[str, Any]) -> dict[str, Any]:
    return _transform_secrets(cfg)


def _preserve_masked_secrets(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    return _transform_secrets(incoming, existing, restore=True)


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
        try:
            children = sorted(root_dir.iterdir(), key=lambda p: p.stat().st_mtime if p.is_dir() else 0, reverse=True)
        except OSError:
            return
        for d in children:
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


def default_config(registry: dict[str, Any] | None = None) -> dict[str, Any]:
    # Scanning Documents on every config read can block macOS startup on a
    # privacy prompt. Discover projects only before a registry has been saved.
    projects = (registry or {}).get("projects")
    if not isinstance(projects, list) or not projects or not all(
        isinstance(p, dict) and p.get("id") and p.get("root") for p in projects
    ):
        projects = _default_projects()
    return {
        "activeProjectId": projects[0]["id"],
        "projects": projects,
        "projectMemorySettings": {},
        "engine": {
            # "cli_agy" | "cli_codex" | "gemini_api" | "openai_compat" | "custom:<id>"
            "provider": "cli_agy",
            "model": "gemini-helium-high",
            "effort": "high",
            "geminiApiKeys": [],
            "nativeToolsEnabled": False,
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
            "permissionMode": "confirm_write",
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


def _init_godot_starter_skeleton(root: Path, project_name: str) -> None:
    """Create a minimal Godot 4 starter skeleton only when project.godot is absent."""
    project_file = root / "project.godot"
    if project_file.exists():
        return
    safe_name = (
        str(project_name or root.name or "Godot 4 Game")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
        .strip()
        or "Godot 4 Game"
    )
    scenes_dir = root / "scenes"
    scenes_dir.mkdir(parents=True, exist_ok=True)
    main_scene = scenes_dir / "main.tscn"
    if not main_scene.exists():
        main_scene.write_text(
            '[gd_scene format=3]\n\n[node name="Main" type="Node2D"]\n',
            encoding="utf-8",
        )
    project_file.write_text(
        (
            "; Engine configuration file.\n"
            "config_version=5\n\n"
            "[application]\n"
            f'config/name="{safe_name}"\n'
            'run/main_scene="res://scenes/main.tscn"\n'
            'config/features=PackedStringArray("4.3")\n'
        ),
        encoding="utf-8",
    )


_PATH_LOCKS: weakref.WeakValueDictionary[Path, threading.RLock] = weakref.WeakValueDictionary()
_PATH_LOCK_GUARD = threading.Lock()


def _path_lock(path: Path) -> threading.RLock:
    """Share a process-local lock across store instances while the path is in use."""
    key = path.resolve()
    with _PATH_LOCK_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with _path_lock(target):
        tmp = tempfile.NamedTemporaryFile(dir=target.parent, prefix=target.name + ".", suffix=".tmp", delete=False)
        try:
            with tmp:
                if os.name == "posix":
                    os.fchmod(tmp.fileno(), 0o600)
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            for attempt in range(5):
                try:
                    os.replace(tmp.name, target)
                    break
                except PermissionError:
                    if os.name != "nt" or attempt == 4:
                        raise
                    time.sleep(0.01 * (2 ** attempt))
        except BaseException:
            try:
                Path(tmp.name).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        # Persist the rename where directory fsync is supported.
        if os.name == "posix":
            try:
                directory = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            except OSError:
                pass


def _parse_config_object(text: str | bytes) -> dict[str, Any] | None:
    try:
        raw = json.loads(text.decode("utf-8-sig") if isinstance(text, bytes) else text)
    except (ValueError, RecursionError):
        return None
    return raw if isinstance(raw, dict) else None


def _read_config_object(path: Path) -> dict[str, Any] | None:
    """Caller holds the path lock. Only a missing or backed-up file can be reset."""
    try:
        raw = _parse_config_object(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        raise
    except UnicodeDecodeError:
        raw = None
    if raw is not None:
        return raw

    # Recheck the exact bytes being backed up in case another process repaired
    # the file between reads. Never replace the original if backup fails.
    payload = path.read_bytes()
    recovered = _parse_config_object(payload)
    if recovered is not None:
        return recovered
    stamp = time.time_ns()
    backup = path.with_name(f"{path.name}.corrupt.{stamp}")
    while backup.exists():
        stamp += 1
        backup = path.with_name(f"{path.name}.corrupt.{stamp}")
    _atomic_write_bytes(backup, payload)
    return None


class ConfigStore:
    """Thread-safe JSON configuration file store."""

    def __init__(self, path: Path | None = None):
        self.path = path or CONFIG_PATH
        self.map_director_path = self.path.parent / "map_director.json"
        self._lock = _path_lock(self.path)
        self._map_lock = _path_lock(self.map_director_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    def _atomic_write_json(self, target: Path, payload: dict[str, Any]) -> None:
        _atomic_write_bytes(target, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def load(self) -> dict[str, Any]:
        with self._lock:
            raw = _read_config_object(self.path)
            if raw is None:
                return self._save_locked({}, None)
            return _deep_merge(default_config(raw), raw)

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            return self._save_locked(data, _read_config_object(self.path))

    def _save_locked(self, data: dict[str, Any], existing: dict[str, Any] | None) -> dict[str, Any]:
        incoming = _preserve_masked_secrets(existing, data) if existing is not None else data
        merged = _deep_merge(default_config(incoming), incoming)
        if self.path.resolve() == (_desktop_data_dir() / "config.json").resolve():
            # Keep existing historical entries readable, but never activate test fixtures.
            old = existing or {}
            active = merged.get("activeProjectId")
            previous = {(p.get("id"), p.get("root")) for p in old.get("projects") or []}
            temp_root = Path(tempfile.gettempdir()).resolve()
            for entry in merged.get("projects") or []:
                key = entry.get("id"), entry.get("root")
                if key in previous and (key[0] != active or active == old.get("activeProjectId")):
                    continue
                if key[1] and Path(key[1]).expanduser().resolve().is_relative_to(temp_root):
                    raise ValueError("请把临时工程移到固定目录后再打开。测试请指定 GAMECRAFT_DATA_DIR。")
        self._atomic_write_json(self.path, merged)
        return merged

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            existing = _read_config_object(self.path)
            cur = _deep_merge(default_config(existing), existing or {})
            preserved_patch = _preserve_masked_secrets(cur, patch)
            return self._save_locked(_deep_merge(cur, preserved_patch), existing)

    def get_project(self, project_id: str | None = None) -> dict[str, str] | None:
        cfg = self.load()
        explicit_pid = str(project_id).strip() if project_id is not None else ""
        pid = explicit_pid or cfg.get("activeProjectId")
        projects = cfg.get("projects") or []
        for p in projects:
            if p.get("id") == pid:
                return p
        if explicit_pid:
            # Backward-compat for callers passing a unique project name; ambiguous or missing names return None.
            name_matches = [p for p in projects if p.get("name") == explicit_pid]
            if len(name_matches) == 1:
                return name_matches[0]
            return None
        fallback = projects or _default_projects()
        return fallback[0] if fallback else None

    def new_web_project(self, expected_project_id: str) -> dict[str, Any]:
        return self.new_game_project(expected_project_id, "web")

    def new_game_project(self, expected_project_id: str, kind: str, name: str = "") -> dict[str, Any]:
        """Only an explicit selection may create a separate, initially empty workspace."""
        engines = {
            "web": ("Web", "Web 游戏"),
            "roblox": ("Roblox", "Roblox 游戏"),
            "mini_wx": ("WeChat", "微信小游戏"),
            "mini_tt": ("Douyin", "抖音小游戏"),
            "godot": ("Godot", "Godot 4 游戏"),
        }
        if kind not in engines:
            raise ValueError("请选择已支持的游戏引擎。")
        prefix, title = engines[kind]
        with self._lock:
            current = self.load()
            if not expected_project_id or current.get("activeProjectId") != expected_project_id:
                raise ValueError("当前工程已切换，请在新工程中重试。")
            # Isolated QA instances must not create projects in the desktop library.
            base = (
                Path.home() / "AI Games"
                if self.path.resolve() == (_desktop_data_dir() / "config.json").resolve()
                else self.path.parent / "projects"
            )
            if base.is_symlink():
                raise ValueError("默认目录是符号链接，请在工作区手动导入独立工程目录。")
            base = base.resolve()
            if any(
                base.is_relative_to(Path(p["root"]).expanduser().resolve())
                for p in current.get("projects", []) if p.get("root")
            ):
                raise ValueError("默认目录位于已有工程中，请在工作区导入独立工程目录。")
            base.mkdir(parents=True, exist_ok=True)
            root = base / (prefix + "-" + uuid.uuid4().hex[:12])
            root.mkdir(mode=0o700)
            display_name = name.strip() or f"{title} · {root.name[-6:]}"
            try:
                if kind == "godot":
                    _init_godot_starter_skeleton(root, display_name)
                return self.add_project(str(root), display_name, kind)
            except Exception:
                try:
                    if kind == "godot":
                        main_scene = root / "scenes" / "main.tscn"
                        project_file = root / "project.godot"
                        if main_scene.is_file():
                            main_scene.unlink(missing_ok=True)
                        if (root / "scenes").is_dir():
                            try:
                                (root / "scenes").rmdir()
                            except OSError:
                                pass
                        if project_file.is_file():
                            project_file.unlink(missing_ok=True)
                    root.rmdir()  # Never remove a nonempty directory.
                except OSError:
                    pass
                raise

    def add_project(self, root: str, name: str | None = None, kind: str = "roblox") -> dict[str, Any]:
        import uuid as _uuid

        path = Path(root).expanduser().resolve()
        if not path.is_dir():
            raise ValueError(f"Directory does not exist: {path}")
        with self._lock:
            cfg = self.load()
            raw_name = (name or path.name).strip() or "project"
            if kind == "godot" and not (path / "project.godot").exists() and not any(path.iterdir()):
                _init_godot_starter_skeleton(path, raw_name)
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
        """Return config with API keys and sensitive tokens masked for UI transport."""
        source = cfg if cfg is not None else self.load()
        return _mask_config_secrets(source)

    def get_project_memory_settings(self, project_id: str | None) -> dict[str, Any]:
        """Return project-isolated memory settings {enabled, mode} without cross-project inheritance.

        Precedence: projectMemorySettings[projectId] > global memoryMode > global memoryEnabled > default off.
        """
        cfg = self.load()
        pid = str(project_id or "").strip()
        table = cfg.get("projectMemorySettings")
        if pid and isinstance(table, dict) and isinstance(table.get(pid), dict):
            slot = table[pid]
            raw_enabled = slot.get("enabled") if isinstance(slot.get("enabled"), bool) else None
            raw_mode = str(slot.get("mode") or "").strip().lower()
            if raw_enabled is False or raw_mode == "off":
                return {"enabled": False, "mode": "off"}
            if raw_mode in ("on_demand", "auto"):
                return {"enabled": True, "mode": raw_mode}
            if raw_enabled is True:
                return {"enabled": True, "mode": "on_demand"}
        raw_global_enabled = cfg.get("memoryEnabled") if isinstance(cfg.get("memoryEnabled"), bool) else None
        raw_global_mode = str(cfg.get("memoryMode") or "").strip().lower()
        if raw_global_enabled is False or raw_global_mode == "off":
            return {"enabled": False, "mode": "off"}
        if raw_global_mode in ("on_demand", "auto"):
            return {"enabled": True, "mode": raw_global_mode}
        if raw_global_enabled is True:
            return {"enabled": True, "mode": "on_demand"}
        return {"enabled": False, "mode": "off"}

    def set_project_memory_settings(
        self,
        project_id: str,
        *,
        enabled: bool | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        """Persist project-isolated memory settings {enabled, mode} strictly for project_id."""
        pid = str(project_id or "").strip()
        if not pid:
            raise ValueError("projectId is required.")
        if enabled is not None and not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean.")
        norm_mode: str | None = None
        if mode is not None:
            if not isinstance(mode, str):
                raise ValueError("mode must be one of 'off', 'on_demand', 'auto'.")
            norm_mode = mode.strip().lower()
            if norm_mode not in ("off", "on_demand", "auto"):
                raise ValueError(f"Unsupported memory mode: {mode!r} (expected 'off', 'on_demand', or 'auto').")
        with self._lock:
            cur = self.load()
            cur_slot = self.get_project_memory_settings(pid)
            if enabled is False:
                new_enabled, new_mode = False, "off"
            elif norm_mode is not None:
                if norm_mode == "off":
                    new_enabled, new_mode = False, "off"
                else:
                    new_enabled, new_mode = True, norm_mode
            elif enabled is True:
                new_enabled = True
                new_mode = cur_slot["mode"] if cur_slot["mode"] in ("on_demand", "auto") else "on_demand"
            else:
                new_enabled, new_mode = bool(cur_slot["enabled"]), str(cur_slot["mode"])
            table = dict(cur.get("projectMemorySettings") or {}) if isinstance(cur.get("projectMemorySettings"), dict) else {}
            table[pid] = {"enabled": new_enabled, "mode": new_mode}
            cur["projectMemorySettings"] = table
            self.save(cur)
        return {"ok": True, "projectId": pid, "enabled": new_enabled, "mode": new_mode}

    @staticmethod
    def _map_director_entry(data: Any, project_id: str) -> dict[str, Any]:
        default = {
            "referenceImagePath": "",
            "referenceTitle": "",
            "referencePalette": None,
            "referenceCamera": None,
            "cameraBookmarks": [],
        }
        entry = data.get(project_id) if isinstance(data, dict) else None
        return {**default, **entry} if isinstance(entry, dict) else default

    def get_map_director(self, project_id: str) -> dict[str, Any]:
        """Load per-project reference concept art, palette, and locked Studio camera bookmarks."""
        with self._map_lock:
            try:
                raw = json.loads(self.map_director_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError, RecursionError):
                raw = {}
            return self._map_director_entry(raw, project_id)

    def update_map_director(self, project_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        """Atomically update per-project map director state."""
        with self._map_lock:
            all_data = _read_config_object(self.map_director_path) or {}
            cur = self._map_director_entry(all_data, project_id)
            cur.update(patch)
            all_data[project_id] = cur
            self._atomic_write_json(self.map_director_path, all_data)
            return cur
