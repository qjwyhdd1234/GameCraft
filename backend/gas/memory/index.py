"""Phase 2 Track C: Unified revision resolver and rebuildable incremental project index."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".gamecraft",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".pytest_cache",
        ".mypy_cache",
        "dist",
        "build",
        "exports",
        "target",
        ".next",
        ".cache",
    }
)

_CREDENTIAL_FILE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\.env($|\.)", re.IGNORECASE),
    re.compile(r"\.(pem|key|pfx|p12|crt|keystore|jks)$", re.IGNORECASE),
    re.compile(r"(credentials?|secrets?|token)\.json$", re.IGNORECASE),
    re.compile(r"^id_(rsa|dsa|ecdsa|ed25519)", re.IGNORECASE),
    re.compile(r"\.(sqlite|sqlite3|db)(-wal|-shm|-journal)?$", re.IGNORECASE),
)

_CODE_EXTS: frozenset[str] = frozenset(
    {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".lua", ".luau", ".json", ".html", ".css"}
)

_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[\s\S]*?\s+from\s+)?|export\s+[\s\S]*?\s+from\s+|require\s*\(\s*)['"]([^'"]+)['"]"""
)
_JS_EXPORT_RE = re.compile(
    r"""^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let|var)\s+([A-Za-z_$][\w$]*)""",
    re.MULTILINE,
)
_LUA_REQUIRE_RE = re.compile(r"""require\s*\(\s*([^)]+?)\s*\)""")
_LUA_FUNC_RE = re.compile(r"""^\s*(?:local\s+)?function\s+([A-Za-z_][\w.:]*)""", re.MULTILINE)


def _is_sensitive_filename(name: str) -> bool:
    return any(pat.search(name) for pat in _CREDENTIAL_FILE_PATTERNS)


def normalize_project_root(project_root: str | Path | None) -> str:
    """Return a canonical normalized project root path string (empty string if unset)."""
    if project_root is None:
        return ""
    raw = str(project_root).strip()
    if not raw:
        return ""
    try:
        resolved = Path(os.path.realpath(os.path.abspath(raw))).as_posix()
    except (OSError, ValueError):
        resolved = raw.replace("\\", "/")
    if resolved != "/":
        resolved = resolved.rstrip("/")
    if os.name == "nt":
        resolved = resolved.lower()
    return resolved


def _is_within_root(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _sha256_prefix(data: bytes, length: int = 16) -> str:
    return hashlib.sha256(data).hexdigest()[:length]


def _scope_get(scope: Any, key: str, default: Any = "") -> Any:
    if isinstance(scope, dict):
        return scope.get(key, default)
    return getattr(scope, key, default)


def _iter_safe_files(root: Path, max_files: int = 5000) -> tuple[list[Path], bool]:
    """Walk project root safely skipping VCS, deps, credentials, DBs, artifacts, and escaping symlinks."""
    resolved_root = root.resolve()
    files: list[Path] = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        dp = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in _SKIP_DIRS and not (dp / d).is_symlink()
        )
        for fname in sorted(filenames):
            if _is_sensitive_filename(fname):
                continue
            full = dp / fname
            if full.is_symlink():
                continue
            if not _is_within_root(resolved_root, full):
                continue
            files.append(full)
            if len(files) >= max_files:
                truncated = True
                return files, truncated
    return files, truncated


def resolve_revision(
    scope: Any,
    dependencies: list[Any] | None = None,
) -> dict[str, Any]:
    """Unified revision resolver across web, mini_wx, mini_tt, and roblox.

    Returns {revision, coverage, failedRefs, verifiedAt, engineKind, authoritative, dependencyVersions}.
    Non-web engines never fall back to web asset hashing.
    """
    now = time.time()
    engine_kind = str(_scope_get(scope, "engineKind", "") or "").strip().lower() or "roblox"
    root_raw = _scope_get(scope, "projectRoot", "") or _scope_get(scope, "root", "")
    explicit_rev = str(_scope_get(scope, "sourceRevision", "") or "").strip()
    failed_refs: list[str] = []
    deleted_refs: list[str] = []
    dep_versions: dict[str, str] = {}

    if engine_kind in ("web", "mini_wx", "mini_tt"):
        if not root_raw:
            return {
                "revision": explicit_rev,
                "coverage": 1.0 if explicit_rev else 0.0,
                "failedRefs": [] if explicit_rev else ["project_root_missing"],
                "deletedRefs": [],
                "verifiedAt": now,
                "engineKind": engine_kind,
                "authoritative": False,
                "dependencyVersions": {},
            }
        root = Path(str(root_raw)).resolve()
        if not root.is_dir():
            return {
                "revision": "",
                "coverage": 0.0,
                "failedRefs": ["project_root_missing"],
                "deletedRefs": [],
                "verifiedAt": now,
                "engineKind": engine_kind,
                "authoritative": False,
                "dependencyVersions": {},
            }

        if dependencies:
            total = 0
            h = hashlib.sha256()
            for dep in sorted(dependencies, key=lambda d: str(d.get("sourceRef") if isinstance(d, dict) else d)):
                ref = str(dep.get("sourceRef") if isinstance(dep, dict) else dep).strip()
                if not ref:
                    continue
                total += 1
                kind = str(dep.get("sourceKind") if isinstance(dep, dict) else "file").strip().lower()
                if kind not in ("file", "path", "asset", ""):
                    failed_refs.append(ref)
                    continue
                rel = ref.replace("\\", "/").lstrip("/")
                target = (root / rel)
                if not _is_within_root(root, target) or target.is_symlink():
                    failed_refs.append(ref)
                    continue
                if not target.exists():
                    failed_refs.append(ref)
                    deleted_refs.append(ref)
                    continue
                if not target.is_file():
                    failed_refs.append(ref)
                    continue
                try:
                    data = target.read_bytes()
                except OSError:
                    failed_refs.append(ref)
                    continue
                ver = _sha256_prefix(data)
                dep_versions[ref] = ver
                h.update(rel.encode("utf-8"))
                h.update(b"\0")
                h.update(ver.encode("ascii"))
                h.update(b"\n")
            ok_count = total - len(failed_refs)
            coverage = round(ok_count / total, 4) if total > 0 else 0.0
            rev = h.hexdigest()[:16] if ok_count > 0 else ""
            return {
                "revision": rev,
                "coverage": coverage,
                "failedRefs": failed_refs,
                "deletedRefs": deleted_refs,
                "verifiedAt": now,
                "engineKind": engine_kind,
                "authoritative": bool(total > 0 and not failed_refs and rev),
                "dependencyVersions": dep_versions,
            }

        try:
            from ..engines.web.builder import collect_web_runtime_assets

            manifest = collect_web_runtime_assets(root)
            asset_files = list(manifest.get("files") or [])
        except Exception as exc:
            return {
                "revision": "",
                "coverage": 0.0,
                "failedRefs": [f"web_asset_scan_failed:{type(exc).__name__}"],
                "deletedRefs": [],
                "verifiedAt": now,
                "engineKind": engine_kind,
                "authoritative": False,
                "dependencyVersions": {},
            }

        if not asset_files:
            return {
                "revision": "",
                "coverage": 0.0,
                "failedRefs": [],
                "deletedRefs": [],
                "verifiedAt": now,
                "engineKind": engine_kind,
                "authoritative": False,
                "dependencyVersions": {},
            }

        h = hashlib.sha256()
        total = len(asset_files)
        for p in asset_files:
            rel_posix = p.relative_to(root).as_posix()
            try:
                data = p.read_bytes()
            except OSError:
                failed_refs.append(rel_posix)
                if not p.exists():
                    deleted_refs.append(rel_posix)
                continue
            dep_versions[rel_posix] = _sha256_prefix(data)
            h.update(rel_posix.encode("utf-8"))
            h.update(b"\0")
            h.update(data)
            h.update(b"\n")
        ok_count = total - len(failed_refs)
        coverage = round(ok_count / total, 4) if total > 0 else 0.0
        rev = h.hexdigest()[:16] if ok_count > 0 else ""
        return {
            "revision": rev,
            "coverage": coverage,
            "failedRefs": failed_refs,
            "deletedRefs": deleted_refs,
            "verifiedAt": now,
            "engineKind": engine_kind,
            "authoritative": bool(total > 0 and not failed_refs and rev),
            "dependencyVersions": dep_versions,
        }

    # Non-web engines (e.g. roblox): never run web runtime asset hashing.
    studio_id = str(_scope_get(scope, "studioId", "") or "").strip()
    scene_key = str(_scope_get(scope, "sceneIdentityKey", "") or "").strip()
    binding_rev = str(_scope_get(scope, "bindingRev", "") or "").strip()
    dep_items: list[tuple[str, str]] = []
    if dependencies:
        for dep in dependencies:
            if isinstance(dep, dict):
                ref = str(dep.get("sourceRef") or "").strip()
                ver = str(dep.get("sourceVersion") or dep.get("sourceHash") or "").strip()
                if not ref:
                    continue
                if ver:
                    dep_versions[ref] = ver
                    dep_items.append((ref, ver))
                else:
                    failed_refs.append(ref)
            else:
                ref = str(dep).strip()
                if ref:
                    failed_refs.append(ref)

    if explicit_rev and not failed_refs and not dep_items:
        return {
            "revision": explicit_rev,
            "coverage": 1.0,
            "failedRefs": [],
            "verifiedAt": now,
            "engineKind": engine_kind,
            "authoritative": True,
            "dependencyVersions": dep_versions,
        }

    if dep_items or (studio_id and scene_key and binding_rev):
        h = hashlib.sha256()
        if studio_id:
            h.update(f"studio:{studio_id}\n".encode("utf-8"))
        if scene_key:
            h.update(f"scene:{scene_key}\n".encode("utf-8"))
        if binding_rev:
            h.update(f"binding:{binding_rev}\n".encode("utf-8"))
        for ref, ver in sorted(dep_items):
            h.update(f"{ref}\0{ver}\n".encode("utf-8"))
        total = len(dep_items) + len(failed_refs)
        coverage = round(len(dep_items) / total, 4) if total > 0 else (1.0 if (studio_id and scene_key) else 0.0)
        return {
            "revision": h.hexdigest()[:16],
            "coverage": coverage,
            "failedRefs": failed_refs,
            "verifiedAt": now,
            "engineKind": engine_kind,
            "authoritative": bool(not failed_refs and coverage == 1.0),
            "dependencyVersions": dep_versions,
        }

    # Cannot verify revision for non-web project -> return empty so memories become 'unknown', never 'fresh'.
    return {
        "revision": explicit_rev,
        "coverage": 0.0,
        "failedRefs": failed_refs or (["revision_unverifiable"] if not explicit_rev else []),
        "verifiedAt": now,
        "engineKind": engine_kind,
        "authoritative": False,
        "dependencyVersions": dep_versions,
    }


def _extract_symbols_and_imports(
    rel_path: str,
    suffix: str,
    text: str,
) -> tuple[list[tuple[str, int, int]], list[tuple[str, str, int]], str, str]:
    """Return (symbols, imports, index_status, reason). Never fabricates symbols on parse failure."""
    symbols: list[tuple[str, int, int]] = []
    imports: list[tuple[str, str, int]] = []
    if suffix == ".json":
        try:
            parsed = json.loads(text)
        except Exception as exc:
            return [], [], "unindexed", f"json_parse_error:{exc}"
        if isinstance(parsed, dict):
            for k in list(parsed.keys())[:100]:
                symbols.append((str(k), 1, 1))
        return symbols, imports, "indexed", ""

    if suffix in (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"):
        for m in _JS_EXPORT_RE.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            symbols.append((m.group(1), line, line))
        for m in _JS_IMPORT_RE.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            imports.append((m.group(1), "import", line))
        return symbols, imports, "indexed", ""

    if suffix in (".lua", ".luau"):
        for m in _LUA_FUNC_RE.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            symbols.append((m.group(1), line, line))
        for m in _LUA_REQUIRE_RE.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            imports.append((m.group(1).strip(), "require", line))
        return symbols, imports, "indexed", ""

    return symbols, imports, "indexed", ""


def _resolve_relative_import(from_rel: str, spec: str) -> str:
    if not spec.startswith("."):
        return spec
    base = Path(from_rel).parent
    joined = os.path.normpath((base / spec).as_posix()).replace("\\", "/")
    return joined


class ProjectIndex:
    """Rebuildable, project-isolated derived index of files, symbols, and references.

    Deleting or rebuilding this index never deletes project_memories.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS project_index_meta (
                    project_id TEXT PRIMARY KEY,
                    index_epoch INTEGER NOT NULL DEFAULT 0,
                    coverage REAL NOT NULL DEFAULT 0.0,
                    truncated INTEGER NOT NULL DEFAULT 0,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    unindexed_count INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS project_index_nodes (
                    project_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    node_type TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    name TEXT NOT NULL,
                    version TEXT NOT NULL DEFAULT '',
                    line_start INTEGER NOT NULL DEFAULT 0,
                    line_end INTEGER NOT NULL DEFAULT 0,
                    stale INTEGER NOT NULL DEFAULT 0,
                    index_status TEXT NOT NULL DEFAULT 'indexed',
                    reason TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'static_scan',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (project_id, node_id)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pin_project_path
                ON project_index_nodes (project_id, rel_path, node_type)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pin_project_name
                ON project_index_nodes (project_id, name, node_type)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS project_index_edges (
                    project_id TEXT NOT NULL,
                    from_node_id TEXT NOT NULL,
                    to_ref TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    line_no INTEGER NOT NULL DEFAULT 0,
                    stale INTEGER NOT NULL DEFAULT 0,
                    confidence TEXT NOT NULL DEFAULT 'static',
                    PRIMARY KEY (project_id, from_node_id, to_ref, relation, line_no)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pie_project_from
                ON project_index_edges (project_id, from_node_id)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS project_index_roots (
                    project_id TEXT PRIMARY KEY,
                    normalized_project_root TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.commit()

    @staticmethod
    def _file_node_id(rel_path: str) -> str:
        return "file:" + rel_path

    @staticmethod
    def _symbol_node_id(rel_path: str, sym_name: str, line_no: int) -> str:
        return f"sym:{rel_path}:{sym_name}:{line_no}"

    def _index_single_file(
        self,
        root: Path,
        file_path: Path,
        now: float,
    ) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], str]:
        rel = file_path.relative_to(root).as_posix()
        file_nid = self._file_node_id(rel)
        try:
            raw = file_path.read_bytes()
        except OSError as exc:
            return (
                [(file_nid, "file", rel, file_path.name, "", 0, 0, 0, "unindexed", f"read_error:{exc}", "static_scan", now)],
                [],
                "unindexed",
            )
        ver = _sha256_prefix(raw)
        suffix = file_path.suffix.lower()
        nodes: list[tuple[Any, ...]] = []
        edges: list[tuple[Any, ...]] = []
        if suffix in _CODE_EXTS and len(raw) <= 256 * 1024:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                nodes.append((file_nid, "file", rel, file_path.name, ver, 0, 0, 0, "unindexed", "non_utf8", "static_scan", now))
                return nodes, edges, "unindexed"
            syms, imps, status, reason = _extract_symbols_and_imports(rel, suffix, text)
            nodes.append((file_nid, "file", rel, file_path.name, ver, 1, text.count("\n") + 1, 0, status, reason, "static_scan", now))
            for sym_name, ls, le in syms:
                snid = self._symbol_node_id(rel, sym_name, ls)
                nodes.append((snid, "symbol", rel, sym_name, ver, ls, le, 0, "indexed", "", "static_scan", now))
                edges.append((file_nid, snid, "defines", ls, 0, "static"))
            for target_spec, rel_kind, line_no in imps:
                resolved = _resolve_relative_import(rel, target_spec)
                edges.append((file_nid, resolved, rel_kind, line_no, 0, "static"))
            return nodes, edges, status
        nodes.append((file_nid, "file", rel, file_path.name, ver, 0, 0, 0, "indexed", "", "static_scan", now))
        return nodes, edges, "indexed"

    def get_epoch(self, project_id: str) -> int:
        pid = str(project_id or "").strip()
        if not pid:
            return 0
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT index_epoch FROM project_index_meta WHERE project_id = ?",
                (pid,),
            ).fetchone()
            return int(row["index_epoch"]) if row is not None else 0

    def clear(self, project_id: str) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        if not pid:
            return {"ok": False, "code": "SCOPE_CHANGED", "error": "project_id is required."}
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM project_index_nodes WHERE project_id = ?", (pid,))
            conn.execute("DELETE FROM project_index_edges WHERE project_id = ?", (pid,))
            row = conn.execute(
                "SELECT index_epoch FROM project_index_meta WHERE project_id = ?",
                (pid,),
            ).fetchone()
            next_epoch = (int(row["index_epoch"]) if row else 0) + 1
            conn.execute(
                """
                INSERT INTO project_index_meta (
                    project_id, index_epoch, coverage, truncated, file_count, unindexed_count, updated_at
                ) VALUES (?, ?, 0.0, 0, 0, 0, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    index_epoch = excluded.index_epoch,
                    coverage = 0.0,
                    truncated = 0,
                    file_count = 0,
                    unindexed_count = 0,
                    updated_at = excluded.updated_at
                """,
                (pid, next_epoch, now),
            )
            conn.commit()
        return {"ok": True, "projectId": pid, "indexEpoch": next_epoch, "cleared": True}

    def rebuild(
        self,
        project_id: str,
        project_root: str | Path,
        *,
        max_files: int = 5000,
        expected_epoch: int | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        if not pid:
            return {"ok": False, "code": "SCOPE_CHANGED", "error": "project_id is required."}
        root = Path(project_root).resolve()
        if not root.is_dir():
            return {"ok": False, "code": "TARGET_UNAVAILABLE", "error": "Project root not found."}
        if should_cancel and should_cancel():
            return {"ok": False, "code": "CANCELLED", "error": "Index rebuild cancelled."}

        files, truncated = _iter_safe_files(root, max_files=max(1, int(max_files)))
        now = time.time()
        all_nodes: list[tuple[Any, ...]] = []
        all_edges: list[tuple[Any, ...]] = []
        unindexed_count = 0
        for f in files:
            if should_cancel and should_cancel():
                return {"ok": False, "code": "CANCELLED", "error": "Index rebuild cancelled."}
            nodes, edges, status = self._index_single_file(root, f, now)
            all_nodes.extend((pid, *n) for n in nodes)
            all_edges.extend((pid, *e) for e in edges)
            if status == "unindexed":
                unindexed_count += 1

        file_count = len(files)
        coverage = round(((file_count - unindexed_count) / file_count), 4) if file_count > 0 else 1.0
        if truncated:
            coverage = min(coverage, 0.99)

        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT index_epoch FROM project_index_meta WHERE project_id = ?",
                (pid,),
            ).fetchone()
            cur_epoch = int(row["index_epoch"]) if row else 0
            if expected_epoch is not None and cur_epoch != int(expected_epoch):
                return {
                    "ok": False,
                    "code": "STALE_REVISION",
                    "error": "Index epoch changed during rebuild; discarding stale snapshot.",
                    "currentEpoch": cur_epoch,
                }
            next_epoch = cur_epoch + 1
            conn.execute("DELETE FROM project_index_nodes WHERE project_id = ?", (pid,))
            conn.execute("DELETE FROM project_index_edges WHERE project_id = ?", (pid,))
            if all_nodes:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO project_index_nodes (
                        project_id, node_id, node_type, rel_path, name, version,
                        line_start, line_end, stale, index_status, reason, source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    all_nodes,
                )
            if all_edges:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO project_index_edges (
                        project_id, from_node_id, to_ref, relation, line_no, stale, confidence
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    all_edges,
                )
            conn.execute(
                """
                INSERT INTO project_index_meta (
                    project_id, index_epoch, coverage, truncated, file_count, unindexed_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    index_epoch = excluded.index_epoch,
                    coverage = excluded.coverage,
                    truncated = excluded.truncated,
                    file_count = excluded.file_count,
                    unindexed_count = excluded.unindexed_count,
                    updated_at = excluded.updated_at
                """,
                (pid, next_epoch, coverage, int(truncated), file_count, unindexed_count, now),
            )
            norm_root = normalize_project_root(root)
            conn.execute(
                """
                INSERT INTO project_index_roots (project_id, normalized_project_root)
                VALUES (?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    normalized_project_root = excluded.normalized_project_root
                """,
                (pid, norm_root),
            )
            conn.commit()
        return {
            "ok": True,
            "projectId": pid,
            "normalizedProjectRoot": norm_root,
            "indexEpoch": next_epoch,
            "fileCount": file_count,
            "nodeCount": len(all_nodes),
            "edgeCount": len(all_edges),
            "unindexedCount": unindexed_count,
            "coverage": coverage,
            "truncated": truncated,
        }

    def update_paths(
        self,
        project_id: str,
        project_root: str | Path,
        rel_paths: list[str],
        *,
        expected_epoch: int | None = None,
    ) -> dict[str, Any]:
        """Incrementally re-index or remove specific relative paths (coalescing duplicates)."""
        pid = str(project_id or "").strip()
        if not pid:
            return {"ok": False, "code": "SCOPE_CHANGED", "error": "project_id is required."}
        root = Path(project_root).resolve()
        unique_rels = sorted({str(r).replace("\\", "/").lstrip("/") for r in rel_paths if str(r).strip()})
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT index_epoch FROM project_index_meta WHERE project_id = ?",
                (pid,),
            ).fetchone()
            cur_epoch = int(row["index_epoch"]) if row else 0
            if expected_epoch is not None and cur_epoch != int(expected_epoch):
                return {"ok": False, "code": "STALE_REVISION", "error": "Index epoch changed.", "currentEpoch": cur_epoch}
            updated = 0
            removed = 0
            skipped = 0
            for rel in unique_rels:
                parts = Path(rel).parts
                if (set(parts[:-1]) & _SKIP_DIRS) or _is_sensitive_filename(Path(rel).name):
                    skipped += 1
                    continue
                target = root / rel
                if not _is_within_root(root, target) or target.is_symlink():
                    skipped += 1
                    continue
                file_nid = self._file_node_id(rel)
                conn.execute(
                    "DELETE FROM project_index_edges WHERE project_id = ? AND from_node_id = ?",
                    (pid, file_nid),
                )
                conn.execute(
                    "DELETE FROM project_index_nodes WHERE project_id = ? AND rel_path = ?",
                    (pid, rel),
                )
                if not target.is_file():
                    removed += 1
                    continue
                nodes, edges, _status = self._index_single_file(root, target, now)
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO project_index_nodes (
                        project_id, node_id, node_type, rel_path, name, version,
                        line_start, line_end, stale, index_status, reason, source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [(pid, *n) for n in nodes],
                )
                if edges:
                    conn.executemany(
                        """
                        INSERT OR REPLACE INTO project_index_edges (
                            project_id, from_node_id, to_ref, relation, line_no, stale, confidence
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        [(pid, *e) for e in edges],
                    )
                updated += 1
            next_epoch = cur_epoch + 1
            file_count = conn.execute(
                "SELECT COUNT(*) FROM project_index_nodes WHERE project_id = ? AND node_type = 'file'",
                (pid,),
            ).fetchone()[0]
            unindexed_count = conn.execute(
                "SELECT COUNT(*) FROM project_index_nodes WHERE project_id = ? AND node_type = 'file' AND index_status = 'unindexed'",
                (pid,),
            ).fetchone()[0]
            coverage = round(((file_count - unindexed_count) / file_count), 4) if file_count > 0 else 1.0
            conn.execute(
                """
                INSERT INTO project_index_meta (
                    project_id, index_epoch, coverage, truncated, file_count, unindexed_count, updated_at
                ) VALUES (?, ?, ?, 0, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    index_epoch = excluded.index_epoch,
                    coverage = excluded.coverage,
                    file_count = excluded.file_count,
                    unindexed_count = excluded.unindexed_count,
                    updated_at = excluded.updated_at
                """,
                (pid, next_epoch, coverage, file_count, unindexed_count, now),
            )
            conn.commit()
        return {
            "ok": True,
            "projectId": pid,
            "indexEpoch": next_epoch,
            "updated": updated,
            "removed": removed,
            "skipped": skipped,
            "coverage": coverage,
        }

    def mark_stale(self, project_id: str, rel_paths: list[str]) -> int:
        pid = str(project_id or "").strip()
        if not pid or not rel_paths:
            return 0
        rels = sorted({str(r).replace("\\", "/").lstrip("/") for r in rel_paths if str(r).strip()})
        with self._lock, self._connect() as conn:
            count = 0
            for rel in rels:
                cur = conn.execute(
                    "UPDATE project_index_nodes SET stale = 1 WHERE project_id = ? AND rel_path = ?",
                    (pid, rel),
                )
                count += cur.rowcount
                conn.execute(
                    "UPDATE project_index_edges SET stale = 1 WHERE project_id = ? AND (from_node_id = ? OR to_ref = ?)",
                    (pid, self._file_node_id(rel), rel),
                )
            conn.commit()
        return count

    def query_nodes(
        self,
        project_id: str,
        *,
        query: str = "",
        node_type: str = "",
        limit: int = 50,
        project_root: str | Path | None = None,
    ) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        if not pid:
            return {"ok": False, "code": "SCOPE_CHANGED", "error": "project_id is required."}
        norm_root = normalize_project_root(project_root)
        clauses = ["project_id = ?"]
        params: list[Any] = [pid]
        if node_type:
            clauses.append("node_type = ?")
            params.append(str(node_type).strip())
        q = str(query or "").strip()
        if q:
            escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{escaped}%"
            clauses.append("(name LIKE ? ESCAPE '\\' OR rel_path LIKE ? ESCAPE '\\' OR node_id = ?)")
            params.extend([like, like, q])
        lim = max(1, min(200, int(limit or 50)))
        params.append(lim)
        with self._lock, self._connect() as conn:
            if norm_root:
                root_row = conn.execute(
                    "SELECT normalized_project_root FROM project_index_roots WHERE project_id = ?",
                    (pid,),
                ).fetchone()
                stored_root = str(root_row["normalized_project_root"] or "") if root_row is not None else ""
                if stored_root and stored_root != norm_root:
                    return {
                        "ok": True,
                        "projectId": pid,
                        "normalizedProjectRoot": norm_root,
                        "projectSwitched": True,
                        "invalidationReason": "project_switched",
                        "indexEpoch": 0,
                        "coverage": 0.0,
                        "truncated": False,
                        "fileCount": 0,
                        "unindexedCount": 0,
                        "count": 0,
                        "items": [],
                    }
            meta = conn.execute(
                "SELECT index_epoch, coverage, truncated, file_count, unindexed_count FROM project_index_meta WHERE project_id = ?",
                (pid,),
            ).fetchone()
            rows = conn.execute(
                "SELECT node_id, node_type, rel_path, name, version, line_start, line_end, stale, index_status, reason, source "
                "FROM project_index_nodes WHERE " + " AND ".join(clauses) + " ORDER BY stale ASC, rel_path ASC, line_start ASC LIMIT ?",
                tuple(params),
            ).fetchall()
        items = [
            {
                "nodeId": r["node_id"],
                "nodeType": r["node_type"],
                "relPath": r["rel_path"],
                "name": r["name"],
                "version": r["version"],
                "lineStart": int(r["line_start"]),
                "lineEnd": int(r["line_end"]),
                "stale": bool(r["stale"]),
                "indexStatus": r["index_status"],
                "reason": r["reason"],
                "source": r["source"],
            }
            for r in rows
        ]
        return {
            "ok": True,
            "projectId": pid,
            "indexEpoch": int(meta["index_epoch"]) if meta else 0,
            "coverage": float(meta["coverage"]) if meta else 0.0,
            "truncated": bool(meta["truncated"]) if meta else False,
            "fileCount": int(meta["file_count"]) if meta else 0,
            "unindexedCount": int(meta["unindexed_count"]) if meta else 0,
            "count": len(items),
            "items": items,
        }

    def query_edges(
        self,
        project_id: str,
        *,
        rel_path: str = "",
        from_node_id: str = "",
        relation: str = "",
        limit: int = 50,
        project_root: str | Path | None = None,
    ) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        if not pid:
            return {"ok": False, "code": "SCOPE_CHANGED", "error": "project_id is required."}
        norm_root = normalize_project_root(project_root)
        clauses = ["project_id = ?"]
        params: list[Any] = [pid]
        if from_node_id:
            clauses.append("from_node_id = ?")
            params.append(from_node_id)
        elif rel_path:
            rel = str(rel_path).replace("\\", "/").lstrip("/")
            clauses.append("from_node_id = ?")
            params.append(self._file_node_id(rel))
        if relation:
            clauses.append("relation = ?")
            params.append(str(relation).strip())
        lim = max(1, min(200, int(limit or 50)))
        params.append(lim)
        with self._lock, self._connect() as conn:
            if norm_root:
                root_row = conn.execute(
                    "SELECT normalized_project_root FROM project_index_roots WHERE project_id = ?",
                    (pid,),
                ).fetchone()
                stored_root = str(root_row["normalized_project_root"] or "") if root_row is not None else ""
                if stored_root and stored_root != norm_root:
                    return {
                        "ok": True,
                        "projectId": pid,
                        "normalizedProjectRoot": norm_root,
                        "projectSwitched": True,
                        "invalidationReason": "project_switched",
                        "count": 0,
                        "items": [],
                    }
            rows = conn.execute(
                "SELECT from_node_id, to_ref, relation, line_no, stale, confidence "
                "FROM project_index_edges WHERE " + " AND ".join(clauses) + " ORDER BY from_node_id ASC, line_no ASC LIMIT ?",
                tuple(params),
            ).fetchall()
        items = [
            {
                "fromNodeId": r["from_node_id"],
                "toRef": r["to_ref"],
                "relation": r["relation"],
                "line": int(r["line_no"]),
                "stale": bool(r["stale"]),
                "confidence": r["confidence"],
            }
            for r in rows
        ]
        return {"ok": True, "projectId": pid, "count": len(items), "items": items}
