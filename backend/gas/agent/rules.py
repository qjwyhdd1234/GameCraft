"""Extensible Custom Rules registry ('规矩') injected cleanly into AI execution lanes."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from typing import Any
import uuid

from ..config import APP_DATA_DIR

CUSTOM_RULES_PATH = APP_DATA_DIR / "custom_rules.json"

DEFAULT_RULES: list[dict[str, Any]] = [
    {
        "id": "rule_micro_fast_direct",
        "title": "极速微操直达（删/移/转/缩放/改色）",
        "scope": "micro_fast",
        "enabled": True,
        "priority": 10,
        "builtin": True,
        "content": "删除、移动、旋转、缩放、改色、显隐单个部件或模型时，严禁先读无关 SKILL.md 或做全图审计，直接一步精准执行并用 1-2 句汇报结果。",
    },
    {
        "id": "rule_protect_existing",
        "title": "保护既有成品防误伤",
        "scope": "always",
        "enabled": True,
        "priority": 20,
        "builtin": True,
        "content": "修改场景或代码时，严禁删除、挪动或覆盖用户未提及的已完成建筑、板块与正常功能模块；改动实时场景必须支持 Ctrl+Z 撤销。",
    },
    {
        "id": "rule_concise_transparent",
        "title": "直奔结果、绝不敷衍",
        "scope": "always",
        "enabled": True,
        "priority": 30,
        "builtin": True,
        "content": "回复直奔重点（改了哪、结果如何、报错原因是什么），不堆砌空话；未实测通过绝不宣称完成。",
    },
]

VALID_SCOPES = (
    "always",
    "micro_fast",
    "character_outfit",
    "scene_prop_foliage",
    "map_level",
    "gameplay_system",
    "ui_hud",
    "animation_vfx",
    "debug_qa_opt",
    "design_orchestration",
    # Backward-compatible broad scopes
    "modeling",
    "map",
    "scripting",
)

_DOMAIN_LEGACY_SCOPE_ALIASES: dict[str, tuple[str, ...]] = {
    "character_outfit": ("modeling",),
    "scene_prop_foliage": ("modeling",),
    "map_level": ("map",),
    "gameplay_system": ("scripting",),
    "ui_hud": ("scripting",),
    "animation_vfx": ("modeling", "scripting"),
    "debug_qa_opt": ("scripting",),
    "design_orchestration": (),
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class RulesStore:
    """File-backed user rules store (`APP_DATA_DIR/custom_rules.json`)."""

    _LOCK = threading.RLock()

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or CUSTOM_RULES_PATH

    def _ensure_loaded(self) -> list[dict[str, Any]]:
        with self._LOCK:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
                    items = raw.get("rules") if isinstance(raw, dict) else (raw if isinstance(raw, list) else None)
                    if isinstance(items, list):
                        return [self._normalize_rule(r) for r in items if isinstance(r, dict)]
                except (OSError, ValueError):
                    # File exists but temporarily unreadable/corrupt: return defaults in memory WITHOUT wiping disk file
                    return [self._normalize_rule(r) for r in DEFAULT_RULES]
            defaults = [self._normalize_rule(r) for r in DEFAULT_RULES]
            self._save(defaults)
            return defaults

    def _normalize_rule(self, r: dict[str, Any]) -> dict[str, Any]:
        scope = str(r.get("scope") or "always").strip().lower()
        if scope not in VALID_SCOPES:
            scope = "always"
        try:
            prio = int(r.get("priority", 50))
        except (TypeError, ValueError):
            prio = 50
        return {
            "id": str(r.get("id") or f"rule_{uuid.uuid4().hex[:8]}"),
            "title": str(r.get("title") or "未命名规矩").strip()[:80],
            "scope": scope,
            "enabled": bool(r.get("enabled", True)),
            "priority": max(1, min(999, prio)),
            "builtin": bool(r.get("builtin", False)),
            "content": str(r.get("content") or "").strip()[:1200],
            "updatedAt": str(r.get("updatedAt") or _now_iso()),
        }

    def _save(self, rules: list[dict[str, Any]]) -> None:
        with self._LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "rules": rules}
            tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex[:6]}.tmp")
            try:
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                tmp.replace(self.path)
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

    def list_rules(self) -> list[dict[str, Any]]:
        with self._LOCK:
            rules = self._ensure_loaded()
            return sorted(rules, key=lambda x: (x["priority"], x["title"]))

    def create_rule(
        self,
        *,
        title: str,
        content: str,
        scope: str = "always",
        enabled: bool = True,
        priority: int = 50,
    ) -> dict[str, Any]:
        with self._LOCK:
            rules = self._ensure_loaded()
            rule = self._normalize_rule(
                {
                    "id": f"rule_{uuid.uuid4().hex[:8]}",
                    "title": title,
                    "content": content,
                    "scope": scope,
                    "enabled": enabled,
                    "priority": priority,
                    "builtin": False,
                    "updatedAt": _now_iso(),
                }
            )
            rules.append(rule)
            self._save(rules)
            return rule

    def update_rule(self, rule_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        with self._LOCK:
            rules = self._ensure_loaded()
            updated: dict[str, Any] | None = None
            for idx, r in enumerate(rules):
                if r["id"] == rule_id:
                    merged = {**r, **{k: v for k, v in patch.items() if k in ("title", "content", "scope", "enabled", "priority")}}
                    merged["updatedAt"] = _now_iso()
                    updated = self._normalize_rule(merged)
                    rules[idx] = updated
                    break
            if updated is not None:
                self._save(rules)
            return updated

    def delete_rule(self, rule_id: str) -> bool:
        with self._LOCK:
            rules = self._ensure_loaded()
            next_rules = [r for r in rules if r["id"] != rule_id]
            if len(next_rules) == len(rules):
                return False
            self._save(next_rules)
            return True

    def build_prompt_block(
        self,
        *,
        lane: str = "fast",
        user_text: str = "",
        workflow_domain: str = "",
    ) -> tuple[str, list[str]]:
        """Compile active rules matching the current lane & 8-domain workflow into a compact prompt section."""
        rules = [r for r in self.list_rules() if r.get("enabled") and r.get("content")]
        if not rules:
            return "", []
        low = (user_text or "").lower()
        active_scopes = {"always"}
        if lane in ("micro_fast", "micro_direct"):
            active_scopes.add("micro_fast")
        dom = (workflow_domain or "").strip().lower()
        if dom and dom in VALID_SCOPES and dom != "always":
            active_scopes.add(dom)
            for alias in _DOMAIN_LEGACY_SCOPE_ALIASES.get(dom, ()):
                active_scopes.add(alias)
        else:
            if any(k in low for k in ("建模", "模型", "mesh", "glb", "blender", "sculta", "forma", "材质", "贴图")):
                active_scopes.update({"modeling", "character_outfit", "scene_prop_foliage"})
            if any(k in low for k in ("地图", "场景", "地形", "植被", "草", "光影", "效果图", "板块")):
                active_scopes.update({"map", "map_level"})
            if any(k in low for k in ("脚本", "luau", "ui", "hud", "玩法", "系统", "交互", "bug", "报错")):
                active_scopes.update({"scripting", "gameplay_system", "ui_hud", "debug_qa_opt"})
            if any(k in low for k in ("骨骼", "动画", "动作", "特效", "vfx", "步态")):
                active_scopes.add("animation_vfx")

        matched = [r for r in rules if r["scope"] in active_scopes]
        if not matched:
            return "", []
        lines = ["=== 用户自定义规矩（必须严格遵守） ==="]
        applied_titles: list[str] = []
        for idx, r in enumerate(matched, start=1):
            lines.append(f"{idx}. 【{r['title']}】{r['content']}")
            applied_titles.append(r["title"])
        return "\n".join(lines), applied_titles
