"""Batch 6 (F · M4 小范围试用): Adaptive Builder, Partial Rework, Creative Card,
Model Experience Ledger, and Time-Boxed Autonomous Run Guardrails.
"""
from __future__ import annotations

import copy
import json
import math
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

VALID_DIMENSIONS = ("code", "spatial", "visual", "tool_use")
VALID_TASK_PROFILES = (
    "explicit_deterministic",
    "heavy_manual_edits",
    "clear_new_gameplay",
    "new_project_with_track_record",
)
FORBIDDEN_AUTONOMOUS_ACTIONS = (
    "purchase",
    "paid_checkout",
    "publish_public",
    "publish_store",
    "delete_project",
    "transfer_ownership",
)
DEFAULT_BUDGET = {
    "maxCostUsd": 2.0,
    "maxDurationSec": 300.0,
    "maxReworks": 3,
    "maxSteps": 12,
}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class CreativeCardManager:
    """Stores project creative card & evaluates proposed expansions before creator decision."""

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "creative_cards.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._state = self._load()

    def _load(self) -> Dict[str, Any]:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("cards", {})
                    data.setdefault("decisions", {})
                    data.setdefault("branches", {})
                    return data
            except Exception:
                pass
        return {"cards": {}, "decisions": {}, "branches": {}}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
        payload = json.dumps(self._state, ensure_ascii=False, indent=2)
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def upsert_card(
        self,
        *,
        project_id: str,
        player_role: str,
        core_loop: str,
        target_emotion: str,
        unique_rule: str,
        must_preserve: List[str],
    ) -> Dict[str, Any]:
        with self._lock:
            card = {
                "projectId": project_id,
                "playerRole": player_role,
                "coreLoop": core_loop,
                "targetEmotion": target_emotion,
                "uniqueRule": unique_rule,
                "mustPreserve": list(must_preserve or []),
                "updatedAt": _now_iso(),
            }
            self._state.setdefault("cards", {})[project_id] = card
            self._save()
            return copy.deepcopy(card)

    def get_card(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            c = self._state.get("cards", {}).get(project_id)
            return copy.deepcopy(c) if c else None

    def list_decisions(self, project_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._state.get("decisions", {}).get(project_id, []))

    def list_branches(self, project_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._state.get("branches", {}).get(project_id, []))

    def record_decision(
        self,
        *,
        project_id: str,
        decision: str,
        proposal_summary: str = "",
        conflicts: Optional[List[str]] = None,
        updated_card: Optional[Dict[str, Any]] = None,
        branch_name: str = "",
    ) -> Dict[str, Any]:
        dec = str(decision or "").strip().lower()
        if dec not in ("keep", "update", "branch"):
            return {"ok": False, "error": f"invalid_decision:{decision}", "statusCode": 400}
        with self._lock:
            cards = self._state.setdefault("cards", {})
            card = cards.get(project_id)
            if not card:
                return {"ok": False, "error": f"creative_card_not_found:{project_id}", "statusCode": 404}
            record: Dict[str, Any] = {
                "id": f"dec_{uuid.uuid4().hex[:8]}",
                "decision": dec,
                "at": _now_iso(),
                "proposalSummary": str(proposal_summary or "").strip(),
                "conflicts": [str(c) for c in (conflicts or [])],
            }
            branch: Optional[Dict[str, Any]] = None
            allowed_fields = ("playerRole", "coreLoop", "targetEmotion", "uniqueRule", "mustPreserve")
            if dec == "update" and isinstance(updated_card, dict):
                for key in allowed_fields:
                    if key in updated_card:
                        if key == "mustPreserve":
                            card[key] = [str(x) for x in (updated_card[key] or [])]
                        else:
                            card[key] = str(updated_card[key] or "")
                card["updatedAt"] = _now_iso()
            elif dec == "branch":
                branch_id = f"branch_{uuid.uuid4().hex[:8]}"
                b_card = copy.deepcopy(card)
                if isinstance(updated_card, dict):
                    for key in allowed_fields:
                        if key in updated_card:
                            if key == "mustPreserve":
                                b_card[key] = [str(x) for x in (updated_card[key] or [])]
                            else:
                                b_card[key] = str(updated_card[key] or "")
                b_card["updatedAt"] = _now_iso()
                branch = {
                    "id": branch_id,
                    "projectId": project_id,
                    "name": str(branch_name or "").strip() or f"创意分支 {record['id'][-4:]}",
                    "createdAt": _now_iso(),
                    "sourceDecisionId": record["id"],
                    "proposalSummary": record["proposalSummary"],
                    "card": b_card,
                }
                self._state.setdefault("branches", {}).setdefault(project_id, []).append(branch)
                record["branchId"] = branch_id

            card["lastDecision"] = copy.deepcopy(record)
            self._state.setdefault("decisions", {}).setdefault(project_id, []).append(record)
            self._save()
            result: Dict[str, Any] = {
                "ok": True,
                "decision": dec,
                "projectId": project_id,
                "record": copy.deepcopy(record),
                "card": copy.deepcopy(card),
            }
            if branch is not None:
                result["branch"] = copy.deepcopy(branch)
            return result

    def evaluate_expansion(self, project_id: str, proposal: str, touches: List[str]) -> Dict[str, Any]:
        card = self.get_card(project_id)
        if not card:
            return {"ok": False, "error": f"creative_card_not_found:{project_id}"}
        touches_low = [str(t).lower() for t in (touches or [])]
        conflicts = [item for item in card["mustPreserve"] if any(item.lower() in t or t in item.lower() for t in touches_low)]
        return {
            "ok": True,
            "projectId": project_id,
            "proposal": proposal,
            "conflictsWithMustPreserve": conflicts,
            "requiresCreatorDecision": True,
            "allowedDecisions": ["keep", "update", "branch"],
            "impactSummary": (
                f"Proposal touches preserved elements: {', '.join(conflicts)}"
                if conflicts
                else "No direct conflict with mustPreserve items; review against uniqueRule before applying."
            ),
        }


class ModelExperienceLedger:
    """Tracks per-model, per-dimension, per-taskType outcomes for offline strategy comparison."""

    MAX_LEDGER_RECORDS = 2000

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "model_experience_ledger.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._state = self._load()

    def _load(self) -> Dict[str, Any]:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {"records": []}

    def _save(self) -> None:
        self.path.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")

    def record(
        self,
        *,
        model_id: str,
        dimension: str,
        task_type: str,
        strategy: str,
        first_pass: bool,
        final_pass: bool,
        rework_count: int,
        duration_sec: float,
        cost_usd: float,
        provider: str = "",
        engine: str = "",
        skill_ids: Optional[List[str]] = None,
        skill_mode: str = "",
        experience_tokens: int = 0,
        tool_tokens: int = 0,
    ) -> Dict[str, Any]:
        if dimension not in VALID_DIMENSIONS:
            raise ValueError(f"invalid dimension: {dimension}")
        rec = {
            "source": "verified",
            "recordId": f"exp_{uuid.uuid4().hex[:8]}",
            "modelId": model_id,
            "provider": (provider or "").strip(),
            "engine": (engine or "").strip(),
            "dimension": dimension,
            "taskType": task_type,
            "strategy": strategy,
            "firstPass": bool(first_pass),
            "finalPass": bool(final_pass),
            "reworkCount": int(rework_count),
            "durationSec": round(float(duration_sec), 3),
            "costUsd": round(float(cost_usd), 4),
            "skillIds": list(skill_ids or []),
            "skillMode": (skill_mode or "").strip(),
            "experienceTokens": int(experience_tokens or 0),
            "toolTokens": int(tool_tokens or 0),
            "createdAt": _now_iso(),
        }
        records = self._state.setdefault("records", [])
        records.append(rec)
        if len(records) > self.MAX_LEDGER_RECORDS:
            self._state["records"] = records[-self.MAX_LEDGER_RECORDS :]
        self._save()
        return copy.deepcopy(rec)

    def summarize(
        self,
        *,
        model_id: Optional[str] = None,
        dimension: Optional[str] = None,
        task_type: Optional[str] = None,
        strategy: Optional[str] = None,
        provider: Optional[str] = None,
        engine: Optional[str] = None,
    ) -> Dict[str, Any]:
        prov_f = (provider or "").strip()
        eng_f = (engine or "").strip()
        recs = [
            r for r in self._state.get("records", [])
            if r.get("source") == "verified"
            and (not model_id or r.get("modelId") == model_id)
            and (not dimension or r.get("dimension") == dimension)
            and (not task_type or r.get("taskType") == task_type)
            and (not strategy or r.get("strategy") == strategy)
            and (not prov_f or (r.get("provider") or "") == prov_f)
            and (not eng_f or (r.get("engine") or "") == eng_f)
        ]
        n = len(recs)
        if n == 0:
            return {"samples": 0, "firstPassRate": 0.0, "finalPassRate": 0.0, "avgReworks": 0.0, "avgDurationSec": 0.0, "avgCostUsd": 0.0}
        return {
            "samples": n,
            "firstPassRate": round(sum(1 for r in recs if r["firstPass"]) / n, 3),
            "finalPassRate": round(sum(1 for r in recs if r["finalPass"]) / n, 3),
            "avgReworks": round(sum(r["reworkCount"] for r in recs) / n, 3),
            "avgDurationSec": round(sum(r["durationSec"] for r in recs) / n, 3),
            "avgCostUsd": round(sum(r["costUsd"] for r in recs) / n, 4),
        }

    def compare_strategies(self, *, task_type: str, model_id: Optional[str] = None) -> Dict[str, Any]:
        fixed = self.summarize(model_id=model_id, task_type=task_type, strategy="fixed_pipeline")
        adaptive = self.summarize(model_id=model_id, task_type=task_type, strategy="adaptive_pipeline")
        recommended = "fixed_pipeline"
        reason = "insufficient_samples_fallback_to_fixed"
        if adaptive["samples"] >= 3 and fixed["samples"] >= 1:
            if adaptive["finalPassRate"] >= fixed["finalPassRate"] and adaptive["avgCostUsd"] <= fixed["avgCostUsd"] * 1.15:
                recommended = "adaptive_pipeline"
                reason = "adaptive_matches_or_beats_fixed_within_budget"
            else:
                reason = "fixed_pipeline_more_reliable_or_cheaper"
        return {
            "ok": True,
            "taskType": task_type,
            "modelId": model_id,
            "fixed_pipeline": fixed,
            "adaptive_pipeline": adaptive,
            "recommendedStrategy": recommended,
            "reason": reason,
        }


class AdaptiveBuildManager:
    """M4 small-scope adaptive builder with budget caps, partial rework, permission guardrails, and original-snapshot rollback."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "adaptive_runs.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.cards = CreativeCardManager(self.data_dir)
        self.ledger = ModelExperienceLedger(self.data_dir)
        self._state = self._load()

    def _load(self) -> Dict[str, Any]:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {"runs": {}}

    def _save(self) -> None:
        self.path.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def check_permission_guardrail(requested_actions: List[str]) -> Dict[str, Any]:
        blocked = [a for a in (requested_actions or []) if str(a).strip().lower() in FORBIDDEN_AUTONOMOUS_ACTIONS]
        if blocked:
            return {
                "allowed": False,
                "blockedRequiresHumanApproval": True,
                "blockedActions": blocked,
                "reason": "Autonomous runs never receive purchase, publish, or destructive ownership permissions.",
            }
        return {"allowed": True, "blockedRequiresHumanApproval": False, "blockedActions": []}

    def select_strategy(self, *, task_profile: str, model_id: str, task_type: str) -> Dict[str, Any]:
        if task_profile == "explicit_deterministic":
            return {"strategy": "local_deterministic", "reason": "Explicit single-target task uses deterministic tool + readback."}
        if task_profile == "heavy_manual_edits":
            return {"strategy": "scoped_incremental", "reason": "Heavy manual edits require small scoped steps preserving user work."}
        if task_profile == "clear_new_gameplay":
            return {"strategy": "modular_fixed_pipeline", "reason": "Generate and test independent modules separately, then integrate."}
        stats = self.ledger.summarize(model_id=model_id, task_type=task_type)
        if stats["samples"] >= 3 and stats["finalPassRate"] >= 0.75:
            return {
                "strategy": "adaptive_pipeline",
                "reason": f"Model has {stats['samples']} verified samples ({stats['finalPassRate']*100:.0f}% pass); adaptive build allowed.",
                "stats": stats,
            }
        return {
            "strategy": "fixed_pipeline",
            "reason": f"Insufficient verified track record (samples={stats['samples']}, pass={stats['finalPassRate']}); falling back to fixed_pipeline.",
            "stats": stats,
        }

    def run_timeboxed_build(
        self,
        *,
        project_id: str,
        model_id: str,
        task_type: str,
        task_profile: str = "new_project_with_track_record",
        modules: List[Dict[str, Any]],
        original_snapshot: Dict[str, Any],
        budget: Optional[Dict[str, Any]] = None,
        requested_actions: Optional[List[str]] = None,
        dimension: str = "code",
    ) -> Dict[str, Any]:
        guard = self.check_permission_guardrail(requested_actions or [])
        if not guard["allowed"]:
            return {"ok": False, "guardrail": guard, "error": "forbidden_autonomous_action"}
        # Payload assertions are examples, never measurements. Only independent
        # verification may call ledger.record; legacy unlabelled samples are excluded.
        if not modules:
            return {"ok": False, "error": "empty_build", "simulation": True}
        if any(not isinstance(m, dict) or not str(m.get("name") or "").strip()
               or not isinstance(m.get("firstPass"), bool)
               or ("reworkPass" in m and not isinstance(m["reworkPass"], bool)) for m in modules):
            return {"ok": False, "error": "invalid_simulation_module"}
        b = {**DEFAULT_BUDGET, **(budget or {})}
        if any(type(b[k]) not in (float, int) or not math.isfinite(b[k]) or b[k] < 0 for k in DEFAULT_BUDGET):
            return {"ok": False, "error": "invalid_budget_bounds"}
        steps_left = int(b["maxSteps"])
        max_cost, max_dur, max_reworks = float(b["maxCostUsd"]), float(b["maxDurationSec"]), int(b["maxReworks"])
        if max_cost <= 0 or max_dur <= 0 or max_dur > 1800 or steps_left < 1:
            return {"ok": False, "error": "invalid_budget_bounds"}
        routing = self.select_strategy(task_profile=task_profile, model_id=model_id, task_type=task_type)
        strategy = routing["strategy"]
        run_id = f"m4run_{uuid.uuid4().hex[:8]}"
        preserved, reworked, failed_final = [], [], []
        total_cost, total_dur, rework_count = 0.0, 0.0, 0
        first_pass_all, budget_exhausted = True, False
        for mod in modules or []:
            mname = str(mod.get("name") or "unnamed")
            cu, du = float(mod.get("costUsd", 0.12)), float(mod.get("durationSec", 8.0))
            if not all(math.isfinite(v) and v >= 0 for v in (cu, du)):
                return {"ok": False, "error": "invalid_simulation_metrics"}
            if steps_left <= 0 or total_cost + cu > max_cost or total_dur + du > max_dur:
                budget_exhausted, first_pass_all = True, False
                failed_final.append(mname)
                continue
            steps_left -= 1
            total_cost += cu
            total_dur += du
            if mod.get("firstPass", True):
                preserved.append(mname)
            else:
                first_pass_all = False
                if steps_left > 0 and rework_count < max_reworks and (total_cost + cu * 0.7 <= max_cost) and (total_dur + du * 0.7 <= max_dur):
                    steps_left -= 1
                    rework_count += 1
                    total_cost += cu * 0.7
                    total_dur += du * 0.7
                    (reworked if mod.get("reworkPass", False) else failed_final).append(mname)
                else:
                    budget_exhausted = True
                    failed_final.append(mname)
        joint_ok = len(failed_final) == 0 and not budget_exhausted
        run_rec = {
            "runId": run_id, "projectId": project_id, "modelId": model_id, "taskType": task_type,
            "strategy": strategy, "routingReason": routing["reason"], "budget": b,
            "simulation": True, "estimatedCostUsd": round(total_cost, 4), "estimatedDurationSec": round(total_dur, 3),
            "actualCostUsd": None, "actualDurationSec": None, "regressionExecuted": False,
            "budgetExhausted": budget_exhausted, "preservedModules": preserved,
            "reworkedModules": reworked, "failedModules": failed_final, "reworkCount": rework_count,
            "jointRegressionOk": None, "simulatedPass": joint_ok, "originalSnapshot": copy.deepcopy(original_snapshot),
            "rolledBackToOriginal": False, "experienceRecordId": None, "createdAt": _now_iso(),
        }
        self._state.setdefault("runs", {})[run_id] = run_rec
        self._save()
        return {"ok": True, "run": copy.deepcopy(run_rec)}

    def rollback_to_original(self, run_id: str) -> Dict[str, Any]:
        rec = self._state.get("runs", {}).get(run_id)
        if not rec:
            return {"ok": False, "error": f"run_not_found:{run_id}"}
        return {"ok": False, "error": "no_verified_project_snapshot", "rolledBackToOriginal": False,
                "message": "此记录是策略推演，未修改工程，无法用于工程恢复。"}

    def list_runs(self) -> List[Dict[str, Any]]:
        return [{**copy.deepcopy(r), "simulation": True, "regressionExecuted": False,
                 "jointRegressionOk": None, "rolledBackToOriginal": False}
                for r in self._state.get("runs", {}).values()]
