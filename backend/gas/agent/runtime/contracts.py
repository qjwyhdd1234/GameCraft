from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import uuid


def uid(prefix):
    return prefix + "_" + uuid.uuid4().hex


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False, sort_keys=True)


def digest(data):
    return hashlib.sha256(encode(data).encode()).hexdigest()


@dataclass(frozen=True)
class Binding:
    provider: str
    model: str
    effort: str


@dataclass(frozen=True)
class Decision:
    kind: str
    message: str
    tool: str
    args: dict
    final: bool = False

    @classmethod
    def parse(cls, text):
        raw = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip(), flags=re.I)

        def unique(items):
            d = dict(items)
            if len(d) != len(items):
                raise ValueError("重复字段")
            return d

        item = json.loads(raw, object_pairs_hook=unique)
        encode(item)
        if not isinstance(item, dict) or set(item) - {"kind", "message", "tool", "args", "final"}:
            raise ValueError("未知的决策字段")
        decision = cls(
            item.get("kind"),
            item.get("message", ""),
            item.get("tool", ""),
            item.get("args", {}),
            item.get("final", False),
        )
        if type(decision.final) is not bool or (decision.final and decision.kind != "call"):
            raise ValueError("仅允许最终操作请求确认结束")
        if (
            not isinstance(decision.message, str)
            or not isinstance(decision.args, dict)
            or not isinstance(decision.tool, str)
        ):
            raise ValueError("工具格式错误")
        if decision.kind in ("call", "observe"):
            if not decision.tool:
                raise ValueError("缺少工具名")
        elif (
            decision.kind not in ("finish", "clarify", "propose")
            or decision.tool
            or decision.args
            or not decision.message.strip()
        ):
            raise ValueError("结束或追问需要明确答复")
        return decision
