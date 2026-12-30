"""Package a ready-to-transfer macOS Apple Silicon (M4) zip bundle from Windows."""

from __future__ import annotations

import os
from pathlib import Path
import time
import zipfile

ROOT = Path(__file__).resolve().parent.parent
OUT_ZIP = ROOT / "dist-mac" / "GameCraft-macOS-M4安装包.zip"
TOP_PREFIX = "GameCraft-macOS-M4"

SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", "node_modules", ".venv", ".venv-mac", ".tmp", "tests"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".egg-info"}
EXEC_SUFFIXES = {".sh", ".command"}


def _enforce_lf(path: Path) -> bytes:
    raw = path.read_bytes()
    if b"\r\n" in raw or b"\r" in raw:
        raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        path.write_bytes(raw)
    return raw


def _write_zip_entry(zf: zipfile.ZipFile, arcname: str, data: bytes, *, executable: bool = False, mtime: float | None = None) -> None:
    tm = time.localtime(mtime if mtime is not None else time.time())
    zi = zipfile.ZipInfo(arcname, date_time=(tm.tm_year, tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec))
    zi.create_system = 3  # Unix POSIX so macOS Archive Utility honors executable bits
    zi.compress_type = zipfile.ZIP_DEFLATED
    mode = 0o100755 if executable else 0o100644
    zi.external_attr = (mode & 0xFFFF) << 16
    zf.writestr(zi, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)


def _add_file(zf: zipfile.ZipFile, src: Path, rel_in_bundle: str) -> None:
    is_exec = src.suffix.lower() in EXEC_SUFFIXES
    if is_exec or src.suffix.lower() in {".yml", ".yaml"}:
        data = _enforce_lf(src)
    else:
        data = src.read_bytes()
    arcname = f"{TOP_PREFIX}/{rel_in_bundle.replace(os.sep, '/')}"
    _write_zip_entry(zf, arcname, data, executable=is_exec, mtime=src.stat().st_mtime)


def _add_tree(zf: zipfile.ZipFile, src_dir: Path, dst_rel_root: str) -> int:
    count = 0
    for p in sorted(src_dir.rglob("*")):
        if p.is_dir():
            continue
        rel = p.relative_to(src_dir)
        if any(part in SKIP_DIR_NAMES or part.endswith(".egg-info") for part in rel.parts):
            continue
        if p.suffix.lower() in SKIP_SUFFIXES:
            continue
        _add_file(zf, p, f"{dst_rel_root}/{rel.as_posix()}")
        count += 1
    return count


def build_bundle() -> Path:
    icns = ROOT / "assets" / "gamecraft.icns"
    if not icns.is_file() or icns.read_bytes()[:4] != b"icns":
        raise RuntimeError(f"Missing or invalid Apple .icns icon: {icns}")

    frontend_dist = ROOT / "frontend" / "dist"
    if not (frontend_dist / "index.html").is_file():
        raise RuntimeError(f"Prebuilt frontend missing: {frontend_dist / 'index.html'}")

    # Normalize LF on local scripts first
    for script in (ROOT / "macos").glob("*"):
        if script.is_file() and script.suffix.lower() in EXEC_SUFFIXES:
            _enforce_lf(script)
    wf = ROOT / ".github" / "workflows" / "build-macos.yml"
    if wf.is_file():
        _enforce_lf(wf)

    OUT_ZIP.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = OUT_ZIP.with_suffix(".zip.tmp")

    total_files = 0
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # Core entrypoint + top-level convenient double-click Mac launchers
        _add_file(zf, ROOT / "gamecraft_entry.py", "gamecraft_entry.py")
        if (ROOT / "version.json").is_file():
            _add_file(zf, ROOT / "version.json", "version.json")
            total_files += 1
        _add_file(zf, ROOT / "macos" / "双击一键生成Mac版.command", "双击一键生成Mac版.command")
        _add_file(zf, ROOT / "macos" / "直接免打包运行_Mac.command", "直接免打包运行_Mac.command")
        if (ROOT / "macos" / "启动单窗一体版_Mac.command").is_file():
            _add_file(zf, ROOT / "macos" / "启动单窗一体版_Mac.command", "启动单窗一体版_Mac.command")
            total_files += 1
        _add_file(zf, ROOT / "macos" / "README_MAC.md", "使用说明_必看.md")
        total_files += 4

        # Backend, prebuilt frontend, knowledge base, assets, macos helpers, electron shell
        total_files += _add_tree(zf, ROOT / "backend", "backend")
        total_files += _add_tree(zf, frontend_dist, "frontend/dist")
        if (ROOT / "electron").is_dir():
            total_files += _add_tree(zf, ROOT / "electron", "electron")
        if (ROOT / "knowledge").is_dir():
            total_files += _add_tree(zf, ROOT / "knowledge", "knowledge")
        policy_file = ROOT / "evolution" / "agent_runtime_policy.json"
        if policy_file.is_file():
            _add_file(zf, policy_file, "evolution/agent_runtime_policy.json")
            total_files += 1
        total_files += _add_tree(zf, ROOT / "assets", "assets")
        total_files += _add_tree(zf, ROOT / "macos", "macos")
        if wf.is_file():
            _add_file(zf, wf, ".github/workflows/build-macos.yml")
            total_files += 1

        # Bundle pre-downloaded MobileSAM ONNX weights for 100% offline CoreML startup on M4!
        local_models = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GameCraft" / "models" / "mobilesam"
        if not local_models.is_dir():
            local_models = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GameAgentStudio" / "models" / "mobilesam"
        if not local_models.is_dir():
            local_models = ROOT / "models" / "mobilesam"
        bundled_weights = 0
        for fname in ("mobile_sam_image_encoder.onnx", "sam_mask_decoder_multi.onnx"):
            wp = local_models / fname
            if wp.is_file() and wp.stat().st_size > 1_000_000:
                # Store ONNX weights with ZIP_STORED? Deflate compresses float weights slightly; deflate level 6 saves ~5MB
                _add_file(zf, wp, f"models/mobilesam/{fname}")
                bundled_weights += 1
                total_files += 1

    tmp_zip.replace(OUT_ZIP)
    size_mb = OUT_ZIP.stat().st_size / (1024 * 1024)
    print(f"Created {OUT_ZIP} ({size_mb:.2f} MB, {total_files} files, MobileSAM weights={bundled_weights}/2)")
    return OUT_ZIP


if __name__ == "__main__":
    build_bundle()
