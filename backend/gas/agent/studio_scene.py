"""Live map turns use model-generated geometry and the bound map editor."""
import re

from ..engines.forest import wants_forest
from ..engines.map_editor import editable_studio_id
from ..engines.studio_bridge import is_studio_reachable
from .editor_tasks import _generated_asset


def live_scene_intent(text):
    if not re.search(r"实机|studio|当前地图|当前场景|这张地图|在地图上|在场景里", text, re.I):
        return False
    if re.search(r"预览|离线|草稿|方案|建议|测试|试跑|只看|先看|预设|本地|不改|禁止|暂时不|不写|不要|别|能否|能不能|[?？]|假如|如果|撤销|删|移除|重置|清空|替换|脚本|代码|玩法|选中|截图|图片|效果图|只读|不操作|不执行|不动|不想|如何|怎么|不在|不准|不许|不允许|不希望|先不|不做|不建|不种|不生成|请勿|讨论|可以吗|可以么|待确认|解释|never|without|preview|dry.run|do not|don.t|not\b", text, re.I):
        return False
    return wants_forest(text)


def validate_plan(data):
    if set(data) != {"parts", "count", "spacing", "glowing", "title"}:
        raise ValueError("模型返回的布局字段不完整，未写入。")
    count, spacing, glow = data["count"], data["spacing"], data["glowing"]
    if not (type(count) is int and 1 <= count <= 48 and type(spacing) in (int, float)
            and 4 <= spacing <= 30 and type(glow) is bool):
        raise ValueError("树木数量、间距或发光参数无效，未写入。")
    title = data["title"]
    if not isinstance(title, str) or not re.fullmatch(r"[\w -]{1,32}", title) or not title.strip():
        raise ValueError("树木名称无效，未写入。")
    asset = _generated_asset(data["parts"], title, glowing=glow)
    if max(asset["footprint"][::2]) > spacing:
        raise ValueError("树冠比间距宽，未写入，请增加间距。")
    return asset


async def read_target(bridge):
    studios = await bridge.list_studios(poll_attempts=2, poll_delay=0.2)
    sid = editable_studio_id(studios)
    target = next((s for s in studios if s.get("id") == sid), None)
    if not is_studio_reachable(target) or target.get("mode") != "Edit":
        raise ValueError("请只打开一个可编辑的 Studio 工程并停止试玩，未写入。")
    return tuple(target.get(k) for k in ("id", "file", "name", "placeId", "universeId"))


async def build_live_forest(agent, session_id, project, instruction, plan, emit, events, turn_id):
    """Retired legacy entry. Only the host runtime may commit a model decision."""
    raise RuntimeError("旧执行入口已停用，请通过 AgentOrchestrator.run_turn 提交。")
