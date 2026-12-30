"""Atomic UTF-8 state files shared by the local engine adapters."""

from __future__ import annotations

import json
import os
import threading
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

# Bounded stripes allow unrelated projects to write independently. Reentrant
# so a caller can hold the same lock across a read/modify/write sequence.
_LOCKS = tuple(threading.RLock() for _ in range(64))


def file_lock(path: Path):
    return _LOCKS[hash(os.path.normcase(str(path.resolve()))) % len(_LOCKS)]


def atomic_write_text(path: Path, content: str) -> None:
    with file_lock(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        stream = tmp.open("x", encoding="utf-8", newline="")
        try:
            with stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            with suppress(FileNotFoundError):
                tmp.unlink()


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
