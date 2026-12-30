"""GameCraft CLI — Orca-inspired reverse control plane for external & CLI agents.

Allows any CLI agent (`agy`, `codex`, `claude`) or shell script to drive the running GameCraft
desktop instance: anti-occlusion captures, 4-view isolated model renders, 8-frame dynamic motion WebP,
live Playtest gameplay verification, parallel Worker spawning/status, Windows UIAutomation desktop control,
Git diff queries, and Orca-style agent hook status pings.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import SERVER_INFO_PATH


def discover_server_url(explicit_url: str = "") -> str:
    if explicit_url.strip():
        return explicit_url.strip().rstrip("/")
    env_url = os.environ.get("GAMECRAFT_URL", "").strip() or os.environ.get("DREAMCRAFT_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    if SERVER_INFO_PATH.is_file():
        try:
            data = json.loads(SERVER_INFO_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("url"):
                return str(data["url"]).rstrip("/")
        except (OSError, ValueError):
            pass
    return "http://127.0.0.1:47890"


def discover_server_token() -> str:
    env_tok = os.environ.get("GAMECRAFT_AUTH_TOKEN", "").strip()
    if env_tok:
        return env_tok
    if SERVER_INFO_PATH.is_file():
        try:
            data = json.loads(SERVER_INFO_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("token"):
                return str(data["token"]).strip()
        except (OSError, ValueError):
            pass
    return ""


class _NoLocalRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_json(
    base_url: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 120.0,
) -> dict[str, Any]:
    try:
        target = urllib.parse.urlsplit(base_url)
        if (target.scheme not in ("http", "https") or target.hostname not in ("localhost","127.0.0.1","::1")
                or target.username is not None or target.port == 0 or target.query or target.fragment
                or target.path not in ("", "/") or not path.startswith("/")):
            raise ValueError
    except ValueError:
        return {"ok": False, "error": "GameCraft CLI 仅允许连接本机服务。"}
    url = f"{base_url.rstrip('/')}{path}"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    tok = discover_server_token()
    if tok:
        headers["X-GameCraft-Token"] = tok
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoLocalRedirect())
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {"ok": True}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(err_body)
            detail = parsed.get("detail") or parsed.get("error") or err_body
        except ValueError:
            detail = err_body or str(exc)
        return {"ok": False, "status": exc.code, "error": detail}
    except Exception as exc:
        return {"ok": False, "error": f"无法连接 GameCraft 本地服务 ({base_url})：{exc}"}


def _read_maybe_file(raw: str) -> str:
    if raw.startswith("@") and len(raw) > 1:
        p = Path(raw[1:])
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")
    return raw


def _print_json(data: Any) -> int:
    print(json.dumps(data, ensure_ascii=False, indent=2))
    if isinstance(data, dict) and data.get("ok") is False:
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gamecraft", description="GameCraft Agent CLI")
    p.add_argument("--url", default="", help="Override GameCraft server URL")
    p.add_argument("--project", default="", help="Optional project_id override")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Check server, active project, Studio connection, and workers")

    cap = sub.add_parser("capture", help="Capture anti-occlusion Roblox Studio viewport snapshot (single or 4-angle multi-view)")
    cap.add_argument("--preset", default="reference_match", choices=["reference_match", "hero_34", "hero_front", "eye_level", "overview_45", "top_overview", "side_flank", "back_reverse", "closeup", "current"])
    cap.add_argument("--target", default="", help="Optional Workspace path to frame")
    cap.add_argument("--title", default="CLI 实机校验快照")
    cap.add_argument("--decompose", action="store_true")
    cap.add_argument("--multi-angle", action="store_true", help="Capture 4 synchronized angles (front/top/side-elevation/back) in one call")
    cap.add_argument("--angles", default="", help="Comma-separated angle subset: hero_front,top_overview,side_flank,back_reverse")

    exl = sub.add_parser("execute-luau", help="Execute Luau directly in live connected Roblox Studio Edit mode")
    exl.add_argument("--code", default="", help="Inline Luau snippet or @path/to/script.luau")
    exl.add_argument("--file", default="", help="Path to a .luau file to execute")
    exl.add_argument("--timeout", type=float, default=45.0)

    sub.add_parser("audit", help="Run live Roblox Studio scene quality audit")

    iso = sub.add_parser("isolate", help="Non-destructively isolate and render 4 views of a model in Studio")
    iso.add_argument("--target", default="", help="Exact Studio instance path")
    iso.add_argument("--query", default="", help="Fuzzy model name")

    mot = sub.add_parser("motion", help="Capture multi-frame dynamic motion WebP + labeled contact sheet")
    mot.add_argument("--target", default="")
    mot.add_argument("--query", default="")
    mot.add_argument("--frames", type=int, default=8)
    mot.add_argument("--interval", type=float, default=0.18)
    mot.add_argument("--playtest", action="store_true")
    mot.add_argument("--step-luau", default="", help="Luau snippet or @path/to/file.luau")
    mot.add_argument("--title", default="")

    gp = sub.add_parser("verify-gameplay", help="Run live Playtest gameplay verification + console error check")
    gp.add_argument("--goal", default="CLI 玩法与控制台实机检验")
    gp.add_argument("--navigate", default="", help="Optional Workspace path for character_navigation")
    gp.add_argument("--keys", default="", help="Optional JSON array of keyboard actions")
    gp.add_argument("--client-luau", default="", help="Client Luau snippet or @path/to/file.luau")
    gp.add_argument("--server-luau", default="", help="Server Luau snippet or @path/to/file.luau")
    gp.add_argument("--no-motion", action="store_true")
    gp.add_argument("--keep-playing", action="store_true")

    wk = sub.add_parser("worker", help="Manage parallel GameCraft worker agents")
    wk_sub = wk.add_subparsers(dest="worker_cmd", required=True)
    wk_sp = wk_sub.add_parser("spawn", help="Start a parallel specialist worker")
    wk_sp.add_argument("--role", default="modeling", choices=["modeling", "scripting", "map", "qa"])
    wk_sp.add_argument("--prompt", required=True)
    wk_sp.add_argument("--title", default="")
    wk_sp.add_argument("--provider", default="")
    wk_sp.add_argument("--model", default="")
    wk_sub.add_parser("list", help="List all active and completed workers")
    wk_w = wk_sub.add_parser("wait", help="Wait for a worker to finish or enter needs_you")
    wk_w.add_argument("worker_id")
    wk_w.add_argument("--timeout", type=int, default=300)
    wk_r = wk_sub.add_parser("reply", help="Answer a worker waiting under Needs You")
    wk_r.add_argument("worker_id")
    wk_r.add_argument("--answer", required=True)
    wk_c = wk_sub.add_parser("cancel", help="Cancel a running worker")
    wk_c.add_argument("worker_id")

    desk = sub.add_parser("desktop", help="Windows UIAutomation desktop app inspection & safe UI actions")
    dk_sub = desk.add_subparsers(dest="desk_cmd", required=True)
    dk_sub.add_parser("apps", help="List visible desktop application windows")
    dk_tree = dk_sub.add_parser("tree", help="Inspect interactive UIAutomation control tree")
    dk_tree.add_argument("--app", required=True, help="Process name substring or PID")
    dk_tree.add_argument("--max-nodes", type=int, default=80)
    dk_click = dk_sub.add_parser("click", help="Click/invoke control by element index from latest tree")
    dk_click.add_argument("--app", required=True)
    dk_click.add_argument("--index", type=int, required=True)
    dk_type = dk_sub.add_parser("type", help="Type text into control by element index")
    dk_type.add_argument("--app", required=True)
    dk_type.add_argument("--index", type=int, required=True)
    dk_type.add_argument("--text", required=True)
    dk_shot = dk_sub.add_parser("screenshot", help="Capture target desktop window PNG")
    dk_shot.add_argument("--app", required=True)
    dk_shot.add_argument("--out", default="")

    sub.add_parser("diff", help="Inspect git diff summary of active game workspace")
    sub.add_parser("usage", help="Fetch live subscription usage / rate-limit telemetry")

    nt = sub.add_parser("notify", help="Report agent lifecycle hook state to GameCraft")
    nt.add_argument("--session", default="")
    nt.add_argument("--worker", default="")
    nt.add_argument("--state", required=True, choices=["working", "needs_you", "done", "error"])
    nt.add_argument("--message", default="")

    bd = sub.add_parser("build", help="Manage live Feature Build checklist (`docs/design/.genex-builds.json`)")
    bd_sub = bd.add_subparsers(dest="build_cmd", required=True)
    bd_sub.add_parser("list", help="List current feature build steps and completion progress")
    bd_sub.add_parser("next", help="Get the next resumable (in_progress/failed/pending) build step")
    bd_plan = bd_sub.add_parser("plan", help="Decompose and append a new feature goal into Builds checklist")
    bd_plan.add_argument("--goal", required=True)
    bd_plan.add_argument("--summary", default="")
    bd_plan.add_argument("--mode", default="append", choices=["append", "replace_pending"])
    bd_st = bd_sub.add_parser("step", help="Update a build step status, note, and proof image path")
    bd_st.add_argument("step_id")
    bd_st.add_argument("--status", required=True, choices=["pending", "in_progress", "done", "failed", "skipped"])
    bd_st.add_argument("--title", default="")
    bd_st.add_argument("--note", default="")
    bd_st.add_argument("--proof", default="")
    bd_st.add_argument("--summary", default="")

    sg = sub.add_parser("scene-graph", help="AI-Native: export compact JSON Spatial Graph (AABBs, terrain heights, openZones)")
    sg.add_argument("--radius", type=float, default=280.0)
    sg.add_argument("--max-objects", type=int, default=80)
    sg.add_argument("--grid", type=int, default=7)

    sp = sub.add_parser("scene-patch", help="AI-Native: apply declarative atomic scene patch JSON (lighting/ground/place/scatter_poisson)")
    sp.add_argument("--spec", required=True, help="JSON string or @path/to/patch.json")

    ev = sub.add_parser("evidence", help="AI-Native: collect deterministic geometry assertions + Lab Delta-E visual metrics packet")
    ev.add_argument("--snapshot", default="", help="Optional snapshot_id to compare against locked reference")

    cs = sub.add_parser("check-scripts", help="Run offline static script gate for active platform (Roblox Luau: builtin + selene/luau-lsp/stylua)")
    cs.add_argument("--all", action="store_true", help="Check all project scripts")
    cs.add_argument("--files", nargs="*", default=[], help="Optional relative script paths")

    cm = sub.add_parser("check-model", help="Run 3D GLB/glTF preflight validator against target platform budget")
    cm.add_argument("path", nargs="?", default="", help="Optional relative .glb/.gltf path (omit to scan all project models)")
    cm.add_argument("--max-tris", type=int, default=0, help="Optional triangle budget override")
    cm.add_argument("--max-tex", type=int, default=0, help="Optional max texture side px override")

    csec = sub.add_parser("check-security", help="Run anti-cheat Remote audit (static + live Studio Playtest fuzzer)")
    csec.add_argument("--max-remotes", type=int, default=24)
    csec.add_argument("--keep-playing", action="store_true")

    sub.add_parser("check-ui", help="Run multi-screen (Desktop/iPhone/iPad) responsive UI audit")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    base = discover_server_url(args.url)
    pid = args.project.strip() or None
    q_pid = f"?project_id={urllib.parse.quote(pid)}" if pid else ""

    if args.cmd == "status":
        cfg = _http_json(base, "GET", "/api/config")
        st = _http_json(base, "GET", "/api/studio/status")
        wk = _http_json(base, "GET", f"/api/workers{q_pid}")
        return _print_json(
            {
                "ok": bool(cfg.get("activeProjectId") or cfg.get("projects")),
                "serverUrl": base,
                "activeProjectId": cfg.get("activeProjectId"),
                "studioConnected": st.get("connected", False),
                "studios": st.get("studios", []),
                "workers": wk.get("workers", []),
            }
        )

    if args.cmd == "capture":
        angles_list = [a.strip() for a in str(args.angles or "").split(",") if a.strip()] or None
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/snapshots/capture-studio",
                {
                    "project_id": pid,
                    "title": args.title,
                    "camera_preset": args.preset,
                    "target_path": args.target,
                    "auto_decompose": bool(args.decompose),
                    "multi_angle": bool(args.multi_angle),
                    "angles": angles_list,
                },
                timeout=120.0,
            )
        )

    if args.cmd == "execute-luau":
        src = ""
        if args.file.strip():
            src = Path(args.file.strip()).read_text(encoding="utf-8", errors="replace")
        elif args.code.strip():
            src = _read_maybe_file(args.code.strip())
        if not src.strip():
            return _print_json({"ok": False, "error": "Provide --code or --file for execute-luau"})
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/studio/execute-luau",
                {"project_id": pid, "script": src, "timeout": float(args.timeout or 45.0)},
                timeout=max(60.0, float(args.timeout or 45.0) + 15.0),
            )
        )

    if args.cmd == "audit":
        return _print_json(_http_json(base, "POST", f"/api/map-director/audit{q_pid}", {}))

    if args.cmd == "isolate":
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/studio/isolate-render",
                {"project_id": pid, "target_path": args.target, "query": args.query},
            )
        )

    if args.cmd == "motion":
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/studio/capture-motion",
                {
                    "project_id": pid,
                    "target_path": args.target,
                    "query": args.query,
                    "frame_count": args.frames,
                    "interval_sec": args.interval,
                    "in_playtest": bool(args.playtest),
                    "step_luau": _read_maybe_file(args.step_luau),
                    "title": args.title,
                },
                timeout=180.0,
            )
        )

    if args.cmd == "verify-gameplay":
        keys_parsed = None
        if args.keys.strip():
            try:
                keys_parsed = json.loads(args.keys)
            except ValueError as exc:
                return _print_json({"ok": False, "error": f"Invalid --keys JSON: {exc}"})
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/studio/verify-gameplay",
                {
                    "project_id": pid,
                    "test_goal": args.goal,
                    "navigate_to": args.navigate,
                    "key_actions": keys_parsed,
                    "client_test_luau": _read_maybe_file(args.client_luau),
                    "server_test_luau": _read_maybe_file(args.server_luau),
                    "capture_motion": not bool(args.no_motion),
                    "stop_after": not bool(args.keep_playing),
                },
                timeout=200.0,
            )
        )

    if args.cmd == "worker":
        if args.worker_cmd == "spawn":
            return _print_json(
                _http_json(
                    base,
                    "POST",
                    "/api/workers",
                    {
                        "project_id": pid,
                        "role": args.role,
                        "prompt": args.prompt,
                        "title": args.title,
                        "provider": args.provider or None,
                        "model": args.model or None,
                    },
                )
            )
        if args.worker_cmd == "list":
            return _print_json(_http_json(base, "GET", f"/api/workers{q_pid}"))
        if args.worker_cmd == "reply":
            return _print_json(
                _http_json(base, "POST", f"/api/workers/{urllib.parse.quote(args.worker_id)}/reply", {"answer": args.answer})
            )
        if args.worker_cmd == "cancel":
            return _print_json(_http_json(base, "POST", f"/api/workers/{urllib.parse.quote(args.worker_id)}/cancel", {}))
        if args.worker_cmd == "wait":
            deadline = time.time() + max(5, args.timeout)
            while time.time() < deadline:
                res = _http_json(base, "GET", f"/api/workers/{urllib.parse.quote(args.worker_id)}")
                wk = res.get("worker") if isinstance(res, dict) else None
                if not wk or wk.get("status") in ("done", "error", "cancelled", "needs_you"):
                    return _print_json(res)
                time.sleep(1.0)
            return _print_json({"ok": False, "error": f"Timed out waiting for worker {args.worker_id}"})

    if args.cmd == "desktop":
        if args.desk_cmd == "apps":
            return _print_json(_http_json(base, "GET", "/api/desktop-ui/apps"))
        if args.desk_cmd == "tree":
            return _print_json(
                _http_json(
                    base,
                    "POST",
                    "/api/desktop-ui/tree",
                    {"app": args.app, "max_nodes": args.max_nodes},
                )
            )
        if args.desk_cmd == "click":
            return _print_json(
                _http_json(base, "POST", "/api/desktop-ui/click", {"app": args.app, "index": args.index})
            )
        if args.desk_cmd == "type":
            return _print_json(
                _http_json(
                    base,
                    "POST",
                    "/api/desktop-ui/type",
                    {"app": args.app, "index": args.index, "text": args.text},
                )
            )
        if args.desk_cmd == "screenshot":
            return _print_json(
                _http_json(
                    base,
                    "POST",
                    "/api/desktop-ui/screenshot",
                    {"app": args.app, "out_path": args.out, "project_id": pid},
                )
            )

    if args.cmd == "diff":
        return _print_json(_http_json(base, "GET", f"/api/diff{q_pid}"))

    if args.cmd == "usage":
        return _print_json(_http_json(base, "GET", "/api/usage"))

    if args.cmd == "notify":
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/hooks/agent-status",
                {
                    "session_id": args.session,
                    "worker_id": args.worker,
                    "state": args.state,
                    "message": args.message,
                },
            )
        )

    if args.cmd == "build":
        if args.build_cmd == "list":
            return _print_json(_http_json(base, "GET", f"/api/builds{q_pid}"))
        if args.build_cmd == "next":
            return _print_json(_http_json(base, "GET", f"/api/builds/next{q_pid}"))
        if args.build_cmd == "plan":
            return _print_json(
                _http_json(
                    base,
                    "POST",
                    "/api/builds/plan",
                    {"project_id": pid, "goal": args.goal, "summary": args.summary, "mode": args.mode},
                )
            )
        if args.build_cmd == "step":
            return _print_json(
                _http_json(
                    base,
                    "POST",
                    "/api/builds/step",
                    {
                        "project_id": pid,
                        "step_id": args.step_id,
                        "status": args.status,
                        "title": args.title or None,
                        "note": args.note or None,
                        "proof_path": args.proof or None,
                        "summary": args.summary or None,
                    },
                )
            )

    if args.cmd == "scene-graph":
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/studio/scene-graph",
                {"focus_radius": args.radius, "max_objects": args.max_objects, "grid_n": args.grid},
            )
        )

    if args.cmd == "scene-patch":
        raw_spec = _read_maybe_file(args.spec)
        try:
            patch_obj = json.loads(raw_spec)
        except ValueError as exc:
            return _print_json({"ok": False, "error": f"Invalid patch JSON: {exc}"})
        return _print_json(_http_json(base, "POST", "/api/studio/scene-patch", {"patch": patch_obj}))

    if args.cmd == "evidence":
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/studio/evidence",
                {"project_id": pid, "snapshot_id": args.snapshot},
            )
        )

    if args.cmd == "check-scripts":
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/qa/check-scripts",
                {"project_id": pid, "all_files": bool(args.all), "changed_files": args.files or None},
                timeout=60.0,
            )
        )

    if args.cmd == "check-model":
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/qa/check-model",
                {
                    "project_id": pid,
                    "path": args.path,
                    "max_triangles": args.max_tris or None,
                    "max_texture_side": args.max_tex or None,
                },
                timeout=60.0,
            )
        )

    if args.cmd == "check-security":
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/qa/check-security",
                {
                    "project_id": pid,
                    "max_remotes": args.max_remotes,
                    "stop_after": not bool(args.keep_playing),
                },
                timeout=180.0,
            )
        )

    if args.cmd == "check-ui":
        return _print_json(
            _http_json(
                base,
                "POST",
                "/api/qa/check-ui",
                {"project_id": pid},
                timeout=60.0,
            )
        )

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
