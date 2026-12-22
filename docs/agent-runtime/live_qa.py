"""Opt-in macOS end-to-end check. Uses real Antigravity quota and edits only the named QA place."""

import argparse
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile
import time
import uuid

import httpx


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify(client, data, studio_id):
    def target():
        studios = client.get("/api/studio/status", timeout=30).raise_for_status().json()["studios"]
        require(len(studios) == 1, "Open only the QA Studio instance")
        studio = studios[0]
        require(
            studio.get("file") == "GameCraft-QA-0103.rbxlx"
            and studio.get("id") == studio_id
            and studio.get("mode") == "Edit",
            "Unexpected Studio project or instance",
        )

    target()
    root = data / "EmptyProject"
    root.mkdir()
    pid = client.post("/api/projects", json={"root": str(root)}).raise_for_status().json()["activeProjectId"]
    sid = (
        client.post("/api/sessions", json=dict(project_id=pid, title="Agent QA", provider="cli_agy"))
        .raise_for_status()
        .json()["id"]
    )
    tag = "QA" + uuid.uuid4().hex[:8]
    req = dict(
        session_id=sid,
        project_id=pid,
        request_id=tag,
        message=f"请在当前 Studio 实机工程先读取选区，再只新增一个名为 {tag} 的原创微型航标，坐标 (40,64,15)，用 3 到 5 个不同部件。不要触碰原有对象，不保存，不发布，不写文件，不试玩。",
    )

    def ask(payload):
        target()
        result = client.post("/api/chat/turn", json=payload, timeout=480).raise_for_status().json()
        metrics = result.get("workflow", {}).get("metrics", {})
        print(
            tag,
            result.get("runId"),
            result.get("status"),
            metrics.get("effectiveModel"),
            metrics.get("durationSec"),
        )
        return result

    def operations():
        with sqlite3.connect(data / "studio.sqlite3") as conn:
            return conn.execute("SELECT run,tool,state,result FROM agent_operations").fetchall()

    try:
        first = ask(req)
        require(first.get("ok") and first.get("mutated"), first.get("reply", "No verified write"))
        require(first["workflow"]["metrics"]["effectiveModel"] == "gemini-4-neon-high", "Model mismatch")
        require(ask(req)["runId"] == first["runId"], "Duplicate turn")
        ops = operations()
        require(len(ops) == 1 and ops[0][1:3] == ("scene.create", "verified"), "Unexpected writes")
        evidence = json.loads(ops[0][3])["evidence"]
        require(
            evidence["studioId"] == studio_id and 3 <= len(evidence["changedIds"]) <= 5,
            "Wrong target or part count",
        )
    finally:
        for run, tool, status, _ in reversed(operations()):
            if tool == "scene.create" and status == "verified":
                target()
                undo = (
                    client.post(
                        "/api/agent/undo", json=dict(projectId=pid, sessionId=sid, undoToken=run), timeout=90
                    )
                    .raise_for_status()
                    .json()
                )
                require(undo.get("ok"), "Undo failed. Inspect QA instance and keep the case directory")
    require(ask(req)["status"] == "undone", "Replayed an undone request")
    result = ask(
        dict(
            req,
            request_id=tag + "R",
            message="只读检查当前 Studio 选区，请告诉我选中了几个部件，不要创建、修改或保存。",
        )
    )
    require(result.get("ok") and not result["mutated"] and len(operations()) == 1, "Read-only result failed")
    print("PASS")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qa-studio-id", required=True)
    args = parser.parse_args()
    app = Path(__file__).resolve().parents[2] / "dist/GameCraft.app/Contents/MacOS/GameCraft"
    data = Path(tempfile.mkdtemp(prefix="gc-live-qa-"))
    print("Isolated QA logs", data, flush=True)
    port = free_port()
    config = dict(
        engine=dict(
            provider="cli_agy",
            model="gemini-4-neon-high",
            effort="high",
            autoSaveStudioAfterEdit=False,
            autoCaptureAfterEdit=False,
        ),
        mcpGateway=dict(port=free_port(), autoStart=False, tunnelMode="none"),
    )
    (data / "config.json").write_text(json.dumps(config))
    env = {k: os.environ[k] for k in ("HOME", "PATH", "USER", "LANG") if k in os.environ}
    env.update(DREAMCRAFT_DATA_DIR=str(data), TMPDIR=str(data))
    with subprocess.Popen([app, "--server-only", "--port", str(port)], cwd=data, env=env) as proc:
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10) as client:
                for _ in range(300):
                    require(proc.poll() is None, "GameCraft exited during startup")
                    try:
                        if client.get("/api/health").raise_for_status().json()["agentReady"]:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.2)
                else:
                    raise TimeoutError("GameCraft not ready")
                verify(client, data, args.qa_studio_id)
        finally:
            proc.terminate()
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
