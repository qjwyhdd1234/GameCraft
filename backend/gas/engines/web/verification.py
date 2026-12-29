"""W2 Web Verification Lease Manager and deterministic browser/profile cleanup."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import uuid
from typing import Any


@dataclass
class WebVerificationLease:
    verification_id: str = field(default_factory=lambda: f"wv_{uuid.uuid4().hex[:12]}")
    lease_id: str = field(default_factory=lambda: f"wvl_{uuid.uuid4().hex[:12]}")
    project_id: str = ""
    artifact_id: str = ""
    artifact_digest: str = ""
    browser_pid: int | None = None
    browser_binary: str = ""
    profile_dir: str = ""
    debug_port: int | None = None
    http_port: int | None = None
    phase: str = "init"
    started_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    ended_at: float | None = None
    cleanup_status: str = "pending"
    cleanup_details: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    browser_exit_code: int | None = None
    resource_bytes: int = 0
    browser_spawn_sec: float = 0.0
    cdp_discover_sec: float = 0.0
    page_load_sec: float = 0.0
    first_interaction_sec: float = 0.0
    webgl_probe_sec: float = 0.0
    cleanup_sec: float = 0.0

    def to_metadata(self) -> dict[str, Any]:
        return {
            "verificationId": self.verification_id,
            "leaseId": self.lease_id,
            "projectId": self.project_id,
            "artifactId": self.artifact_id,
            "artifactDigest": self.artifact_digest,
            "browserPid": self.browser_pid,
            "browserBinary": self.browser_binary,
            "profileDir": self.profile_dir,
            "debugPort": self.debug_port,
            "httpPort": self.http_port,
            "phase": self.phase,
            "startedAt": round(self.started_at, 3),
            "expiresAt": round(self.expires_at, 3),
            "endedAt": round(self.ended_at, 3) if self.ended_at is not None else None,
            "cleanupStatus": self.cleanup_status,
            "cleanupDetails": dict(self.cleanup_details),
            "errorCode": self.error_code,
            "browserExitCode": self.browser_exit_code,
            "resourceBytes": int(self.resource_bytes),
            "browserSpawnSec": round(self.browser_spawn_sec, 4),
            "cdpDiscoverSec": round(self.cdp_discover_sec, 4),
            "discoverSec": round(self.cdp_discover_sec, 4),
            "pageLoadSec": round(self.page_load_sec, 4),
            "firstInteractionSec": round(self.first_interaction_sec, 4),
            "webglProbeSec": round(self.webgl_probe_sec, 4),
            "cleanupSec": round(self.cleanup_sec, 4),
        }


class WebVerificationLeaseManager:
    """Enforces at most one active headless verification per project with observable cleanup."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._active_by_project: dict[str, WebVerificationLease] = {}

    def acquire(
        self,
        *,
        project_id: str,
        artifact_id: str = "",
        artifact_digest: str = "",
        timeout_seconds: float = 15.0,
        busy_policy: str = "wait",
        wait_timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[WebVerificationLease | None, str]:
        scope_key = str(project_id or "").strip() or f"anon_{uuid.uuid4().hex[:8]}"
        policy = str(busy_policy or "wait").strip().lower()
        max_wait = max(0.0, float(wait_timeout if wait_timeout is not None else min(timeout_seconds, 15.0)))
        deadline = time.monotonic() + max_wait

        with self._cond:
            while scope_key in self._active_by_project:
                if cancel_event is not None and cancel_event.is_set():
                    return None, "WEB_VERIFY_CANCELLED"
                if policy == "reject":
                    return None, "WEB_VERIFY_BUSY"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, "WEB_VERIFY_BUSY"
                self._cond.wait(timeout=min(remaining, 0.15))

            if cancel_event is not None and cancel_event.is_set():
                return None, "WEB_VERIFY_CANCELLED"

            now = time.time()
            lease = WebVerificationLease(
                project_id=scope_key,
                artifact_id=str(artifact_id or ""),
                artifact_digest=str(artifact_digest or ""),
                started_at=now,
                expires_at=now + max(1.0, float(timeout_seconds)) + 5.0,
            )
            self._active_by_project[scope_key] = lease
            return lease, ""

    def release(self, lease: WebVerificationLease | None) -> None:
        if lease is None:
            return
        with self._cond:
            cur = self._active_by_project.get(lease.project_id)
            if cur is lease:
                self._active_by_project.pop(lease.project_id, None)
            lease.ended_at = time.time()
            self._cond.notify_all()

    def active_count(self) -> int:
        with self._lock:
            return len(self._active_by_project)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [lease.to_metadata() for lease in self._active_by_project.values()]


DEFAULT_LEASE_MANAGER = WebVerificationLeaseManager()


def active_verification_leases() -> int:
    return DEFAULT_LEASE_MANAGER.active_count()


def terminate_process_tree(proc: Any) -> tuple[bool, int | None]:
    """Deterministically terminate a headless browser and all spawned child processes."""
    if proc is None:
        return True, None
    try:
        rc = proc.poll()
    except Exception:
        rc = None
    if rc is not None:
        return True, int(rc) if isinstance(rc, int) else None

    pid = getattr(proc, "pid", None)
    if sys.platform == "win32" and isinstance(pid, int) and pid > 0:
        try:
            creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4.0,
                check=False,
                creationflags=creation,
            )
        except Exception:
            pass
    elif sys.platform != "win32" and isinstance(pid, int) and pid > 0:
        try:
            os.killpg(os.getpgid(pid), 15)
        except Exception:
            pass

    try:
        if proc.poll() is None:
            proc.terminate()
        rc_wait = proc.wait(timeout=2.5)
        return True, int(rc_wait) if isinstance(rc_wait, int) else None
    except Exception:
        try:
            proc.kill()
            rc_wait = proc.wait(timeout=2.0)
            return True, int(rc_wait) if isinstance(rc_wait, int) else None
        except Exception:
            rc_final = None
            try:
                polled = proc.poll()
                if isinstance(polled, int):
                    rc_final = polled
            except Exception:
                pass
            return (rc_final is not None), rc_final


def cleanup_profile_dir(profile_dir: str | Path, *, retries: int = 6) -> tuple[bool, str]:
    """Remove an ephemeral browser profile directory with short retry backoff for Windows file locks."""
    if not profile_dir:
        return True, ""
    target = Path(profile_dir)
    if not target.exists():
        return True, ""
    last_err = ""
    for attempt in range(max(1, retries)):
        try:
            shutil.rmtree(target)
            if not target.exists():
                return True, ""
        except OSError as exc:
            last_err = str(exc)
            time.sleep(0.08 * (attempt + 1))
    if not target.exists():
        return True, ""
    shutil.rmtree(target, ignore_errors=True)
    return (not target.exists()), last_err
