"""Only model-authored, explicitly public text goes to the chat. Never dispatch from a prefix."""
import json
import re

from .provider_contracts import strip_sensitive_payload


_PREFIX = re.compile(
    r'^\s*(?:\x60{3}(?:json)?\s*)?\{\s*'
    r'(?:"kind"\s*:\s*"(?:observe|call)"\s*,\s*'
    r'(?:"tool"\s*:\s*"[a-zA-Z0-9_.-]+"\s*,\s*)?)?"progress"\s*:\s*(?=")'
)
_ANSWER = re.compile(
    r'^\s*(?:\x60{3}json\s*)?\{\s*"kind"\s*:\s*"finish"\s*,\s*'
    r'(?:"outcome"\s*:\s*"(?:answer|completed|cannot_complete|declined)"\s*,\s*)?'
    r'"message"\s*:\s*(?=")'
)
_PRIVATE = re.compile(
    r"(?i)<\s*/?\s*(?:think|thinking|analysis|reasoning|tool_call)\b|"
    r"undoToken|(?:meshundo|effectundo|undo):|(?:api[_-]?key|password|access[_-]?token|secret)\s*[:=]|"
    r"Bearer\s+\S|sk-[a-z0-9_-]{8,}|['\"](?:args|tool|kind|calls|reasoning|systemPrompt)['\"]\s*:"
)
_INTERNAL_VISIBLE = re.compile(r"\b(?:project\.(?:patch|create|replace_file|commit_stage)|tools\.(?:describe|load)|sprite\.[a-z_]+|godot\.[a-z_]+)\b|\b(?:spv|plv)_[0-9a-f]+(?:_[0-9a-f]+)?\b", re.I)


def public_note(value):
    if not isinstance(value, str) or len(value) > 640:
        return ""
    text = value.strip()
    if not text or _PRIVATE.search(text) or strip_sensitive_payload(text) != text:
        return ""
    if any(0xD800 <= ord(c) <= 0xDFFF for c in text):
        return ""
    text = _INTERNAL_VISIBLE.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def read_prefix(prefix):
    """Stream closed phrases of the first public string. Never parse nested arguments."""
    match = _PREFIX.match(prefix)
    if not match:
        return ""
    try:
        value, end = json.JSONDecoder().raw_decode(prefix, match.end())
    except json.JSONDecodeError as exc:
        if exc.msg != "Unterminated string starting at":
            return ""
        # Decode whole JSON escapes before displaying any text. Buffer the
        # incomplete phrase so split credentials and tags cannot sneak through.
        try:
            partial = json.loads(prefix[match.end():] + '"')
        except ValueError:
            return ""
        if not public_note(partial):
            return ""
        end = max(partial.rfind(c) for c in "。！？；，\n") + 1
        return public_note(partial[:end])
    if not prefix[end:].lstrip().startswith((",", "}")):
        return ""
    return public_note(value)


def read_answer_prefix(prefix):
    """Preview only a top-level finish message, never a nested tool argument.

    A preview is replaceable, plain text, and never a persisted reply or a tool
    instruction. Hold incomplete words, escapes and possible private fields.
    """
    match = _ANSWER.match(prefix)
    if not match or len(prefix) > 16384:
        return ""
    try:
        value, end = json.JSONDecoder().raw_decode(prefix, match.end())
        if not prefix[end:].lstrip().startswith(("}", ",")):
            return ""
    except json.JSONDecodeError as exc:
        if exc.msg != "Unterminated string starting at":
            return ""
        try:
            value = json.loads(prefix[match.end():] + '"')
        except ValueError:
            return ""
        # Use boundaries from the provider's actual text. Never simulate typing.
        end = max(value.rfind(c) for c in "。！？；，、\n \t") + 1
        value = value[:end]
    if not value or _PRIVATE.search(value) or strip_sensitive_payload(value) != value:
        return ""
    if any(0xD800 <= ord(c) <= 0xDFFF for c in value):
        return ""
    return value.strip()


async def publish(ctx, emit, turn_tel, step, value, after_tools, *, promote=False):
    text = public_note(value)
    if not text:
        return
    notes = ctx.setdefault("_modelCommentary", [])
    note = {"step": step, "text": text, "afterTools": after_tools}
    if notes and notes[-1]["step"] == step:
        prev = notes[-1]["text"]
        if text == prev or not text.startswith(prev):
            return
        notes[-1] = note
    else:
        notes.append(note)
    turn_tel.mark_event("firstModelText")
    turn_tel.mark_first_useful()
    await emit({"type": "assistant_commentary", "source": "model", "promote": promote, **note})
    turn_tel.mark_first_user_visible("text")


def dedupe_terminal_reply(ctx, reply):
    """Drop only an identical final commentary note before persistence."""
    text = public_note(reply)
    notes = ctx.get("_modelCommentary")
    if not text or not isinstance(notes, list) or not notes:
        return False
    last = notes[-1]
    if isinstance(last, dict) and public_note(last.get("text")) == text:
        notes.pop()
        return True
    return False
