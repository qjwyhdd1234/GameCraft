"""Cross-platform auto-updater powered by GitCode Releases / version.json / Git pull.

Supports:
- GitCode v5 Releases API (`https://api.gitcode.com/api/v5/repos/{owner}/{repo}/releases`)
- GitCode Raw manifest fallback (`version.json`) when no Release tag exists yet
- GitHub & Gitee URL compatibility as seamless fallbacks
- Real in-place apply & relaunch:
  - Source / Git checkout: `git pull --ff-only` + clean restart
  - Windows frozen `GameCraft.exe`: streaming download -> staging -> detached swap + relaunch
  - macOS frozen `GameCraft.app`: streaming `.dmg`/`.zip` download -> detached `ditto` swap + relaunch
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse
import zipfile

import httpx

from .. import __version__
from ..config import APP_DATA_DIR, bundle_root
from .proxy import build_subprocess_env, create_async_http_client

UPDATES_DIR = APP_DATA_DIR / "updates"


def _safe_version_dirname(raw_ver: str) -> str:
    """Sanitize a remote version tag so it can never escape UPDATES_DIR."""
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "_", (raw_ver or "").strip()).strip("._-")
    if not cleaned or ".." in cleaned:
        cleaned = "latest"
    return f"v{cleaned[:48]}"


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Extract ZIP entries safely while blocking Zip Slip traversal and symlinks."""
    dest_res = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            member_name = info.filename
            if not member_name:
                continue
            # Block symlinks inside archives
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise RuntimeError(f"安全校验失败：安装包包含符号链接 ({member_name})")
            norm = member_name.replace("\\", "/")
            if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
                raise RuntimeError(f"安全校验失败：安装包包含绝对路径 ({member_name})")
            parts = [p for p in norm.split("/") if p not in ("", ".")]
            if any(p == ".." for p in parts):
                raise RuntimeError(f"安全校验失败：安装包包含非法越界路径 ({member_name})")
            target = (dest_res / Path(*parts)).resolve() if parts else dest_res
            if target != dest_res and dest_res not in target.parents:
                raise RuntimeError(f"安全校验失败：解压路径越界 ({member_name})")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if os.name != "nt":
                    perm = (info.external_attr >> 16) & 0o777
                    if perm:
                        try:
                            os.chmod(target, perm)
                        except OSError:
                            pass


def parse_version(raw: str) -> tuple[tuple[int, ...], int, str]:
    """Parse semver-like strings ('v1.2.3', '1.2.3-beta.1') into sortable tuples.

    Returns `(numeric_parts, is_stable_flag, prerelease_tag)` where stable (1) > prerelease (0).
    """
    s = (raw or "").strip()
    if s.lower().startswith("v"):
        s = s[1:]
    if "+" in s:
        s = s.split("+", 1)[0]
    pre = ""
    if "-" in s:
        s, pre = s.split("-", 1)
    nums = [int(m) for m in re.findall(r"\d+", s)]
    if not nums:
        nums = [0]
    while len(nums) < 3:
        nums.append(0)
    tag = pre.lower()
    if not tag:
        stage = 1
    elif re.match(r"^(?:alpha|beta|rc|dev|pre|preview|nightly|canary)(?:[.\-_0-9]|$)", tag):
        stage = 0
    else:
        stage = 2
    return (tuple(nums), stage, tag)


def is_newer_version(remote_ver: str, local_ver: str = __version__) -> bool:
    r_nums, r_stable, r_pre = parse_version(remote_ver)
    l_nums, l_stable, l_pre = parse_version(local_ver)
    max_len = max(len(r_nums), len(l_nums))
    r_pad = r_nums + (0,) * (max_len - len(r_nums))
    l_pad = l_nums + (0,) * (max_len - len(l_nums))
    if r_pad != l_pad:
        return r_pad > l_pad
    if r_stable != l_stable:
        return r_stable > l_stable
    return r_pre > l_pre


def parse_repo_url(raw_url: str) -> dict[str, str] | None:
    """Parse GitCode / GitHub / Gitee HTTPS or SSH repository URLs."""
    url = (raw_url or "").strip()
    if not url:
        return None

    # SSH shorthand: git@gitcode.com:owner/repo.git
    m_ssh = re.match(r"^(?:ssh://)?git@([^:/]+)[:/]([^/]+)/(.+?)(?:\.git)?/?$", url, flags=re.I)
    if m_ssh:
        host = m_ssh.group(1).lower()
        owner = m_ssh.group(2).strip()
        repo = m_ssh.group(3).strip().rstrip("/")
    else:
        if "://" not in url and url.count("/") == 1:
            # Allow shorthand "owner/repo" defaulting to gitcode.com
            url = f"https://gitcode.com/{url}"
        elif "://" not in url:
            url = f"https://{url}"
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        if len(parts) < 2:
            return None
        owner = parts[0]
        repo = re.sub(r"\.git$", "", parts[1], flags=re.I)

    if "gitcode.com" in host:
        provider = "gitcode"
        canonical = f"https://gitcode.com/{owner}/{repo}"
    elif "github.com" in host:
        provider = "github"
        canonical = f"https://github.com/{owner}/{repo}"
    elif "gitee.com" in host:
        provider = "gitee"
        canonical = f"https://gitee.com/{owner}/{repo}"
    else:
        provider = "gitcode"
        canonical = f"https://{host}/{owner}/{repo}"

    return {
        "provider": provider,
        "host": host,
        "owner": owner,
        "repo": repo,
        "canonicalUrl": canonical,
    }


def _read_local_manifest() -> dict[str, Any]:
    for cand in (
        bundle_root() / "version.json",
        Path(__file__).resolve().parents[3] / "version.json",
    ):
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                pass
    return {}


def _source_repo_root() -> Path | None:
    if getattr(sys, "frozen", False):
        return None
    root = Path(__file__).resolve().parents[3]
    if (root / ".git").exists():
        return root
    return None


def _detect_git_origin_url() -> str:
    repo_root = _source_repo_root()
    if not repo_root:
        return ""
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cp = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            **kwargs,
        )
        if cp.returncode == 0:
            raw = cp.stdout.strip()
            # Strip embedded credentials if any
            raw = re.sub(r"^(https?://)[^@/]+@", r"\1", raw)
            return raw
    except Exception:
        pass
    return ""


_DEFAULT_OFFICIAL_REPO_URL = "https://github.com/qjwyhdd1234/GameCraft"

_LEGACY_REPO_URLS = {
    "https://gitcode.com/qjwyhdd/dreamcraft-studio",
    "https://gitcode.com/qjwyhdd/gamecraft",
    "https://github.com/daniubidani-debug/dreamcraft-studio",
}


def resolve_repo_url(configured_url: str = "") -> str:
    manifest_repo = str(_read_local_manifest().get("repo") or "").strip()
    for cand in (
        (configured_url or "").strip(),
        manifest_repo,
        _detect_git_origin_url(),
        _DEFAULT_OFFICIAL_REPO_URL,
    ):
        parsed = parse_repo_url(cand)
        if parsed and parsed["canonicalUrl"].lower() not in _LEGACY_REPO_URLS:
            return parsed["canonicalUrl"]
    return _DEFAULT_OFFICIAL_REPO_URL


def _build_auth_headers(provider: str, token: str) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "User-Agent": f"GameCraft/{__version__}",
    }
    tok = (token or "").strip()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
        if provider == "gitcode":
            headers["PRIVATE-TOKEN"] = tok
    return headers


_NON_INSTALLER_EXTS = (
    ".txt",
    ".json",
    ".sha256",
    ".sha256sum",
    ".sig",
    ".asc",
    ".md",
    ".yml",
    ".yaml",
    ".xml",
    ".csv",
    ".log",
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _provider_display_name(repo_url: str = "") -> str:
    parsed = parse_repo_url(repo_url)
    prov = (parsed or {}).get("provider", "")
    if prov == "github":
        return "GitHub"
    if prov == "gitcode":
        return "GitCode"
    if prov == "gitee":
        return "Gitee"
    return "远程仓库"


def compute_file_sha256(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of a file using streaming reads."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1048576)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def parse_sha256sums(text: str, asset_name: str) -> str:
    """Extract lowercase 64-hex SHA-256 digest for `asset_name` from a `SHA256SUMS.txt` payload."""
    target = Path(asset_name or "").name.strip()
    if not target:
        return ""
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if not m:
            continue
        digest, fname = m.group(1).lower(), Path(m.group(2).strip()).name
        if fname == target:
            return digest
    return ""


def parse_build_manifest_sha256(payload: Any, asset_name: str) -> str:
    """Extract lowercase 64-hex SHA-256 digest for `asset_name` from `build-manifest.json`."""
    target = Path(asset_name or "").name.strip()
    if not target or not isinstance(payload, dict):
        return ""
    artifacts = payload.get("artifacts")
    if isinstance(artifacts, list):
        for item in artifacts:
            if not isinstance(item, dict):
                continue
            if Path(str(item.get("name") or "")).name == target:
                digest = str(item.get("sha256") or "").strip().lower()
                if _SHA256_HEX_RE.match(digest):
                    return digest
    return ""


def find_checksum_assets(assets: list[dict[str, Any]]) -> dict[str, str]:
    """Locate `SHA256SUMS.txt` and `build-manifest.json` download URLs in a release asset list."""
    out = {"checksumUrl": "", "manifestUrl": ""}
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        name = Path(str(asset.get("name") or "")).name.lower()
        url = str(asset.get("browser_download_url") or asset.get("download_url") or "").strip()
        if not url:
            continue
        if name in ("sha256sums.txt", "sha256sums", "checksums.txt") or name.endswith(".sha256") or name.endswith(".sha256sum"):
            if not out["checksumUrl"] or name == "sha256sums.txt":
                out["checksumUrl"] = url
        elif name == "build-manifest.json":
            out["manifestUrl"] = url
    return out


def build_win_update_script(
    *,
    pid: int,
    src_root: Path,
    install_dir: Path,
    next_exe_path: Path,
    orig_exe_path: Path,
    backup_dir: Path,
) -> str:
    """Generate a fail-safe Windows batch updater with pre-copy backup, robocopy exit-code gate, and rollback."""
    rollback_log = backup_dir.parent / "update_rollback.log"
    return (
        "\r\n".join(
            [
                "@echo off",
                "setlocal enableextensions enabledelayedexpansion",
                "chcp 65001 >nul",
                "set /a WAIT_COUNT=0",
                ":waitloop",
                f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul',
                "if not errorlevel 1 (",
                "  set /a WAIT_COUNT+=1",
                "  if !WAIT_COUNT! GEQ 45 goto forcefail",
                "  ping -n 2 127.0.0.1 >nul",
                "  goto waitloop",
                ")",
                f'if exist "{backup_dir}" rmdir /s /q "{backup_dir}" >nul 2>&1',
                f'mkdir "{backup_dir}" >nul 2>&1',
                f'robocopy "{install_dir}" "{backup_dir}" /E /R:2 /W:1 /NFL /NDL /NJH /NJS >nul',
                "if errorlevel 8 goto backupfail",
                f'robocopy "{src_root}" "{install_dir}" /E /R:4 /W:1 /NFL /NDL /NJH /NJS >nul',
                "if errorlevel 8 goto rollback",
                f'if exist "{backup_dir}" rmdir /s /q "{backup_dir}" >nul 2>&1',
                f'start "" "{next_exe_path}"',
                "exit /b 0",
                ":rollback",
                f'echo [%date% %time%] robocopy update failed; restoring backup >> "{rollback_log}"',
                f'robocopy "{backup_dir}" "{install_dir}" /E /R:4 /W:1 /NFL /NDL /NJH /NJS >nul',
                f'start "" "{orig_exe_path}"',
                "exit /b 1",
                ":backupfail",
                f'echo [%date% %time%] pre-update backup failed; aborting without modifying install_dir >> "{rollback_log}"',
                f'start "" "{orig_exe_path}"',
                "exit /b 1",
                ":forcefail",
                f'echo [%date% %time%] timed out waiting for PID {pid} exit >> "{rollback_log}"',
                "exit /b 1",
            ]
        )
        + "\r\n"
    )


def select_platform_asset(
    assets: list[dict[str, Any]],
    platform_name: str = sys.platform,
    machine: str | None = None,
) -> dict[str, Any] | None:
    """Pick best downloadable release asset for the current OS (rejecting metadata files and incompatible CPU arches)."""
    if not assets:
        return None
    import platform as _plat

    if machine is None:
        mach = _plat.machine().lower() if sys.platform == platform_name else ""
    else:
        mach = machine.lower()
    is_arm = "arm" in mach or "aarch64" in mach
    is_x64 = any(k in mach for k in ("x86_64", "amd64", "x64", "i386", "i686"))

    def _score(asset: dict[str, Any]) -> int:
        name = str(asset.get("name") or "").lower()
        url = str(asset.get("browser_download_url") or asset.get("download_url") or "").lower()
        if not url or not name:
            return -999
        # Never treat checksums, build manifests, signatures, or text notes as installers
        if name.endswith(_NON_INSTALLER_EXTS) or any(
            k in name for k in ("sha256sum", "checksum", "build-manifest")
        ):
            return -999
        if platform_name == "win32":
            if any(k in name for k in ("mac", "darwin", "dmg", "arm64", "m4", "linux", "appimage")):
                return -100
            if ("win" in name or "windows" in name) and name.endswith(".zip"):
                return 100
            if name.endswith(".exe"):
                return 90
            if name.endswith(".zip"):
                return 50
            return -10
        if platform_name == "darwin":
            if any(k in name for k in ("win", "windows", ".exe", "linux", "appimage")):
                return -100
            is_universal = "universal" in name
            has_arm_tag = any(k in name for k in ("arm64", "aarch64", "m4", "apple"))
            has_x64_tag = any(k in name for k in ("x86_64", "x64", "amd64", "intel"))
            arch_match = is_universal or (is_arm and has_arm_tag) or (is_x64 and has_x64_tag)
            arch_mismatch = not is_universal and (
                (is_arm and has_x64_tag and not has_arm_tag)
                or (is_x64 and has_arm_tag and not has_x64_tag)
            )
            if arch_mismatch:
                return -100
            bonus = 10 if arch_match else 0
            if name.endswith(".dmg") and (has_arm_tag or has_x64_tag or is_universal or "mac" in name or "darwin" in name):
                return 110 + bonus
            if name.endswith(".dmg"):
                return 100 + bonus
            if name.endswith(".zip") and (has_arm_tag or has_x64_tag or is_universal or "mac" in name or "darwin" in name):
                return 90 + bonus
            if name.endswith(".zip"):
                return 40 + bonus
            return -10
        if "linux" in name and name.endswith((".appimage", ".tar.gz", ".tgz", ".deb", ".rpm", ".zip")):
            return 80
        return -10

    ranked = sorted(assets, key=_score, reverse=True)
    if ranked and _score(ranked[0]) > 0:
        return ranked[0]
    return None


def _determine_apply_mode(asset_name: str, download_url: str, *, is_source_archive: bool = False) -> str:
    is_frozen = bool(getattr(sys, "frozen", False))
    if not is_frozen and _source_repo_root() is not None:
        return "git_pull"
    if is_frozen and is_source_archive:
        # Never overwrite a frozen binary app directory with a raw Git source archive zip!
        return "browser"
    lower = (asset_name or download_url or "").lower()
    if sys.platform == "win32":
        if lower.endswith(".zip"):
            return "windows_zip"
        if lower.endswith(".exe"):
            return "windows_exe"
    elif sys.platform == "darwin":
        if lower.endswith(".dmg"):
            return "macos_dmg"
        if lower.endswith(".zip"):
            return "macos_zip"
    return "browser"


async def check_for_updates(
    *,
    repo_url: str = "",
    token: str = "",
    branch: str = "main",
    include_prerelease: bool = False,
) -> dict[str, Any]:
    """Query GitCode (or GitHub/Gitee) Releases first, falling back cleanly to raw `version.json`."""
    resolved_url = resolve_repo_url(repo_url)
    base_res: dict[str, Any] = {
        "ok": False,
        "currentVersion": __version__,
        "latestVersion": __version__,
        "hasUpdate": False,
        "source": "",
        "repoUrl": resolved_url,
        "releaseName": "",
        "releaseNotes": "",
        "publishedAt": "",
        "releaseUrl": resolved_url,
        "assetName": "",
        "assetSize": 0,
        "downloadUrl": "",
        "checksumUrl": "",
        "manifestUrl": "",
        "expectedSha256": "",
        "applyMode": "git_pull" if _source_repo_root() else "browser",
        "platform": sys.platform,
        "isFrozen": bool(getattr(sys, "frozen", False)),
        "checkedAt": int(time.time()),
        "error": "",
    }
    if not resolved_url:
        base_res["error"] = "未配置 GitCode 仓库地址，请先在设置中填写仓库地址或关联 Git 远程。"
        return base_res

    parsed = parse_repo_url(resolved_url)
    if not parsed:
        base_res["error"] = f"仓库地址格式无效：{resolved_url}"
        return base_res

    provider = parsed["provider"]
    owner = parsed["owner"]
    repo = parsed["repo"]
    canonical = parsed["canonicalUrl"]
    headers = _build_auth_headers(provider, token)
    params = {"access_token": token.strip()} if (provider in ("gitcode", "gitee") and token.strip()) else {}

    last_err = ""
    async with create_async_http_client(timeout=14.0, target_url=canonical, follow_redirects=True) as client:
        # 1. Try Releases API
        release_urls: list[str] = []
        if provider == "gitcode":
            release_urls = [
                f"https://api.gitcode.com/api/v5/repos/{owner}/{repo}/releases/latest",
                f"https://api.gitcode.com/api/v5/repos/{owner}/{repo}/releases",
            ]
        elif provider == "github":
            release_urls = [
                f"https://api.github.com/repos/{owner}/{repo}/releases/latest",
                f"https://api.github.com/repos/{owner}/{repo}/releases",
            ]
        elif provider == "gitee":
            release_urls = [
                f"https://gitee.com/api/v5/repos/{owner}/{repo}/releases/latest",
                f"https://gitee.com/api/v5/repos/{owner}/{repo}/releases",
            ]

        release_obj: dict[str, Any] | None = None
        for rurl in release_urls:
            try:
                resp = await client.get(rurl, headers=headers, params=params)
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}"
                    continue
                payload = resp.json()
                if isinstance(payload, dict) and payload.get("tag_name"):
                    if not payload.get("draft") and (include_prerelease or not payload.get("prerelease")):
                        release_obj = payload
                        break
                elif isinstance(payload, list):
                    for item in payload:
                        if not isinstance(item, dict) or not item.get("tag_name"):
                            continue
                        if item.get("draft"):
                            continue
                        if not include_prerelease and item.get("prerelease"):
                            continue
                        release_obj = item
                        break
                    if release_obj:
                        break
            except Exception as exc:
                last_err = str(exc)

        if release_obj:
            tag = str(release_obj.get("tag_name") or "").strip()
            latest_ver = tag.lstrip("vV") or __version__
            assets = release_obj.get("assets") if isinstance(release_obj.get("assets"), list) else []
            picked = select_platform_asset(assets, sys.platform)
            checksum_refs = find_checksum_assets(assets)
            asset_name = str(picked.get("name") or "") if picked else ""
            asset_size = int(picked.get("size") or 0) if picked else 0
            dl_url = str(picked.get("browser_download_url") or picked.get("download_url") or "") if picked else ""
            picked_digest = str((picked or {}).get("digest") or (picked or {}).get("sha256") or "").strip()
            if picked_digest.lower().startswith("sha256:"):
                picked_digest = picked_digest.split(":", 1)[1].strip()
            expected_sha = picked_digest.lower() if _SHA256_HEX_RE.match(picked_digest) else ""
            is_src_archive = False
            if not dl_url and tag:
                dl_url = f"{canonical}/archive/refs/tags/{tag}.zip"
                asset_name = f"{repo}-{tag}.zip"
                is_src_archive = True
            rel_html = str(release_obj.get("html_url") or f"{canonical}/releases")
            return {
                **base_res,
                "ok": True,
                "latestVersion": latest_ver,
                "hasUpdate": is_newer_version(latest_ver, __version__),
                "source": f"{provider}_release",
                "releaseName": str(release_obj.get("name") or tag),
                "releaseNotes": str(release_obj.get("body") or "").strip(),
                "publishedAt": str(release_obj.get("published_at") or release_obj.get("created_at") or ""),
                "releaseUrl": rel_html,
                "assetName": asset_name,
                "assetSize": asset_size,
                "downloadUrl": dl_url,
                "checksumUrl": checksum_refs["checksumUrl"],
                "manifestUrl": checksum_refs["manifestUrl"],
                "expectedSha256": expected_sha,
                "applyMode": _determine_apply_mode(asset_name, dl_url, is_source_archive=is_src_archive),
                "error": "",
            }

        # 2. Fallback to raw version.json manifest (works even before first Release tag is published)
        branches = [branch.strip() or "main"]
        if "master" not in branches:
            branches.append("master")
        raw_urls: list[tuple[str, dict[str, str]]] = []
        for br in branches:
            if provider == "gitcode":
                raw_urls.append((f"https://api.gitcode.com/api/v5/repos/{owner}/{repo}/raw/version.json", {**params, "ref": br}))
                raw_urls.append((f"https://raw.gitcode.com/{owner}/{repo}/raw/{br}/version.json", {}))
            elif provider == "github":
                raw_urls.append((f"https://raw.githubusercontent.com/{owner}/{repo}/{br}/version.json", {}))
            elif provider == "gitee":
                raw_urls.append((f"https://gitee.com/{owner}/{repo}/raw/{br}/version.json", {}))

        for murl, mparams in raw_urls:
            try:
                resp = await client.get(murl, headers=headers, params=mparams)
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}"
                    continue
                data = resp.json()
                if isinstance(data, dict) and data.get("version"):
                    latest_ver = str(data["version"]).strip().lstrip("vV")
                    dl_url = str(data.get("downloadUrl") or f"{canonical}/releases")
                    return {
                        **base_res,
                        "ok": True,
                        "latestVersion": latest_ver,
                        "hasUpdate": is_newer_version(latest_ver, __version__),
                        "source": f"{provider}_manifest",
                        "releaseName": f"v{latest_ver}",
                        "releaseNotes": str(data.get("notes") or "").strip(),
                        "publishedAt": str(data.get("publishedAt") or ""),
                        "releaseUrl": f"{canonical}/releases",
                        "assetName": "",
                        "assetSize": 0,
                        "downloadUrl": dl_url,
                        "applyMode": "git_pull" if _source_repo_root() else "browser",
                        "error": "",
                    }
            except Exception as exc:
                last_err = str(exc)

    base_res["error"] = f"无法从 {canonical} 获取版本信息（{last_err or '网络不可达或仓库尚未发布版本'}）"
    return base_res


class UpdateManager:
    """Thread-safe stateful updater coordinating check, background download, staging, and restart."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._apply_lock: asyncio.Lock | None = None
        self._task: asyncio.Task | None = None
        self._shutdown_hook: Callable[[], None] | None = None
        self._state: dict[str, Any] = {
            "status": "idle",  # idle | checking | available | up_to_date | downloading | applying | ready_to_restart | restarting | error
            "currentVersion": __version__,
            "progressPct": 0,
            "downloadedBytes": 0,
            "totalBytes": 0,
            "message": "",
            "error": "",
            "checkResult": None,
            "downloadedPath": "",
            "stagedDir": "",
            "verifiedSha256": "",
            "canRestart": False,
        }

    def set_shutdown_hook(self, hook: Callable[[], None] | None) -> None:
        """Register a graceful desktop/server shutdown callback invoked before updater process exit."""
        with self._lock:
            self._shutdown_hook = hook

    def get_state(self, configured_repo_url: str = "") -> dict[str, Any]:
        with self._lock:
            snap = dict(self._state)
            snap["currentVersion"] = __version__
            snap["resolvedRepoUrl"] = resolve_repo_url(configured_repo_url)
            snap["platform"] = sys.platform
            snap["isFrozen"] = bool(getattr(sys, "frozen", False))
            snap["isGitRepo"] = _source_repo_root() is not None
            return snap

    def _set(self, **patch: Any) -> None:
        with self._lock:
            self._state.update(patch)

    async def check(self, updater_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = updater_cfg or {}
        prov_label = _provider_display_name(resolve_repo_url(str(cfg.get("repoUrl") or "")))
        self._set(status="checking", message=f"正在连接 {prov_label} 检查新版本…", error="")
        res = await check_for_updates(
            repo_url=str(cfg.get("repoUrl") or ""),
            token=str(cfg.get("token") or ""),
            branch=str(cfg.get("branch") or "main"),
            include_prerelease=bool(cfg.get("includePrerelease", False)),
        )
        if not res["ok"]:
            self._set(
                status="error",
                checkResult=res,
                error=res["error"],
                message=res["error"],
            )
        elif res["hasUpdate"]:
            self._set(
                status="available",
                checkResult=res,
                error="",
                message=f"发现新版本 v{res['latestVersion']}（当前 v{__version__}）",
            )
        else:
            self._set(
                status="up_to_date",
                checkResult=res,
                error="",
                message=f"已是最新版本 v{__version__}",
            )
        return self.get_state(str(cfg.get("repoUrl") or ""))

    async def start_apply(self, updater_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = updater_cfg or {}
        if self._apply_lock is None:
            self._apply_lock = asyncio.Lock()
        async with self._apply_lock:
            with self._lock:
                if self._task is not None and not self._task.done():
                    return self.get_state(str(cfg.get("repoUrl") or ""))
                check_res = self._state.get("checkResult")
            if not isinstance(check_res, dict) or not check_res.get("ok"):
                await self.check(cfg)
                with self._lock:
                    check_res = self._state.get("checkResult")

            if not isinstance(check_res, dict) or not check_res.get("ok"):
                return self.get_state(str(cfg.get("repoUrl") or ""))

            with self._lock:
                if self._task is not None and not self._task.done():
                    return self.get_state(str(cfg.get("repoUrl") or ""))
                self._task = asyncio.create_task(self._run_apply_pipeline(check_res, cfg))
            return self.get_state(str(cfg.get("repoUrl") or ""))

    def cancel_apply(self, repo_url: str = "") -> dict[str, Any]:
        """Cancel an in-progress update download/apply task cleanly."""
        with self._lock:
            task = self._task
            has_upd = bool((self._state.get("checkResult") or {}).get("hasUpdate"))
        if task is not None and not task.done():
            task.cancel()
        self._set(
            status="available" if has_upd else "idle",
            progressPct=0,
            downloadedBytes=0,
            error="",
            canRestart=False,
            message="已手动取消更新下载。",
        )
        return self.get_state(repo_url)

    async def _fetch_text_following_safe_redirects(
        self,
        url: str,
        headers: dict[str, str],
    ) -> str:
        async with create_async_http_client(
            timeout=httpx.Timeout(15.0, read=30.0),
            target_url=url,
            follow_redirects=False,
        ) as client:
            cur_url = url
            cur_headers = dict(headers)
            origin_host = urlparse(url).netloc.lower()
            for _ in range(6):
                resp = await client.get(cur_url, headers=cur_headers)
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                    nxt = resp.headers["location"]
                    if nxt.startswith("/"):
                        pu = urlparse(cur_url)
                        nxt = f"{pu.scheme}://{pu.netloc}{nxt}"
                    if urlparse(nxt).netloc.lower() != origin_host:
                        cur_headers = {"User-Agent": cur_headers.get("User-Agent", "GameCraft-Updater/1.0")}
                    cur_url = nxt
                    continue
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                return resp.text
        raise RuntimeError("校验清单重定向次数过多。")

    async def _resolve_expected_sha256(
        self,
        check_res: dict[str, Any],
        asset_name: str,
        headers: dict[str, str],
    ) -> str:
        direct = str(check_res.get("expectedSha256") or "").strip().lower()
        if direct.startswith("sha256:"):
            direct = direct.split(":", 1)[1].strip()
        if _SHA256_HEX_RE.match(direct):
            return direct

        checksum_url = str(check_res.get("checksumUrl") or "").strip()
        if checksum_url:
            try:
                text = await self._fetch_text_following_safe_redirects(checksum_url, headers)
                digest = parse_sha256sums(text, asset_name)
                if digest:
                    return digest
            except Exception:
                pass

        manifest_url = str(check_res.get("manifestUrl") or "").strip()
        if manifest_url:
            try:
                text = await self._fetch_text_following_safe_redirects(manifest_url, headers)
                digest = parse_build_manifest_sha256(json.loads(text), asset_name)
                if digest:
                    return digest
            except Exception:
                pass

        return ""

    async def _run_apply_pipeline(self, check_res: dict[str, Any], cfg: dict[str, Any]) -> None:
        apply_mode = str(check_res.get("applyMode") or "browser")
        latest_ver = str(check_res.get("latestVersion") or "latest")
        dl_url = str(check_res.get("downloadUrl") or "")
        asset_name = str(check_res.get("assetName") or f"GameCraft-{latest_ver}.zip")
        token = str(cfg.get("token") or "")
        repo_url = str(check_res.get("repoUrl") or cfg.get("repoUrl") or "")
        prov_label = _provider_display_name(resolve_repo_url(repo_url))
        tmp_file: Path | None = None

        try:
            if apply_mode == "git_pull":
                await self._apply_git_pull(str(cfg.get("branch") or "main"), repo_url=repo_url)
                return

            if not dl_url or apply_mode == "browser":
                self._set(
                    status="available",
                    message=f"请在浏览器打开 {prov_label} 发布页下载安装包。",
                    canRestart=False,
                )
                return

            self._set(
                status="downloading",
                progressPct=0,
                downloadedBytes=0,
                totalBytes=int(check_res.get("assetSize") or 0),
                message=f"正在下载 {asset_name}…",
                error="",
                canRestart=False,
            )

            UPDATES_DIR.mkdir(parents=True, exist_ok=True)
            updates_root = UPDATES_DIR.resolve()
            target_dir = (updates_root / _safe_version_dirname(latest_ver)).resolve()
            if updates_root not in target_dir.parents:
                raise RuntimeError("更新版本号路径安全校验失败。")
            target_dir.mkdir(parents=True, exist_ok=True)
            safe_name = re.sub(r"[^\w.\-()\u4e00-\u9fff]+", "_", Path(asset_name).name or f"GameCraft-{latest_ver}.zip")
            dst_file = target_dir / safe_name
            tmp_file = dst_file.with_suffix(dst_file.suffix + ".part")

            parsed = parse_repo_url(str(check_res.get("repoUrl") or ""))
            headers = _build_auth_headers(parsed["provider"] if parsed else "gitcode", token)

            async with create_async_http_client(
                timeout=httpx.Timeout(20.0, read=120.0),
                target_url=dl_url,
                follow_redirects=False,
            ) as client:
                cur_url = dl_url
                cur_headers = dict(headers)
                origin_host = urlparse(dl_url).netloc.lower()
                for _redir in range(6):
                    async with client.stream("GET", cur_url, headers=cur_headers) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                            nxt = resp.headers["location"]
                            if nxt.startswith("/"):
                                pu = urlparse(cur_url)
                                nxt = f"{pu.scheme}://{pu.netloc}{nxt}"
                            # Strip private auth tokens when redirected to third-party OSS/S3 CDN
                            if urlparse(nxt).netloc.lower() != origin_host:
                                cur_headers = {"User-Agent": cur_headers.get("User-Agent", "GameCraft-Updater/1.0")}
                            cur_url = nxt
                            continue
                        if resp.status_code != 200:
                            raise RuntimeError(f"下载失败：HTTP {resp.status_code}")
                        total = int(resp.headers.get("Content-Length") or check_res.get("assetSize") or 0)
                        done = 0
                        with open(tmp_file, "wb") as fh:
                            async for chunk in resp.aiter_bytes(chunk_size=131072):
                                if not chunk:
                                    continue
                                fh.write(chunk)
                                done += len(chunk)
                                pct = int(min(99, round(done * 100 / total))) if total > 0 else 0
                                self._set(
                                    downloadedBytes=done,
                                    totalBytes=total,
                                    progressPct=pct,
                                    message=f"正在下载 {asset_name} ({done / 1048576:.1f} MB)",
                                )
                        break
                else:
                    raise RuntimeError("下载重定向次数过多。")

            if not tmp_file.is_file() or tmp_file.stat().st_size < 1024:
                raise RuntimeError("下载的安装包为空或损坏。")

            self._set(status="applying", progressPct=99, message="正在校验安装包 SHA-256 完整性…")
            actual_sha256 = await asyncio.to_thread(compute_file_sha256, tmp_file)
            expected_sha256 = await self._resolve_expected_sha256(check_res, asset_name, headers)
            allow_unverified = str(os.environ.get("GAMECRAFT_ALLOW_UNVERIFIED_UPDATE", "")).strip().lower() in (
                "1",
                "true",
                "yes",
            )
            if not expected_sha256:
                if not allow_unverified:
                    raise RuntimeError("发布缺少 SHA-256 校验清单（SHA256SUMS.txt / build-manifest.json），已拒绝安装未校验安装包。")
            elif actual_sha256 != expected_sha256:
                raise RuntimeError(
                    f"安装包 SHA-256 校验失败（预期 {expected_sha256[:12]}…，实际 {actual_sha256[:12]}…），已中止更新。"
                )

            tmp_file.replace(dst_file)

            staged_dir = ""
            if dst_file.suffix.lower() == ".zip":
                self._set(status="applying", progressPct=99, message="正在解压已校验的更新包…")
                if not zipfile.is_zipfile(dst_file):
                    raise RuntimeError("下载的文件不是有效的 ZIP 安装包。")
                stage_path = (target_dir / "staged").resolve()
                if updates_root not in stage_path.parents:
                    raise RuntimeError("解压暂存目录安全校验失败。")
                if stage_path.exists():
                    shutil.rmtree(stage_path, ignore_errors=True)
                stage_path.mkdir(parents=True, exist_ok=True)
                _safe_extract_zip(dst_file, stage_path)
                staged_dir = str(stage_path)

            self._set(
                status="ready_to_restart",
                progressPct=100,
                downloadedPath=str(dst_file),
                stagedDir=staged_dir,
                verifiedSha256=actual_sha256 if expected_sha256 else "",
                canRestart=True,
                message=f"v{latest_ver} 已通过完整性校验，点击「立即重启生效」完成更新。",
            )
        except asyncio.CancelledError:
            if tmp_file is not None and tmp_file.exists():
                try:
                    tmp_file.unlink()
                except OSError:
                    pass
            has_upd = bool(check_res.get("hasUpdate"))
            self._set(
                status="available" if has_upd else "idle",
                progressPct=0,
                downloadedBytes=0,
                error="",
                canRestart=False,
                message="已手动取消更新下载。",
            )
            raise
        except Exception as exc:
            if tmp_file is not None and tmp_file.exists():
                try:
                    tmp_file.unlink()
                except OSError:
                    pass
            self._set(status="error", error=str(exc), message=f"更新失败：{exc}", canRestart=False)

    async def _apply_git_pull(self, branch: str, repo_url: str = "") -> None:
        repo_root = _source_repo_root()
        if not repo_root:
            raise RuntimeError("当前运行环境不是 Git 源码目录。")
        prov_label = _provider_display_name(resolve_repo_url(repo_url))
        self._set(status="applying", progressPct=30, message=f"正在从 {prov_label} 拉取最新代码 (git pull)…")

        def _do_pull() -> tuple[bool, str]:
            kwargs: dict[str, Any] = {}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            st = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                **kwargs,
            )
            if st.stdout.strip():
                return False, "当前源码目录存在未提交的本地修改，已中止自动拉取以防覆盖。"
            cp = subprocess.run(
                ["git", "pull", "--ff-only", "origin", branch or "main"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=build_subprocess_env(),
                timeout=45,
                **kwargs,
            )
            if cp.returncode != 0:
                return False, (cp.stderr or cp.stdout or "git pull 失败").strip()[:280]
            return True, (cp.stdout or "已同步最新代码").strip()[:200]

        ok, info = await asyncio.to_thread(_do_pull)
        if not ok:
            raise RuntimeError(info)

        self._set(
            status="ready_to_restart",
            progressPct=100,
            canRestart=True,
            message=f"代码已同步：{info}。点击「立即重启生效」。",
        )

    def trigger_restart_and_apply(self) -> dict[str, Any]:
        """Spawn detached OS-specific updater/relauncher script and schedule clean self-exit."""
        with self._lock:
            if not self._state.get("canRestart"):
                return {"ok": False, "error": "尚无已就绪的待安装更新。"}
            check_res = self._state.get("checkResult") or {}
            apply_mode = str(check_res.get("applyMode") or "")
            dl_raw = str(self._state.get("downloadedPath") or "").strip()
            staged_raw = str(self._state.get("stagedDir") or "").strip()
            verified_sha = str(self._state.get("verifiedSha256") or "").strip()
            shutdown_hook = self._shutdown_hook
            dl_path = Path(dl_raw) if dl_raw else None
            staged_dir = Path(staged_raw) if staged_raw else None
            self._state["status"] = "restarting"
            self._state["message"] = "正在应用更新并重启 GameCraft…"

        pid = os.getpid()
        UPDATES_DIR.mkdir(parents=True, exist_ok=True)
        launched = False

        if apply_mode == "git_pull":
            repo_root = _source_repo_root()
            entry = (repo_root / "gamecraft_entry.py") if repo_root else None
            if entry and entry.is_file():
                if sys.platform == "win32":
                    bat = UPDATES_DIR / "relaunch_source.cmd"
                    # Use ping delay instead of timeout.exe (timeout.exe fails immediately under DETACHED_PROCESS!)
                    bat.write_text(
                        f'@echo off\r\nchcp 65001 >nul\r\nping -n 3 127.0.0.1 >nul\r\nstart "" "{sys.executable}" "{entry}"\r\n',
                        encoding="utf-8",
                    )
                    subprocess.Popen(
                        ["cmd.exe", "/c", str(bat)],
                        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    launched = True
                else:
                    sh = UPDATES_DIR / "relaunch_source.sh"
                    sh.write_text(
                        f"#!/usr/bin/env bash\nsleep 2\nnohup {shlex.quote(sys.executable)} {shlex.quote(str(entry))} >/dev/null 2>&1 &\n",
                        encoding="utf-8",
                    )
                    os.chmod(sh, 0o755)
                    subprocess.Popen(["bash", str(sh)], start_new_session=True)
                    launched = True

        elif apply_mode == "windows_zip" and sys.platform == "win32" and staged_dir is not None and staged_dir.is_dir():
            exe_path = Path(sys.executable).resolve()
            install_dir = exe_path.parent
            # Locate root containing GameCraft.exe or a legacy executable inside staged zip; refuse to overwrite binary dir with source zip!
            src_root: Path | None = None
            target_exe_name = exe_path.name
            for cand_exe in staged_dir.rglob("*.exe"):
                low_name = cand_exe.name.lower()
                if "gamecraft" in low_name or "造梦工坊" in cand_exe.name or "dreamcraft" in low_name:
                    src_root = cand_exe.parent
                    target_exe_name = cand_exe.name
                    break
            if src_root is None:
                return {"ok": False, "error": "解压后的更新包不含可执行文件（GameCraft.exe），已中止覆盖以保护当前程序。"}
            next_exe_path = install_dir / target_exe_name
            backup_dir = UPDATES_DIR / f"rollback_backup_{pid}"
            bat = UPDATES_DIR / "apply_win_update.cmd"
            bat.write_text(
                build_win_update_script(
                    pid=pid,
                    src_root=src_root,
                    install_dir=install_dir,
                    next_exe_path=next_exe_path,
                    orig_exe_path=exe_path,
                    backup_dir=backup_dir,
                ),
                encoding="utf-8",
            )
            subprocess.Popen(
                ["cmd.exe", "/c", str(bat)],
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            launched = True

        elif apply_mode == "windows_exe" and sys.platform == "win32" and dl_path is not None and dl_path.is_file():
            subprocess.Popen(
                [str(dl_path)],
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            launched = True

        elif apply_mode == "macos_dmg" and sys.platform == "darwin" and dl_path is not None and dl_path.is_file():
            # Locate current .app bundle if running frozen
            cur_app = "/Applications/GameCraft.app"
            exe_parts = Path(sys.executable).resolve().parts
            for idx, part in enumerate(exe_parts):
                if part.endswith(".app"):
                    cur_app = str(Path(*exe_parts[: idx + 1]))
                    break
            q_dl = shlex.quote(str(dl_path))
            q_app = shlex.quote(cur_app)
            q_tmp_app = shlex.quote(cur_app + ".new")
            q_bak_app = shlex.quote(cur_app + ".bak")
            sh = UPDATES_DIR / "apply_mac_dmg.sh"
            sh.write_text(
                "\n".join(
                    [
                        "#!/usr/bin/env bash",
                        "set -euo pipefail",
                        f"while kill -0 {pid} 2>/dev/null; do sleep 0.5; done",
                        'MNT="$(mktemp -d /tmp/gamecraft_upd.XXXXXX)"',
                        'cleanup() { hdiutil detach "$MNT" -quiet 2>/dev/null || true; rmdir "$MNT" 2>/dev/null || true; }',
                        "trap cleanup EXIT",
                        f'hdiutil attach {q_dl} -mountpoint "$MNT" -nobrowse -quiet',
                        'SRC_APP="$(find "$MNT" -maxdepth 2 -name "*.app" | head -n 1)"',
                        'if [[ -n "$SRC_APP" ]]; then',
                        f"  rm -rf {q_tmp_app} {q_bak_app}",
                        f'  ditto "$SRC_APP" {q_tmp_app}',
                        *(
                            [f"  xattr -cr {q_tmp_app} || true"]
                            if verified_sha
                            else []
                        ),
                        f'  if [[ -d {q_app} ]]; then mv {q_app} {q_bak_app}; fi',
                        f"  if mv {q_tmp_app} {q_app}; then",
                        f"    rm -rf {q_bak_app}",
                        "  else",
                        f"    if [[ -d {q_bak_app} ]]; then mv {q_bak_app} {q_app}; fi",
                        "    exit 1",
                        "  fi",
                        "fi",
                        f"open {q_app}",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            os.chmod(sh, 0o755)
            subprocess.Popen(["bash", str(sh)], start_new_session=True)
            launched = True

        elif apply_mode == "macos_zip" and sys.platform == "darwin" and staged_dir is not None and staged_dir.is_dir():
            subprocess.Popen(["open", str(staged_dir)], start_new_session=True)
            self._set(
                status="ready_to_restart",
                message=f"已解压新版到 {staged_dir}，请在访达中完成升级。",
            )
            return {"ok": True, "restarting": False, "message": f"已解压新版到 {staged_dir}，请在访达中双击脚本完成升级。"}

        if not launched:
            self._set(
                status="ready_to_restart",
                message="未能启动自动安装器，请前往下载目录手动覆盖安装。",
            )
            return {"ok": False, "restarting": False, "error": f"当前模式 ({apply_mode or 'unknown'}) 未找到可启动的更新安装目标。"}

        def _graceful_exit() -> None:
            time.sleep(0.7)
            if shutdown_hook is not None:
                try:
                    shutdown_hook()
                except Exception:
                    pass
            else:
                try:
                    if hasattr(signal, "SIGTERM"):
                        os.kill(os.getpid(), signal.SIGTERM)
                except Exception:
                    pass
            # Bounded grace period so FastAPI lifespan/tray cleanup runs before forced exit
            time.sleep(4.0)
            os._exit(0)

        threading.Thread(target=_graceful_exit, daemon=True, name="GAS-UpdateExit").start()
        return {"ok": True, "restarting": True, "message": "正在重启并应用更新…"}


_UPDATER_SINGLETON = UpdateManager()


def get_update_manager() -> UpdateManager:
    return _UPDATER_SINGLETON
