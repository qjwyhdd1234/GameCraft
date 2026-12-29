"""Lightweight, zero-overhead per-turn diagnostic logging & automatic anomaly analyzer.

Writes structured turn traces to `%LOCALAPPDATA%/GameCraft/logs/` (or platform equivalent):
- `turns.jsonl` — rotated NDJSON log of the last 200 turns (full errors, timing breakdown, anomalies)
- `latest_turn_report.md` — concise human & Antigravity-ready Markdown report of the latest turn
- `latest_turn.json` — machine-readable latest turn snapshot
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import json
import os
import re
from pathlib import Path
import sys
import threading
from typing import Any
import uuid

from .. import __version__
from ..config import LOGS_DIR as _DEFAULT_LOGS_DIR

LOGS_DIR = _DEFAULT_LOGS_DIR

_WRITE_LOCK = threading.Lock()
_MAX_JSONL_TURNS = 200
_TRIM_TRIGGER_LINES = 240


def _effective_logs_dir() -> Path | None:
    """Resolve diagnostic log directory while preventing unittest/pytest runs from polluting user logs."""
    # Respect explicit monkeypatching in unit tests (e.g. patch("gas.agent.diagnostics.LOGS_DIR", tmp))
    if LOGS_DIR != _DEFAULT_LOGS_DIR:
        return LOGS_DIR
    env_dir = (os.environ.get("GAS_LOGS_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    if (os.environ.get("GAS_DISABLE_DIAG_LOGS") or "").strip() == "1":
        return None
    if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules or "unittest" in sys.modules:
        return None
    return LOGS_DIR


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _fmt_sec(val: Any) -> str:
    try:
        v = float(val or 0.0)
    except (TypeError, ValueError):
        return "0s"
    if 0 < v < 0.1:
        return f"{v * 1000:.1f}ms"
    if v < 60:
        return f"{v:.1f}s" if v < 10 else f"{int(round(v))}s"
    m = int(v // 60)
    s = int(round(v % 60))
    return f"{m}m {s}s"


def _compute_tool_wall_union_sec(tool_events: list[dict[str, Any]]) -> tuple[float, bool]:
    """Return (union_wall_sec, used_intervals) merging overlapping tool start/end spans."""
    intervals: list[tuple[float, float]] = []
    raw_sum = 0.0
    for te in tool_events:
        if not isinstance(te, dict):
            continue
        s = te.get("start_sec")
        e = te.get("end_sec")
        if isinstance(s, (int, float)) and isinstance(e, (int, float)) and e >= s:
            intervals.append((float(s), float(e)))
        elif isinstance(te.get("duration_sec"), (int, float)) and float(te["duration_sec"]) > 0:
            raw_sum += float(te["duration_sec"])
    if not intervals:
        return round(raw_sum, 2), False
    intervals.sort(key=lambda pair: (pair[0], pair[1]))
    cur_s, cur_e = intervals[0]
    total = 0.0
    for ns, ne in intervals[1:]:
        if ns <= cur_e:
            if ne > cur_e:
                cur_e = ne
        else:
            total += cur_e - cur_s
            cur_s, cur_e = ns, ne
    total += cur_e - cur_s
    return round(total, 2), True


def _split_tool_failures(tool_events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    recovered: list[dict[str, Any]] = []
    final_failed: list[dict[str, Any]] = []
    for idx, te in enumerate(tool_events):
        if not isinstance(te, dict) or te.get("ok") is not False:
            continue
        tname = str(te.get("tool") or "")
        later_ok = any(
            isinstance(later, dict)
            and str(later.get("tool") or "") == tname
            and later.get("ok") is True
            for later in tool_events[idx + 1 :]
        )
        if later_ok:
            recovered.append(te)
        else:
            final_failed.append(te)
    return recovered, final_failed


def _number(value: Any) -> str:
    return f"{value:,}" if isinstance(value, (int, float)) else "未报告"


def _safe_diagnostic(value: Any) -> Any:
    """Keep credentials and private reasoning out of persisted reports."""
    if isinstance(value, dict):
        return {key: _safe_diagnostic(item) for key, item in value.items()
                if str(key).replace("_", "").lower() not in {
                    "thinking", "thinkingtext", "thinkingdelta", "reasoning", "reasoningcontent",
                    "reasoningtext", "thought", "thoughts", "apikey", "authorization", "accesstoken",
                    "refreshtoken", "password", "secret",
                }}
    if isinstance(value, list):
        return [_safe_diagnostic(item) for item in value]
    if isinstance(value, str):
        value = re.sub(r"(?is)<(think|thinking|reasoning)>.*?(?:</\1>|$)", "[已隐藏]", value)
        value = re.sub(r"(?i)\bBearer\s+[^\s,]+|\b(?:sk-|AIza)[\w-]{12,}", "[已隐藏]", value)
        return re.sub(r"""(?i)(\b(?:api[_-]?key|key|access_token|password)["']?\s*[:=]\s*["']?)[^\s&"',}]+""",
                      r"\1[已隐藏]", value)
    return value


def analyze_turn_diagnostics(record: dict[str, Any]) -> list[dict[str, str]]:
    """Run fast local rule-based diagnostics (0 LLM calls, <0.2ms) to flag bugs & speed bottlenecks."""
    findings: list[dict[str, str]] = []
    status = str(record.get("status") or "ok")
    err_msg = str(record.get("error") or "").strip()
    metrics = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
    tool_events = record.get("toolEvents") if isinstance(record.get("toolEvents"), list) else []
    gate = record.get("gate") if isinstance(record.get("gate"), dict) else {}
    critic = record.get("critic") if isinstance(record.get("critic"), dict) else {}
    speed = str(record.get("speed") or "fast")

    telemetry = metrics.get("turnTelemetry")
    category = telemetry.get("errorCategory") if isinstance(telemetry, dict) else None
    interrupted = status in ("partial", "blocked", "error")
    if status == "timeout" or (interrupted and category == "PROVIDER_TIMEOUT"):
        partial_timeout = status == "partial"
        findings.append(
            {
                "severity": "P1" if partial_timeout else "P0",
                "code": "turn_timeout",
                "title": "模型等待超时，本轮部分完成" if partial_timeout else "本轮执行超时终止",
                "detail": err_msg[:360] or "CLI 或模型通道超时",
            }
        )
    elif interrupted and category in ("PROVIDER_QUOTA", "PROVIDER_RATE_LIMIT"):
        findings.append({
            "severity": "P1",
            "code": category.lower(),
            "title": "模型服务额度不足" if category == "PROVIDER_QUOTA" else "模型服务请求过于频繁",
            "detail": err_msg[:360] or "模型服务未接受请求，未自动重试。",
        })
    elif status == "error" or err_msg:
        findings.append(
            {
                "severity": "P0",
                "code": "turn_exception",
                "title": "本轮执行抛出异常",
                "detail": err_msg[:360] or "未知运行异常",
            }
        )

    if record.get("studioDisconnected") or gate.get("fatalDisconnect"):
        findings.append(
            {
                "severity": "P0",
                "code": "studio_disconnect",
                "title": "Roblox Studio 连接中断或退回主页",
                "detail": str(record.get("studioDisconnectError") or "Target is not reachable")[:260],
            }
        )

    recovered_failures, final_failed_tools = _split_tool_failures(tool_events)
    if final_failed_tools:
        sample = "; ".join(
            f"{t.get('tool', '?')}: {str(t.get('error') or t.get('summary') or '')[:120]}"
            for t in final_failed_tools[:4]
        )
        findings.append(
            {
                "severity": "P1",
                "code": "tool_failures",
                "title": f"共 {len(final_failed_tools)} 次工具最终失败",
                "detail": sample,
            }
        )
    if recovered_failures:
        sample_rec = "; ".join(
            f"{t.get('tool', '?')}: {str(t.get('error') or t.get('summary') or '')[:100]}"
            for t in recovered_failures[:4]
        )
        findings.append(
            {
                "severity": "P2",
                "code": "recovered_tool_failures",
                "title": f"共 {len(recovered_failures)} 次工具报错已自动恢复",
                "detail": sample_rec,
            }
        )

    if gate and gate.get("passed") is False and not gate.get("fatalDisconnect"):
        defects = gate.get("defects") if isinstance(gate.get("defects"), list) else []
        findings.append(
            {
                "severity": "P1",
                "code": "gate_failed",
                "title": f"硬验收门禁未通过（{gate.get('required') or 'gate'}）",
                "detail": "；".join(str(d)[:140] for d in defects[:3]) or str(gate.get("detail") or ""),
            }
        )

    if critic and not critic.get("skipped", True):
        if critic.get("hasReference") is False:
            findings.append(
                {
                    "severity": "P1",
                    "code": "critic_no_ref",
                    "title": "冷眼视觉评审缺少参考效果图",
                    "detail": "本轮评审未能获取到目标效果图路径，仅按通用观感打分。",
                }
            )
        score = critic.get("score")
        if isinstance(score, (int, float)) and score < 7.5:
            findings.append(
                {
                    "severity": "P2",
                    "code": "critic_low_score",
                    "title": f"冷眼视觉评审偏低（{score}/10）",
                    "detail": str(critic.get("summary") or "")[:180],
                }
            )

    if record.get("loopExhausted"):
        findings.append(
            {
                "severity": "P1",
                "code": "loop_exhausted",
                "title": "达到工具调用步数上限",
                "detail": "模型在单阶段/单轮内用完了最大步数，建议合并探测与批量写入减少碎片调用。",
            }
        )

    dur = float(metrics.get("durationSec") or 0.0)
    slow_threshold = 600.0 if speed == "continuous" else 120.0
    if dur > slow_threshold:
        findings.append(
            {
                "severity": "P1",
                "code": "slow_turn",
                "title": f"本轮总耗时偏慢（{_fmt_sec(dur)}）",
                "detail": f"模式={speed}，工具调用 {len(tool_events)} 次，LLM 请求 {_number(metrics.get('modelRequests', metrics.get('llmCalls')))} 次。",
            }
        )

    union_sec = metrics.get("toolWallUnionSec")
    used_union = isinstance(union_sec, (int, float))
    if not used_union:
        union_sec, used_union = _compute_tool_wall_union_sec(tool_events)
    slow_tools = sorted(
        [t for t in tool_events if isinstance(t, dict) and float(t.get("duration_sec") or 0.0) >= 15.0],
        key=lambda x: float(x.get("duration_sec") or 0.0),
        reverse=True,
    )
    if slow_tools:
        top = "、".join(f"{t.get('tool')}({_fmt_sec(t.get('duration_sec'))})" for t in slow_tools[:4])
        span_note = f"；并行并集壁钟 {_fmt_sec(union_sec)}" if used_union else ""
        findings.append(
            {
                "severity": "P2",
                "code": "slow_tools",
                "title": f"存在 {len(slow_tools)} 次慢工具调用（≥15s）",
                "detail": f"{top}{span_note}",
            }
        )

    luau_cnt = sum(1 for t in tool_events if isinstance(t, dict) and t.get("tool") == "studio_execute_luau")
    if luau_cnt >= 10:
        findings.append(
            {
                "severity": "P2",
                "code": "excessive_luau_calls",
                "title": f"Luau 碎片调用较多（{luau_cnt} 次）",
                "detail": "可将多个只读查询或搭建动作合并为 1-2 个批量事务以显著提速省额度。",
            }
        )

    total_tok = int(metrics.get("totalTokens") or 0)
    in_tok = int(metrics.get("cumulativeInputTokens") or metrics.get("inputTokens") or 0)
    peak_single_in = int(metrics.get("peakSingleInputTokens") or 0)
    cur_ctx_in = int(metrics.get("currentContextTokens") or 0)
    ctx_check = max(peak_single_in, cur_ctx_in)
    if ctx_check >= 150_000:
        findings.append(
            {
                "severity": "P2",
                "code": "cli_session_bloat",
                "title": f"单次模型上下文输入过大（峰值 {peak_single_in or cur_ctx_in:,} tokens）",
                "detail": "单次请求上下文累积过长会拖慢思考与推高消耗，下轮将自动轮换轻量化新会话。",
            }
        )
    elif ctx_check == 0 and in_tok >= 500_000:
        # Backward-compat only when single-call context metrics are unavailable
        findings.append(
            {
                "severity": "P2",
                "code": "cli_session_bloat",
                "title": f"单轮上下文输入过大（{in_tok:,} tokens）",
                "detail": "未采集单次上下文峰值，仅按累计输入估算，建议检查会话长度。",
            }
        )
    if in_tok >= 800_000:
        findings.append(
            {
                "severity": "P2",
                "code": "high_cumulative_input",
                "title": f"单轮累计输入偏高（{in_tok:,} tokens）",
                "detail": (
                    f"单轮内多步模型响应累计输入偏高，非历史会话过长"
                    f"（峰值单次 {peak_single_in:,} / 当前上下文 {cur_ctx_in:,} tokens）。"
                    if ctx_check > 0
                    else "单轮内多步模型响应累计输入偏高，非历史会话过长。"
                ),
            }
        )
    cache_pct = float(metrics.get("cacheHitPct") or 0.0)
    if metrics.get("cacheHitPct") is not None and total_tok >= 25_000 and cache_pct < 30.0:
        findings.append(
            {
                "severity": "P2",
                "code": "low_cache_hit",
                "title": f"提示词缓存命中率偏低（{cache_pct:.1f}%）",
                "detail": f"总计 {total_tok:,} tokens，若中转站/上游不支持前缀缓存或频繁变动系统提示，可重点排查。",
            }
        )

    cost_usd = metrics.get("costUsd")
    if isinstance(cost_usd, (int, float)) and cost_usd >= 1.5:
        findings.append(
            {
                "severity": "P2",
                "code": "high_cost",
                "title": f"本轮估算消耗偏高（${cost_usd:.2f}）",
                "detail": f"模型 {metrics.get('model') or record.get('model') or '?'}，LLM 调用 {_number(metrics.get('modelRequests', metrics.get('llmCalls')))} 次。",
            }
        )

    tel = telemetry if isinstance(telemetry, dict) else {}
    model_reqs = metrics.get("modelRequests", metrics.get("llmCalls"))
    cache_read_status = metrics.get("cacheReadStatus") or tel.get("cacheReadStatus")
    if (
        isinstance(model_reqs, (int, float))
        and not isinstance(model_reqs, bool)
        and model_reqs >= 4
        and cache_read_status == "known"
        and in_tok >= 20_000
        and metrics.get("cacheHitPct") is not None
        and float(metrics.get("cacheHitPct")) < 20.0
    ):
        findings.append(
            {
                "severity": "P2",
                "code": "low_cache_hit_rate",
                "title": f"多步回合前缀缓存命中率偏低（{float(metrics['cacheHitPct']):.1f}%）",
                "detail": f"共 {int(model_reqs)} 次模型请求，累计输入 {in_tok:,} tokens，建议检查前缀稳定性与上下文裁剪策略。",
            }
        )

    dup_calls = metrics.get("duplicateCalls")
    if dup_calls is None:
        dup_calls = tel.get("duplicateCalls")
    no_new_streak = metrics.get("maxNoNewInfoStreak")
    if no_new_streak is None:
        no_new_streak = tel.get("maxNoNewInfoStreak")
    dup_num = int(dup_calls) if isinstance(dup_calls, (int, float)) and not isinstance(dup_calls, bool) else 0
    streak_num = (
        int(no_new_streak) if isinstance(no_new_streak, (int, float)) and not isinstance(no_new_streak, bool) else 0
    )
    if dup_num >= 3 or streak_num >= 2:
        findings.append(
            {
                "severity": "P2",
                "code": "excessive_repeat_reads",
                "title": f"检测到重复探测或无增量循环（重复 {dup_num} 次 / 连续无新增 {streak_num} 步）",
                "detail": "建议复用已有读取结果、合并批量探测并及时收敛进入写入或答复。",
            }
        )

    model_resps = metrics.get("modelResponses")
    usage_reports = metrics.get("usageReports")
    if (
        isinstance(model_resps, (int, float))
        and not isinstance(model_resps, bool)
        and model_resps > 0
        and isinstance(usage_reports, (int, float))
        and not isinstance(usage_reports, bool)
        and usage_reports == 0
    ):
        findings.append(
            {
                "severity": "P2",
                "code": "usage_telemetry_missing",
                "title": "模型已返回有效响应但缺少用量遥测",
                "detail": f"共 {int(model_resps)} 次有效响应，usageReports=0，建议检查适配层用量字段解析。",
            }
        )

    if status == "ok" and not str(record.get("replyPreview") or "").strip():
        findings.append(
            {
                "severity": "P1",
                "code": "empty_reply",
                "title": "本轮未生成有效回复正文",
                "detail": "模型或 CLI 通道返回了空正文，建议检查上游流式解析或权限拦截。",
            }
        )

    return findings


def render_turn_report_md(record: dict[str, Any]) -> str:
    """Render a compact, high-signal Markdown diagnostic report for Antigravity review."""
    metrics = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
    tool_events = record.get("toolEvents") if isinstance(record.get("toolEvents"), list) else []
    findings = record.get("findings") if isinstance(record.get("findings"), list) else []
    stages = record.get("stages") if isinstance(record.get("stages"), list) else []
    gate = record.get("gate") if isinstance(record.get("gate"), dict) else {}
    critic = record.get("critic") if isinstance(record.get("critic"), dict) else {}

    cost_val = metrics.get("costUsd")
    cost_str = f"${cost_val:.4f}" if isinstance(cost_val, (int, float)) else "-"
    if cost_val is None:
        cost_str = {"rate_unknown": "未配置费率", "usage_inconsistent": "用量待核对",
                    "usage_incomplete": "用量不完整"}.get(metrics.get("costStatus"), "-")
    requested = metrics.get("requestedModel") or record.get("model") or metrics.get("model") or "未记录"
    effective = metrics.get("effectiveModel") or "未记录"
    reported = metrics.get("reportedModel") or "服务端未报告"
    requests = _number(metrics.get("modelRequests", metrics.get("llmCalls")))
    llm_label = (
        f"请求 {requests} / 有效响应 {_number(metrics.get('modelResponses'))}"
        f" / 用量报告 {_number(metrics.get('usageReports'))}"
    )
    if str(record.get("provider") or metrics.get("provider") or "").startswith("cli_") or metrics.get("outerCliCalls") is not None:
        llm_label += (f" / CLI 启动 {_number(metrics.get('outerCliCalls'))}"
                      f" / 内部模型 {_number(metrics.get('innerLlmCalls'))}")
    cache = metrics.get("cacheHitPct")
    cache_label = f"{cache}%" if cache is not None else "未报告"
    if metrics.get("cacheReadStatus") == "partial":
        cache_label = "部分请求未报告"
    basis = metrics.get("totalTokensBasis")
    token_label = {"partial": "已知部分", "mixed": "混合口径", "inconsistent": "待核对"}.get(basis, "总")
    if metrics.get("reportedTotalTokens") is not None:
        token_label = "通道报告" if basis != "inconsistent" else "通道报告（待核对）"
    totals = f"{token_label} `{_number(metrics.get('totalTokens'))}`"
    processed = metrics.get("processedTokens")
    if processed is not None and processed != metrics.get("totalTokens"):
        totals += f" · 累计处理 `{_number(processed)}`"
    if metrics.get("cacheReadTokens") is not None:
        cache_label += f" · 读取 {_number(metrics['cacheReadTokens'])}"
    recovered_failures, final_failed_tools = _split_tool_failures(tool_events)
    union_sec = metrics.get("toolWallUnionSec")
    if not isinstance(union_sec, (int, float)):
        union_sec, _ = _compute_tool_wall_union_sec(tool_events)
    in_tok_val = _number(metrics.get("cumulativeInputTokens", metrics.get("inputTokens")))
    peak_in_val = int(metrics.get("peakSingleInputTokens") or 0)
    cur_ctx_val = int(metrics.get("currentContextTokens") or 0)
    ctx_suffix = (
        f"（峰值单次 `{peak_in_val:,}` / 当前 `{cur_ctx_val:,}`）"
        if (peak_in_val > 0 or cur_ctx_val > 0)
        else ""
    )
    phases = metrics.get("phaseTimings") or {}
    tel_md = metrics.get("turnTelemetry") if isinstance(metrics.get("turnTelemetry"), dict) else {}
    first_prev = phases.get("firstPreviewSec", metrics.get("firstPreviewSec"))
    first_user_visible = metrics.get("firstUserVisibleSec", phases.get("firstUserVisibleSec"))
    if first_user_visible is None and isinstance(tel_md.get("firstUserVisibleMs"), (int, float)):
        first_user_visible = float(tel_md["firstUserVisibleMs"]) / 1000.0
    route_sec = phases.get("routeDoneSec")
    setup_sec = phases.get("setupDoneSec")
    cache_saved = metrics.get("cacheSavedUsd")
    cost_suffix = f"（缓存节省 `${float(cache_saved):.4f}`）" if isinstance(cache_saved, (int, float)) and not isinstance(cache_saved, bool) and cache_saved > 0 else ""
    compaction_meta = metrics.get("compaction") if isinstance(metrics.get("compaction"), dict) else {}
    compaction_purpose = (
        (metrics.get("usageByPurpose") or {}).get("compaction")
        if isinstance(metrics.get("usageByPurpose"), dict)
        and isinstance((metrics.get("usageByPurpose") or {}).get("compaction"), dict)
        else {}
    )
    comp_tok = metrics.get("compactionTokens")
    if comp_tok is None:
        comp_tok = compaction_meta.get("totalTokens", compaction_meta.get("tokens", compaction_purpose.get("totalTokens")))
    comp_reqs = metrics.get("compactionRequests")
    if comp_reqs is None:
        comp_reqs = compaction_meta.get("requests", compaction_purpose.get("requests"))
    token_savings_md = tel_md.get("tokenSavings") if isinstance(tel_md.get("tokenSavings"), dict) else {}
    micro_saved = metrics.get("microCompactedSavedChars")
    if micro_saved is None:
        micro_saved = token_savings_md.get("microCompactedSavedChars", compaction_meta.get("microCompactedSavedChars"))
    extra_rows: list[str] = []
    if (isinstance(comp_tok, (int, float)) and comp_tok > 0) or (isinstance(comp_reqs, (int, float)) and comp_reqs > 0) or (isinstance(micro_saved, (int, float)) and micro_saved > 0):
        comp_parts: list[str] = []
        if isinstance(comp_reqs, (int, float)) and comp_reqs > 0:
            comp_parts.append(f"请求 `{int(comp_reqs)}`")
        if isinstance(comp_tok, (int, float)) and comp_tok > 0:
            comp_parts.append(f"消耗 `{int(comp_tok):,}` tokens")
        if isinstance(micro_saved, (int, float)) and micro_saved > 0:
            comp_parts.append(f"微压缩节省 `{int(micro_saved):,}` chars")
        extra_rows.append(f"| 上下文压缩 (compaction) | {' · '.join(comp_parts)} |")
    lines: list[str] = [
        f"# GameCraft · 单轮运行诊断报告 (`{record.get('turnId', '')}`)",
        "",
        "| 字段 | 值 |",
        "| --- | --- |",
        f"| 时间 / 版本 | `{record.get('timestamp', '')}` · `v{record.get('appVersion', __version__)}` |",
        f"| 结果状态 | `{record.get('status', 'ok')}` |",
        f"| 项目 / 会话 | `{record.get('projectId', '')}` / `{record.get('sessionId', '')}` |",
        f"| 通道 / 请求模型 | `{record.get('provider') or metrics.get('provider') or '-'}` / `{requested}` |",
        f"| 实际请求参数 / 服务端模型 | `{effective}` / `{reported}` |",
        f"| 请求强度 / 实际发出 | `{metrics.get('requestedEffort') or metrics.get('effort') or '未记录'}` / `{metrics.get('effectiveEffort') or '未记录'}` |",
        f"| 模式 / 通道 | `{record.get('mode', '')}` · `{record.get('speed', '')}` · `{record.get('lane', '')}` |",
        f"| 工作流 / 参考图 | `{record.get('workflowDomain') or '-'}`"
        + (f" / `{record.get('subTrack')}`" if record.get("subTrack") else "")
        + f" · 寻图 `{record.get('refSourceTier') or 'none'}`"
        + (f" (`{record.get('refRel')}`)" if record.get("refRel") else "")
        + " |",
        f"| 耗时 / 首字 / 首次可见 / 首预览 | `{_fmt_sec(metrics.get('durationSec'))}` / `{_fmt_sec(metrics.get('ttftSec')) if metrics.get('ttftSec') is not None else '-'}` / `{_fmt_sec(first_user_visible) if first_user_visible is not None else '-'}` / `{_fmt_sec(first_prev) if first_prev is not None else '-'}` |",
        f"| 路由完成 / 准备完成（自请求起） | `{_fmt_sec(route_sec) if route_sec is not None else '-'}` / `{_fmt_sec(setup_sec) if setup_sec is not None else '-'}` |",
        f"| Token / 缓存 / 费用 | {totals}（累计↑`{in_tok_val}`{ctx_suffix} ↓`{_number(metrics.get('outputTokens'))}`）· 缓存 `{cache_label}` · 估算 `{cost_str}`{cost_suffix} |",
        f"| LLM / 工具次数 | {llm_label} · 工具 `{len(tool_events)}` 次（并集壁钟 `{_fmt_sec(union_sec)}` · 已恢复 `{len(recovered_failures)}` · 最终失败 `{len(final_failed_tools)}`） |",
        *extra_rows,
        "",
        "## 用户指令",
        f"> {str(record.get('userText') or '').strip()[:360]}",
        "",
        "## 自动发现的问题与优化点",
    ]
    if not findings:
        lines.append("- 未检测到显式报错或明显性能异常。")
    else:
        for f in findings:
            lines.append(f"- **[{f.get('severity', 'P2')} · {f.get('code', '')}] {f.get('title', '')}**：{f.get('detail', '')}")

    if record.get("error"):
        lines.extend(["", "## 未捕获异常 / 堆栈", "```text", str(record.get("error"))[:1800]])
        if record.get("traceback"):
            lines.append(str(record.get("traceback"))[:2400])
        lines.append("```")

    if stages:
        lines.extend(["", "## 阶段执行状态"])
        for st in stages:
            lines.append(f"- 阶段 {st.get('index', '?')} `{st.get('id', '')}` · {st.get('title', '')} → **{st.get('status', '')}**")

    if gate and gate.get("required") not in (None, "", "none"):
        lines.extend(
            [
                "",
                "## 验收门禁与冷眼评审",
                f"- 硬门禁 (`{gate.get('required')}`): `passed={gate.get('passed')}` · {gate.get('detail', '')}",
            ]
        )
        if critic and not critic.get("skipped", True):
            lines.append(
                f"- 冷眼评审 (`{critic.get('reviewer', '')}`): `{critic.get('score', '-')}/10` · `pass={critic.get('pass')}` · `hasReference={critic.get('hasReference')}` · {critic.get('summary', '')}"
            )
        elif critic and critic.get("skipped", True):
            lines.append(
                f"- 独立视觉评审已跳过（{critic.get('reason') or critic.get('summary') or '未执行评审'}）"
            )

    if tool_events:
        counts = Counter(str(t.get("tool") or "?") for t in tool_events)
        dur_by_tool: dict[str, float] = defaultdict(float)
        fail_by_tool: Counter[str] = Counter()
        for t in tool_events:
            name = str(t.get("tool") or "?")
            dur_by_tool[name] += float(t.get("duration_sec") or 0.0)
            if t.get("ok") is False:
                fail_by_tool[name] += 1
        lines.extend(["", "## 工具耗时分布", "| 工具 | 次数 | 失败 | 累计耗时 |", "| --- | ---: | ---: | ---: |"])
        for name, cnt in counts.most_common(12):
            lines.append(f"| `{name}` | {cnt} | {fail_by_tool[name]} | {_fmt_sec(dur_by_tool[name])} |")

        failed = [t for t in tool_events if t.get("ok") is False]
        if failed:
            lines.extend(["", "## 失败工具明细（完整报错）"])
            for idx, ft in enumerate(failed[:12], start=1):
                err_body = str(ft.get("error") or ft.get("summary") or "").strip()[:1200]
                lines.append(f"{idx}. **`{ft.get('tool', '?')}`** ({_fmt_sec(ft.get('duration_sec'))}) · `{ft.get('detail', '')}`")
                if err_body:
                    lines.append(f"   - 报错：`{err_body}`")

    if record.get("archivedScripts"):
        lines.extend(["", "## 自动热备的 Luau 脚本"])
        for sp in list(record.get("archivedScripts") or [])[-5:]:
            lines.append(f"- `{sp}`")

    return "\n".join(lines).strip() + "\n"


def record_turn_diagnostic(
    *,
    session_id: str,
    project_id: str,
    message_id: str = "",
    user_text: str = "",
    provider: str = "",
    model: str = "",
    mode: str = "agent",
    speed: str = "fast",
    lane: str = "fast",
    status: str = "ok",
    metrics: dict[str, Any] | None = None,
    tool_events: list[dict[str, Any]] | None = None,
    stages: list[dict[str, Any]] | None = None,
    gate: dict[str, Any] | None = None,
    critic: dict[str, Any] | None = None,
    reply_text: str = "",
    error: str = "",
    traceback_text: str = "",
    studio_disconnected: bool = False,
    studio_disconnect_error: str = "",
    loop_exhausted: bool = False,
    archived_scripts: list[str] | None = None,
    has_reference: bool = False,
    workflow_domain: str = "",
    sub_track: str = "",
    ref_source_tier: str = "",
    ref_rel: str = "",
) -> dict[str, Any]:
    """Persist a single turn's structured diagnostics atomically (<2ms) with automatic log rotation."""
    clean_tools: list[dict[str, Any]] = []
    for te in (tool_events or [])[:250]:
        if not isinstance(te, dict):
            continue
        item: dict[str, Any] = {
            "tool": str(te.get("tool") or ""),
            "ok": bool(te.get("ok", True)),
            "detail": str(te.get("detail") or "")[:180],
            "duration_sec": te.get("duration_sec"),
            "summary": str(te.get("summary") or "")[:360],
        }
        if isinstance(te.get("start_sec"), (int, float)):
            item["start_sec"] = round(float(te["start_sec"]), 2)
        if isinstance(te.get("end_sec"), (int, float)):
            item["end_sec"] = round(float(te["end_sec"]), 2)
        if te.get("error"):
            item["error"] = str(te.get("error"))[:1500]
        clean_tools.append(item)

    clean_stages = [
        {"index": s.get("index"), "id": s.get("id"), "title": s.get("title"), "status": s.get("status")}
        for s in (stages or [])
        if isinstance(s, dict)
    ]

    record: dict[str, Any] = {
        "turnId": f"turn_{uuid.uuid4().hex[:10]}",
        "timestamp": _now_iso(),
        "appVersion": __version__,
        "status": status,
        "sessionId": session_id,
        "projectId": project_id,
        "messageId": message_id,
        "userText": (user_text or "").strip()[:500],
        "provider": provider,
        "model": model,
        "mode": mode,
        "speed": speed,
        "lane": lane,
        "workflowDomain": workflow_domain,
        "subTrack": sub_track,
        "refSourceTier": ref_source_tier,
        "refRel": ref_rel,
        "hasReference": bool(has_reference),
        "studioDisconnected": bool(studio_disconnected),
        "studioDisconnectError": (studio_disconnect_error or "")[:260],
        "loopExhausted": bool(loop_exhausted),
        "metrics": dict(metrics or {}),
        "toolEvents": clean_tools,
        "stages": clean_stages,
        "gate": dict(gate or {}) if isinstance(gate, dict) else {},
        "critic": dict(critic or {}) if isinstance(critic, dict) else {},
        "replyPreview": (reply_text or "").strip()[:400],
        "error": (error or "")[:1800],
        "traceback": (traceback_text or "")[:2800],
        "archivedScripts": list(archived_scripts or [])[-10:],
    }
    record = _safe_diagnostic(record)
    record["findings"] = analyze_turn_diagnostics(record)
    report_md = render_turn_report_md(record)

    target_dir = _effective_logs_dir()
    if target_dir is not None:
        try:
            with _WRITE_LOCK:
                target_dir.mkdir(parents=True, exist_ok=True)
                jsonl_path = target_dir / "turns.jsonl"
                latest_json = target_dir / "latest_turn.json"
                latest_md = target_dir / "latest_turn_report.md"

                line = json.dumps(record, ensure_ascii=False)
                with open(jsonl_path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")

                # Keep turns.jsonl bounded without scanning every single turn
                try:
                    if jsonl_path.stat().st_size > 400_000:
                        raw_lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
                        if len(raw_lines) > _TRIM_TRIGGER_LINES:
                            tmp_j = jsonl_path.with_suffix(".jsonl.tmp")
                            tmp_j.write_text("\n".join(raw_lines[-_MAX_JSONL_TURNS:]) + "\n", encoding="utf-8")
                            tmp_j.replace(jsonl_path)
                except OSError:
                    pass

                tmp_latest = latest_json.with_suffix(".json.tmp")
                tmp_latest.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp_latest.replace(latest_json)

                tmp_md = latest_md.with_suffix(".md.tmp")
                tmp_md.write_text(report_md, encoding="utf-8")
                tmp_md.replace(latest_md)
        except OSError:
            pass

    return record


def list_recent_diagnostics(limit: int = 20) -> list[dict[str, Any]]:
    """Read newest N diagnostic turn records from turns.jsonl."""
    target_dir = _effective_logs_dir()
    if target_dir is None:
        return []
    jsonl_path = target_dir / "turns.jsonl"
    if not jsonl_path.is_file():
        return []
    try:
        lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for ln in reversed(lines):
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                out.append(obj)
                if len(out) >= max(1, min(100, int(limit))):
                    break
        except ValueError:
            continue
    return out


def load_latest_diagnostic() -> dict[str, Any]:
    """Return latest turn diagnostic JSON + Markdown report + exact disk file paths."""
    target_dir = _effective_logs_dir() or LOGS_DIR
    jsonl_path = target_dir / "turns.jsonl"
    latest_json = target_dir / "latest_turn.json"
    latest_md = target_dir / "latest_turn_report.md"

    latest: dict[str, Any] | None = None
    if latest_json.is_file():
        try:
            latest = json.loads(latest_json.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            latest = None
    if latest is None:
        rec = list_recent_diagnostics(limit=1)
        latest = rec[0] if rec else None

    md_text = ""
    if latest_md.is_file():
        try:
            md_text = latest_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            md_text = ""
    elif latest is not None:
        md_text = render_turn_report_md(latest)

    return {
        "ok": True,
        "hasLog": latest is not None,
        "reportPath": str(latest_md),
        "jsonlPath": str(jsonl_path),
        "latest": latest,
        "reportMarkdown": md_text,
    }


def get_diagnostic_for_message(message_id: str) -> dict[str, Any] | None:
    """Find a recorded turn diagnostic by its assistant message ID."""
    mid = (message_id or "").strip()
    if not mid:
        return None
    for rec in list_recent_diagnostics(limit=100):
        if rec.get("messageId") == mid:
            return {
                "record": rec,
                "reportMarkdown": render_turn_report_md(rec),
            }
    return None
