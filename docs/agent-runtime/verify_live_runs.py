"""Verify the exported, redacted evidence from real runs. No API calls or writes."""

import json
import sys
from pathlib import Path


def check(runs):
    expected = {
        "first": ["scene.create", "scene.patch"],
        "file": ["project.create"],
        "web": ["model.create", "model.patch"],
        "voice": ["stage.edit"],
        "entity": ["stage.edit"],
        "cross2": ["stage.edit", "stage.refine"],
        "buildcase": ["model.create", "model.patch", "model.create"],
        "steer": ["stage.edit"],
        "pack2": ["scene.create", None],
        "final": [None],
    }
    if not isinstance(runs, dict) or runs.get("schemaVersion", 1) != 1:
        raise ValueError("Expected GameCraft live run evidence v1 (object of suite arrays).")
    missing = [name for name in expected if not isinstance(runs.get(name), list)]
    if missing:
        raise ValueError("Incompatible GameCraft live run evidence v1. Missing suites: " + ", ".join(missing))
    for suite, tools in expected.items():
        if len(runs[suite]) != len(tools):
            raise ValueError(f"{suite} missing final results")
        for run, tool in zip(runs[suite], tools):
            label = run["run"]
            metrics = run["metrics"]
            if metrics["provider"] != "cli_agy" or metrics["effectiveModel"] != "gemini-4-neon-high":
                raise ValueError(f"{label} selected model mismatch")
            if run["state"] not in {"completed", "undone", "answered"}:
                raise ValueError(f"{label} unfinished")
            events = run["events"]
            responses = [
                i for i, e in enumerate(events) if e["kind"] == "model.response" and e["cli_process_started"]
            ]
            if not responses or not metrics["validResponses"]:
                raise ValueError(f"{label} missing model response")
            writes = [i for i, e in enumerate(events) if e["kind"] == "tool" and e["mutated"]]
            if len(writes) != int(tool is not None):
                raise ValueError(f"{label} unexpected mutation count")
            if tool:
                event = events[writes[0]]
                if not event["verified"] or event["tool"] != tool or writes[0] <= responses[0]:
                    raise ValueError(f"{label} invalid evidence chain")
                if tool.startswith("scene."):
                    ops = [op for op in run["operations"] if op["tool"] == tool]
                    if len(ops) != 1 or ops[0]["state"] != "undone":
                        raise ValueError(f"{label} cleanup missing")
                    ev = ops[0]["evidence"]
                    if ev["studioFile"] != "GameCraft-QA-0103.rbxlx" or not ev["changedIds"]:
                        raise ValueError(f"{label} wrong Studio target")
                if suite == "steer" and not any(e["kind"] == "steer" for e in events[: writes[0]]):
                    raise ValueError("Steering did not precede mutation")
            print(suite, label, tool or "read only", metrics["durationSec"])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python verify_live_runs.py REDACTED_RUNS_V1.json")
    try:
        check(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise SystemExit(f"Invalid live run evidence (v1): {exc}") from None
