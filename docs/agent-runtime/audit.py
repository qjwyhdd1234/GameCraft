"""Read-only decision probes. Run with the repository Python from the repo root.
No model call, bridge, real selection, user logs, or project files are needed.
"""
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
sys.dont_write_bytecode = True


def probe():
    from gas.agent.basic_models import model_subject
    from gas.agent.runtime.tools import registry
    from gas.agent.models import _resolve_agy_model_and_effort
    from gas.agent.studio_scene import live_scene_intent
    from gas.agent.telemetry import TurnMetricsAccumulator
    from gas.agent.tools import get_tool_schemas
    from gas.agent.workflow import detect_cli_mutations, resolve_execution_speed
    from gas.engines.intent_resolution import resolve_intent
    from gas.engines.voice_navigation import match_navigation

    pick = {"anchor": {"kind": "roblox_studio", "primary": {
        "hitInstance": {"fullName": "Workspace.QA.Block"}}}}
    edits = []
    for text in ("不要改成红色", "先不要往右移3格", "不用把它移到(1,2,3)",
                 "往右移3格可以吗", "删除这个模型？", "请把它改成红色"):
        intent = resolve_intent(text, has_pick=True)
        speed = resolve_execution_speed("auto", text, has_picks=True)
        visible = registry({"engineKind": "roblox", "mode": "ask", "selection": [pick]})
        edits.append(dict(text=text, strategy=intent["strategy"], risk=intent["riskLevel"],
                          speed=speed["resolved"], readOnlyTools=sorted(visible)))

    events = {}
    for detail in ('gamecraft execute-luau --code "return 2+2"', 'echo gamecraft scene-patch',
                   'cat sample.luau', 'echo snapshot'):
        flags = detect_cli_mutations([dict(tool="command_execution", ok=True, detail=detail)], "")
        events[detail] = sorted(key for key, value in flags.items() if value)

    def names(domain):
        schemas = get_tool_schemas(workflow_domain=domain)
        return {row.get("name") or row["function"]["name"] for row in schemas}

    map_tools, gameplay_tools = names("map_level"), names("gameplay_system")
    acc = TurnMetricsAccumulator(provider="cli_codex")
    acc.add_usage(None)
    return dict(
        kind="offline_pure_functions", actualWrites=0, onlineRequests=0,
        selectionParsing=edits, eventInference=events,
        voiceNavigation={s: match_navigation(s) for s in ("打开地图编辑器", "复制当前部件")},
        editorSubject={s: model_subject(s) for s in ("做一个木桶", "做一个日晷", "做一个日晷的模型", "做一个日晷的模型，铜质")},
        scenePredicate={s: live_scene_intent(s) for s in ("给我把实机画面里的场景变成一片梦幻的童话森林",
                                                         "给我把实机画面里的场景变成一片梦幻的童话村庄")},
        toolSchemas=dict(mapCount=len(map_tools), gameplayCount=len(gameplay_tools),
                         onlyInMapVsGameplay=sorted(map_tools - gameplay_tools)),
        agyMicroFast={s: _resolve_agy_model_and_effort(s, "high", micro_fast=True)[0]
                      for s in ("gemini-4-neon-high", "gemini-helium-high")},
        usageMissingCounter=acc.llm_calls,
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="gc-audit-") as scratch:
        os.environ.update(HOME=scratch, GAMECRAFT_DATA_DIR=str(Path(scratch) / "data"))
        print(json.dumps(probe(), ensure_ascii=False, indent=2))
