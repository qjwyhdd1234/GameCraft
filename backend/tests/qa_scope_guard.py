"""QA-only strict isolated project scope guard shared by tests and real-model verification scripts.

Never used to restrict normal user workspaces; enforces single temporary project isolation before QA LLM calls.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def assert_isolated_qa_project(
    cfg: Any,
    db: Any,
    *,
    expected_project_id: str,
    expected_root: str | Path,
    expected_engine: str = "web",
    session_id: str = "",
    require_single_project: bool = True,
) -> dict[str, Any]:
    """Verify QA workspace points strictly to the intended temp project before any model call or write."""
    state = cfg.load()
    projects = state.get("projects") or []
    if require_single_project and len(projects) != 1:
        raise RuntimeError(
            f"QA_SCOPE_POLLUTED: expected 1 isolated project, found {len(projects)}"
        )
    active_id = str(state.get("activeProjectId") or "").strip()
    if not expected_project_id or active_id != expected_project_id:
        raise RuntimeError(
            f"QA_SCOPE_MISMATCH: activeProjectId={active_id!r} != expected={expected_project_id!r}"
        )
    proj = cfg.get_project(expected_project_id)
    if not isinstance(proj, dict):
        raise RuntimeError(f"QA_PROJECT_MISSING: {expected_project_id!r}")
    raw_root = str(proj.get("root") or proj.get("root_path") or "").strip()
    if not raw_root:
        raise RuntimeError(f"QA_ROOT_EMPTY: project keys={sorted(proj.keys())}")
    actual_root = Path(raw_root).resolve()
    target_root = Path(expected_root).resolve()
    if actual_root != target_root:
        raise RuntimeError(f"QA_ROOT_MISMATCH: {actual_root} != {target_root}")
    actual_engine = str(
        proj.get("kind") or proj.get("engine_kind") or proj.get("engineKind") or ""
    ).strip().lower()
    if actual_engine != str(expected_engine or "").strip().lower():
        raise RuntimeError(
            f"QA_ENGINE_MISMATCH: {actual_engine!r} != {expected_engine!r}"
        )
    if session_id:
        sess = db.get_session(session_id)
        if not isinstance(sess, dict) or str(sess.get("project_id") or "") != expected_project_id:
            raise RuntimeError(
                f"QA_SESSION_MISMATCH: session {session_id!r} not bound to {expected_project_id!r}"
            )
    return proj
