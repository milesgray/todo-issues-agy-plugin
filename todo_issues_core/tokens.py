#!/usr/bin/env python3
"""
Real-time per-issue transcript token parsing, guarded child conversation discovery,
and incremental BFS synchronization for Todo Issues.
"""

from __future__ import annotations

from collections import deque
import json
import logging
import os
from pathlib import Path
import re
import sys
from typing import Any, Deque, Dict, List, Optional, Sequence, Set, Tuple

from pydantic import BaseModel, ConfigDict, Field

_REPO_ROOT = str(Path(__file__).resolve().parents[3])
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)

from .transcript.parser import find_transcript_path  # noqa: E402

from . import models  # noqa: E402
from .storage import IssueRepository  # noqa: E402

ConversationTokenRecord = models.ConversationTokenRecord
ConversationTokenRole = models.ConversationTokenRole
DiagramStatus = models.DiagramStatus
IssueStatus = models.IssueStatus
IssueTokenUsage = models.IssueTokenUsage
WorkflowPhase = models.WorkflowPhase
OutputDriverCategory = models.OutputDriverCategory
TokenStepTelemetry = models.TokenStepTelemetry
ToolTokenCost = models.ToolTokenCost
PhaseTokenBreakdown = models.PhaseTokenBreakdown
OutputDriverBreakdown = models.OutputDriverBreakdown
ConversationAnalytics = models.ConversationAnalytics
BottleneckSummary = models.BottleneckSummary
IssueTokenAnalyticsResponse = models.IssueTokenAnalyticsResponse
utc_now_iso = models.utc_now_iso

logger = logging.getLogger("todo_issues.tokens")

ANALYTICS_SCHEMA_VERSION = 2

CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

_TIMESTAMP_HEADER_LINE_RE = re.compile(
    r"^(?:Created At|Completed At):\s+.*$", re.IGNORECASE
)
_SUBAGENT_CID_RE = re.compile(
    r'"(?:conversationId|conversation_id)"\s*:\s*"([A-Za-z0-9_-]{1,128})"'
)
_SKIP_GENERIC_PREFIXES = (
    "Showing lines ",
    "Command exited",
    "Command timed out",
    "No output from the command",
    "Tool is running as a background task",
)


class ParsedTranscriptTokens(BaseModel):
    """Typed token summary extracted from a single transcript JSONL file."""

    model_config = ConfigDict(extra="ignore")

    input_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    step_count: int = Field(default=0, ge=0)
    model: Optional[str] = Field(default=None)
    agent_name: Optional[str] = Field(default=None)
    analytics: Optional[ConversationAnalytics] = Field(default=None, exclude=True)


class DiscoveredChildConversation(BaseModel):
    """Child conversation reference discovered from a parent transcript."""

    model_config = ConfigDict(extra="ignore")

    conversation_id: str
    role: ConversationTokenRole = Field(default=ConversationTokenRole.SUBAGENT)
    agent_name: Optional[str] = Field(default=None)
    parent_conversation_id: str
    phase: WorkflowPhase = Field(default=WorkflowPhase.UNKNOWN)


def _stage_to_workflow_phase(stage: Optional[str]) -> WorkflowPhase:
    """Maps a persisted RunStage string to its canonical WorkflowPhase."""
    s = (stage or "").strip().lower()
    if s == "validating":
        return WorkflowPhase.VALIDATING
    if s == "new":
        return WorkflowPhase.PLANNING
    if s == "full_flow":
        return WorkflowPhase.IMPLEMENTING
    if s == "closeout":
        return WorkflowPhase.CLOSEOUT
    return WorkflowPhase.UNKNOWN


def _infer_child_phase_from_spawn_args(
    args: Dict[str, Any],
    parent_phase: WorkflowPhase,
) -> WorkflowPhase:
    """Refines a spawned subagent/swarm worker's phase when its role/prompt is explicitly closeout."""
    hint = " ".join(
        str(args.get(k) or "")
        for k in ("Role", "role", "name", "Name", "Prompt", "prompt", "brief", "Brief")
    ).lower()
    if hint and any(
        tok in hint
        for tok in (
            "phase 3",
            "stage 3",
            "closeout",
            "save-todo",
            "merge-todo",
            "/verify",
            "/review",
            "/address",
        )
    ):
        return WorkflowPhase.CLOSEOUT
    return parent_phase


def is_valid_conversation_id(cid: Optional[str]) -> bool:
    """Validates a conversation ID against path-traversal and unsafe characters."""
    if not isinstance(cid, str) or not cid:
        return False
    return bool(CONVERSATION_ID_RE.fullmatch(cid))


def _safe_nonneg_int(val: Any) -> int:
    """Coerces a numeric token count to a non-negative integer."""
    if val is None or isinstance(val, bool):
        return 0
    try:
        parsed = int(val)
    except (TypeError, ValueError):
        try:
            parsed = int(float(val))
        except (TypeError, ValueError):
            return 0
    return parsed if parsed > 0 else 0


def _clean_optional_str(val: Any) -> Optional[str]:
    if not isinstance(val, str):
        return None
    cleaned = val.strip()
    return cleaned or None


def _extract_tool_args_dict(tc: Dict[str, Any]) -> Dict[str, Any]:
    """Extracts tool call arguments from `arguments` or `args`, decoding JSON strings."""
    raw = tc.get("arguments") if "arguments" in tc else tc.get("args")
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return {}
        try:
            decoded = json.loads(stripped)
            if isinstance(decoded, dict):
                return _unquote_arg_values(decoded)
        except (json.JSONDecodeError, TypeError, ValueError):
            return {}
        return {}
    return _unquote_arg_values(raw) if isinstance(raw, dict) else {}


def _unquote_arg_values(args: Dict[str, Any]) -> Dict[str, Any]:
    """Decodes string values that are themselves JSON-encoded (e.g. '"add"' -> 'add')."""
    out: Dict[str, Any] = {}
    for key, val in args.items():
        if isinstance(val, str):
            stripped = val.strip()
            if len(stripped) >= 2 and stripped[0] == '"' and stripped[-1] == '"':
                try:
                    decoded = json.loads(stripped)
                    if isinstance(decoded, str):
                        val = decoded
                except (json.JSONDecodeError, ValueError):
                    pass
        out[key] = val
    return out


def _arg_str(args: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in args and args[key] is not None:
            val = args[key]
            if isinstance(val, str):
                cleaned = val.strip()
                if cleaned:
                    return cleaned
            else:
                return str(val).strip()
    return ""


def _extract_agent_name(
    mapping: Dict[str, Any],
    *,
    keys: Sequence[str] = ("Role", "role", "name", "Name", "TypeName", "type_name", "type"),
) -> Optional[str]:
    for key in keys:
        val = _clean_optional_str(mapping.get(key))
        if val:
            return val
    return None


def _extract_cid(mapping: Dict[str, Any]) -> Optional[str]:
    for key in ("conversation_id", "conversationId"):
        raw = mapping.get(key)
        if isinstance(raw, str):
            cleaned = raw.strip()
            if is_valid_conversation_id(cleaned):
                return cleaned
    return None


def _strip_generic_header(content: str) -> str:
    """Strips Antigravity `Created At:` / `Completed At:` prefix lines from GENERIC content."""
    lines = content.splitlines()
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped or stripped == "OK" or _TIMESTAMP_HEADER_LINE_RE.match(stripped):
            idx += 1
            continue
        break
    return "\n".join(lines[idx:]).strip()


def _extract_json_dicts(content: str) -> List[Dict[str, Any]]:
    """Extracts top-level or embedded JSON dicts from a GENERIC tool result string."""
    stripped = (content or "").strip()
    if not stripped:
        return []
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return [parsed]
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    except (json.JSONDecodeError, TypeError, ValueError):
        pass

    results: List[Dict[str, Any]] = []
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(stripped):
        brace_pos = stripped.find("{", idx)
        if brace_pos == -1:
            break
        try:
            obj, end_offset = decoder.raw_decode(stripped[brace_pos:])
            if isinstance(obj, dict):
                results.append(obj)
            idx = brace_pos + max(1, end_offset)
        except (json.JSONDecodeError, ValueError):
            idx = brace_pos + 1
    return results


def _extract_json_array(content: str) -> List[Dict[str, Any]]:
    """Extracts the first JSON list of dicts from a `manage_subagents` list output."""
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(content):
        bracket_pos = content.find("[", idx)
        if bracket_pos == -1:
            return []
        try:
            parsed, _ = decoder.raw_decode(content[bracket_pos:])
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)]
        except (json.JSONDecodeError, ValueError):
            pass
        idx = bracket_pos + 1
    return []


def parse_transcript_token_usage(
    transcript_path: Path,
    *,
    fallback_agent_name: Optional[str] = None,
    conversation_id: Optional[str] = None,
    role: ConversationTokenRole = ConversationTokenRole.MAIN,
    include_analytics: bool = False,
    default_phase: WorkflowPhase = WorkflowPhase.UNKNOWN,
) -> ParsedTranscriptTokens:
    """
    Streams a JSONL transcript file and aggregates token usage, deduplicating
    steps by `(step_index, created_at)` (falling back to line index if `step_index`
    is missing).
    """
    if include_analytics:
        analytics = parse_transcript_analytics(
            transcript_path,
            conversation_id=conversation_id or "",
            role=role,
            fallback_agent_name=fallback_agent_name,
            default_phase=default_phase,
        )
        return ParsedTranscriptTokens(
            input_tokens=analytics.total_input_tokens,
            cache_read_tokens=analytics.total_cache_read_tokens,
            output_tokens=analytics.total_output_tokens,
            total_tokens=analytics.total_tokens,
            step_count=sum(1 for s in analytics.steps if s.total_tokens > 0),
            model=analytics.model,
            agent_name=analytics.agent_name,
            analytics=analytics,
        )
    cleaned_agent_name = _clean_optional_str(fallback_agent_name)
    if not transcript_path.is_file():
        return ParsedTranscriptTokens(agent_name=cleaned_agent_name)

    seen_steps: Set[Tuple[Tuple[str, int], Optional[str]]] = set()
    total_input = 0
    total_cache_read = 0
    total_output = 0
    step_count = 0
    latest_model: Optional[str] = None

    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line_idx, raw_line in enumerate(fh):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue

                raw_step_idx = data.get("step_index")
                if raw_step_idx is not None and not isinstance(raw_step_idx, bool):
                    try:
                        step_key: Tuple[str, int] = ("step", int(raw_step_idx))
                    except (TypeError, ValueError):
                        step_key = ("line", line_idx)
                else:
                    step_key = ("line", line_idx)

                raw_created = data.get("created_at")
                created_at = str(raw_created).strip() if raw_created is not None else None
                dedupe_key = (step_key, created_at)
                if dedupe_key in seen_steps:
                    continue
                seen_steps.add(dedupe_key)

                if any(
                    k in data
                    for k in (
                        "input_tokens",
                        "cache_read_tokens",
                        "output_tokens",
                        "cache_creation_input_tokens",
                    )
                ):
                    token_src = data
                elif isinstance(data.get("usage"), dict):
                    token_src = data["usage"]
                else:
                    token_src = data

                in_tok = _safe_nonneg_int(token_src.get("input_tokens")) + _safe_nonneg_int(
                    token_src.get("cache_creation_input_tokens")
                )
                cache_tok = _safe_nonneg_int(token_src.get("cache_read_tokens"))
                out_tok = _safe_nonneg_int(token_src.get("output_tokens"))

                total_input += in_tok
                total_cache_read += cache_tok
                total_output += out_tok

                if (in_tok + cache_tok + out_tok) > 0:
                    step_count += 1

                model_val = _clean_optional_str(data.get("model"))
                if model_val:
                    latest_model = model_val
    except OSError as exc:
        logger.warning("Failed reading transcript %s: %s", transcript_path, exc)
        return ParsedTranscriptTokens(agent_name=cleaned_agent_name)

    return ParsedTranscriptTokens(
        input_tokens=total_input,
        cache_read_tokens=total_cache_read,
        output_tokens=total_output,
        total_tokens=total_input + total_cache_read + total_output,
        step_count=step_count,
        model=latest_model,
        agent_name=cleaned_agent_name,
    )


def _detect_phase_from_user_input(
    content: str,
    current_phase: WorkflowPhase,
    role: ConversationTokenRole,
) -> WorkflowPhase:
    """Infers workflow phase from a USER_INPUT message."""
    if role == ConversationTokenRole.DIAGRAM:
        return WorkflowPhase.DIAGRAM
    text = (content or "").strip().lower()
    if not text:
        return current_phase
    if "validity" in text and (
        "stage 0" in text
        or "pre-flight" in text
        or "already_done" in text
        or "obsolete" in text
    ):
        return WorkflowPhase.VALIDATING
    if text.startswith("/new"):
        return WorkflowPhase.PLANNING
    if any(
        text.startswith(prefix)
        for prefix in ("/verify", "/save", "/review", "/address", "/merge")
    ) or any(
        marker in text
        for marker in (
            "[todo issues stage 3",
            "stage 3: closeout",
            "phase 3: closeout",
            "phase 3 closeout",
            "[todo issues completion gate",
        )
    ):
        return WorkflowPhase.CLOSEOUT
    if any(
        text.startswith(prefix)
        for prefix in ("/full-flow", "/swarm", "/proceed", "/plan-critic", "/replan")
    ) or "stage 2 handoff context" in text:
        return WorkflowPhase.IMPLEMENTING
    # Steering messages and worker briefs stay attributed to the pipeline stage they occur in.
    return current_phase


def _apportion_int(total: int, weights: Sequence[int]) -> List[int]:
    """Splits an integer total across weights, preserving the exact sum."""
    if not weights:
        return []
    if total <= 0:
        return [0] * len(weights)
    w_sum = sum(max(0, w) for w in weights)
    if w_sum <= 0:
        base, rem = divmod(total, len(weights))
        return [base + (1 if idx < rem else 0) for idx in range(len(weights))]
    raw = [(total * max(0, w)) / w_sum for w in weights]
    floored = [int(x) for x in raw]
    rem = total - sum(floored)
    if rem > 0:
        order = sorted(range(len(weights)), key=lambda i: raw[i] - floored[i], reverse=True)
        for idx in order[:rem]:
            floored[idx] += 1
    return floored


def parse_transcript_analytics(
    transcript_path: Path,
    *,
    conversation_id: str,
    role: ConversationTokenRole = ConversationTokenRole.MAIN,
    fallback_agent_name: Optional[str] = None,
    default_phase: WorkflowPhase = WorkflowPhase.UNKNOWN,
) -> ConversationAnalytics:
    """
    Parses a JSONL transcript into granular per-step, per-phase, per-tool, and
    output-driver analytics while deduplicating wrapped/replayed steps.
    """
    cleaned_agent_name = _clean_optional_str(fallback_agent_name)
    effective_default = (
        WorkflowPhase.DIAGRAM if role == ConversationTokenRole.DIAGRAM else default_phase
    )
    if not transcript_path.is_file():
        return ConversationAnalytics(
            conversation_id=conversation_id,
            role=role,
            agent_name=cleaned_agent_name,
        )

    seen_steps: Set[Tuple[Tuple[str, int], Optional[str]]] = set()
    current_phase = effective_default
    latest_model: Optional[str] = None

    steps: List[TokenStepTelemetry] = []
    cumulative = 0
    peak_context = 0
    total_input = 0
    total_cache = 0
    total_output = 0

    # Tool attribution state across adjacent PLANNER_RESPONSE -> GENERIC -> next PLANNER_RESPONSE
    tool_stats: Dict[str, Dict[str, int]] = {}
    pending_tools: List[Tuple[str, int]] = []  # (tool_name, arg_chars)
    pending_result_chars: List[int] = []

    def _ensure_tool(name: str) -> Dict[str, int]:
        return tool_stats.setdefault(
            name,
            {
                "call_count": 0,
                "output_tokens": 0,
                "marginal_input_tokens": 0,
                "result_chars": 0,
            },
        )

    def _flush_pending_tool_inputs(next_input_tokens: int) -> None:
        if not pending_tools:
            return
        # Match GENERIC result sizes positionally to pending tool calls
        matched_chars = [
            pending_result_chars[i] if i < len(pending_result_chars) else 0
            for i in range(len(pending_tools))
        ]
        # Any extra GENERIC results get attributed to the last tool
        if len(pending_result_chars) > len(pending_tools) and matched_chars:
            matched_chars[-1] += sum(pending_result_chars[len(pending_tools) :])

        input_splits = _apportion_int(next_input_tokens, matched_chars)
        for (t_name, _), r_chars, m_in in zip(pending_tools, matched_chars, input_splits):
            st = _ensure_tool(t_name)
            st["result_chars"] += r_chars
            st["marginal_input_tokens"] += m_in
        pending_tools.clear()
        pending_result_chars.clear()

    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line_idx, raw_line in enumerate(fh):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue

                rec_source = str(data.get("source") or "").strip().upper()
                rec_type = str(data.get("type") or "").strip().upper()

                if rec_type == "USER_INPUT" or rec_source == "USER_EXPLICIT":
                    current_phase = _detect_phase_from_user_input(
                        str(data.get("content") or ""),
                        current_phase,
                        role,
                    )
                    continue

                if rec_type == "GENERIC":
                    if pending_tools:
                        content_str = str(data.get("content") or "")
                        pending_result_chars.append(len(content_str))
                    continue

                raw_step_idx = data.get("step_index")
                if raw_step_idx is not None and not isinstance(raw_step_idx, bool):
                    try:
                        step_num = int(raw_step_idx)
                        step_key: Tuple[str, int] = ("step", step_num)
                    except (TypeError, ValueError):
                        step_num = line_idx
                        step_key = ("line", line_idx)
                else:
                    step_num = line_idx
                    step_key = ("line", line_idx)

                raw_created = data.get("created_at")
                created_at = str(raw_created).strip() if raw_created is not None else None
                dedupe_key = (step_key, created_at)
                if dedupe_key in seen_steps:
                    continue
                seen_steps.add(dedupe_key)

                if any(
                    k in data
                    for k in (
                        "input_tokens",
                        "cache_read_tokens",
                        "output_tokens",
                        "cache_creation_input_tokens",
                    )
                ):
                    token_src = data
                elif isinstance(data.get("usage"), dict):
                    token_src = data["usage"]
                else:
                    token_src = data

                in_tok = _safe_nonneg_int(token_src.get("input_tokens")) + _safe_nonneg_int(
                    token_src.get("cache_creation_input_tokens")
                )
                cache_tok = _safe_nonneg_int(token_src.get("cache_read_tokens"))
                out_tok = _safe_nonneg_int(token_src.get("output_tokens"))
                step_total = in_tok + cache_tok + out_tok

                model_val = _clean_optional_str(data.get("model"))
                if model_val:
                    latest_model = model_val

                raw_tools = data.get("tool_calls") or []
                if not isinstance(raw_tools, list):
                    raw_tools = []
                tool_entries: List[Tuple[str, int]] = []
                for tc in raw_tools:
                    if not isinstance(tc, dict):
                        continue
                    t_name = str(tc.get("name") or tc.get("tool_name") or "").strip()
                    if not t_name:
                        continue
                    raw_args = tc.get("arguments") if "arguments" in tc else tc.get("args")
                    if isinstance(raw_args, str):
                        arg_len = len(raw_args)
                    elif raw_args is not None:
                        arg_len = len(json.dumps(raw_args, ensure_ascii=False))
                    else:
                        arg_len = 0
                    tool_entries.append((t_name, max(1, arg_len)))

                # Attribute previous turn's tool calls with this turn's fresh input tokens
                if step_total > 0:
                    _flush_pending_tool_inputs(in_tok)

                if step_total <= 0 and not tool_entries:
                    continue

                thinking_chars = len(str(data.get("thinking") or ""))
                tool_call_chars = sum(arg_len for _, arg_len in tool_entries)
                text_chars = len(str(data.get("content") or ""))
                think_out, tool_out, text_out = _apportion_int(
                    out_tok, [thinking_chars, tool_call_chars, text_chars]
                )

                # Attribute this turn's tool-call output tokens to each invoked tool
                if tool_entries:
                    call_out_pool = tool_out if tool_out > 0 else out_tok
                    out_splits = _apportion_int(call_out_pool, [arg_len for _, arg_len in tool_entries])
                    for (t_name, _), t_out in zip(tool_entries, out_splits):
                        st = _ensure_tool(t_name)
                        st["call_count"] += 1
                        st["output_tokens"] += t_out
                    pending_tools = list(tool_entries)
                    pending_result_chars = []

                cumulative += step_total
                ctx_tok = in_tok + cache_tok
                if ctx_tok > peak_context:
                    peak_context = ctx_tok
                total_input += in_tok
                total_cache += cache_tok
                total_output += out_tok

                steps.append(
                    TokenStepTelemetry(
                        step_index=step_num,
                        timeline_index=len(steps),
                        timestamp=created_at,
                        conversation_id=conversation_id,
                        role=role,
                        agent_name=cleaned_agent_name,
                        phase=current_phase,
                        model=model_val or latest_model,
                        input_tokens=in_tok,
                        cache_read_tokens=cache_tok,
                        output_tokens=out_tok,
                        total_tokens=step_total,
                        cumulative_tokens=cumulative,
                        context_tokens=ctx_tok,
                        tools=[t_name for t_name, _ in tool_entries],
                        thinking_output_tokens=think_out,
                        tool_call_output_tokens=tool_out,
                        text_output_tokens=text_out,
                    )
                )

        # Flush any trailing tool calls that didn't have a subsequent turn yet
        _flush_pending_tool_inputs(0)
    except OSError as exc:
        logger.warning("Failed reading transcript analytics %s: %s", transcript_path, exc)
        return ConversationAnalytics(
            conversation_id=conversation_id,
            role=role,
            agent_name=cleaned_agent_name,
        )

    grand_total = total_input + total_cache + total_output
    phases = _aggregate_phases(steps, grand_total)
    tools = _aggregate_tools(tool_stats)
    output_drivers = _aggregate_output_drivers(steps, total_output)

    return ConversationAnalytics(
        analytics_version=ANALYTICS_SCHEMA_VERSION,
        conversation_id=conversation_id,
        role=role,
        agent_name=cleaned_agent_name,
        model=latest_model,
        steps=steps,
        tools=tools,
        phases=phases,
        output_drivers=output_drivers,
        peak_context_tokens=peak_context,
        total_input_tokens=total_input,
        total_cache_read_tokens=total_cache,
        total_output_tokens=total_output,
        total_tokens=grand_total,
    )


def _aggregate_phases(
    steps: Sequence[TokenStepTelemetry],
    grand_total: int,
) -> List[PhaseTokenBreakdown]:
    buckets: Dict[WorkflowPhase, Dict[str, int]] = {}
    for st in steps:
        b = buckets.setdefault(
            st.phase,
            {"step_count": 0, "input": 0, "cache": 0, "output": 0, "total": 0},
        )
        b["step_count"] += 1
        b["input"] += st.input_tokens
        b["cache"] += st.cache_read_tokens
        b["output"] += st.output_tokens
        b["total"] += st.total_tokens

    denom = grand_total if grand_total > 0 else 1
    out = [
        PhaseTokenBreakdown(
            phase=phase,
            step_count=vals["step_count"],
            input_tokens=vals["input"],
            cache_read_tokens=vals["cache"],
            output_tokens=vals["output"],
            total_tokens=vals["total"],
            share_pct=round((vals["total"] / denom) * 100.0, 2),
        )
        for phase, vals in buckets.items()
    ]
    out.sort(key=lambda p: p.total_tokens, reverse=True)
    return out


def _aggregate_tools(tool_stats: Dict[str, Dict[str, int]]) -> List[ToolTokenCost]:
    total_attributed = sum(
        v["output_tokens"] + v["marginal_input_tokens"] for v in tool_stats.values()
    )
    denom = total_attributed if total_attributed > 0 else 1
    out: List[ToolTokenCost] = []
    for t_name, vals in tool_stats.items():
        tot = vals["output_tokens"] + vals["marginal_input_tokens"]
        r_chars = vals["result_chars"]
        out.append(
            ToolTokenCost(
                tool_name=t_name,
                call_count=vals["call_count"],
                output_tokens=vals["output_tokens"],
                marginal_input_tokens=vals["marginal_input_tokens"],
                result_chars=r_chars,
                est_result_tokens=(r_chars + 3) // 4 if r_chars > 0 else 0,
                total_tokens=tot,
                share_pct=round((tot / denom) * 100.0, 2),
            )
        )
    out.sort(key=lambda t: (t.total_tokens, t.result_chars, t.call_count), reverse=True)
    return out


def _aggregate_output_drivers(
    steps: Sequence[TokenStepTelemetry],
    total_output: int,
) -> List[OutputDriverBreakdown]:
    think_tok = sum(s.thinking_output_tokens for s in steps)
    tool_tok = sum(s.tool_call_output_tokens for s in steps)
    text_tok = sum(s.text_output_tokens for s in steps)
    think_steps = sum(1 for s in steps if s.thinking_output_tokens > 0)
    tool_steps = sum(1 for s in steps if s.tool_call_output_tokens > 0)
    text_steps = sum(1 for s in steps if s.text_output_tokens > 0)
    denom = total_output if total_output > 0 else 1

    drivers = [
        OutputDriverBreakdown(
            category=OutputDriverCategory.THINKING,
            output_tokens=think_tok,
            step_count=think_steps,
            share_pct=round((think_tok / denom) * 100.0, 2),
        ),
        OutputDriverBreakdown(
            category=OutputDriverCategory.TOOL_CALLS,
            output_tokens=tool_tok,
            step_count=tool_steps,
            share_pct=round((tool_tok / denom) * 100.0, 2),
        ),
        OutputDriverBreakdown(
            category=OutputDriverCategory.TEXT_RESPONSE,
            output_tokens=text_tok,
            step_count=text_steps,
            share_pct=round((text_tok / denom) * 100.0, 2),
        ),
    ]
    drivers.sort(key=lambda d: d.output_tokens, reverse=True)
    return drivers


def discover_child_conversations(
    transcript_path: Path,
    *,
    parent_conversation_id: str,
    parent_role: ConversationTokenRole = ConversationTokenRole.MAIN,
    default_phase: WorkflowPhase = WorkflowPhase.UNKNOWN,
) -> List[DiscoveredChildConversation]:
    """
    Walks a JSONL transcript in append order and discovers child subagent and
    swarm worker conversations ONLY from `GENERIC` outputs paired with preceding
    `MODEL` `PLANNER_RESPONSE` tool calls (`invoke_subagent`, `swarm` `add`/`status`,
    or `manage_subagents` `list`), attributing each child to the parent's active phase.
    """
    if not transcript_path.is_file():
        return []

    discovered: Dict[str, DiscoveredChildConversation] = {}
    current_phase = (
        WorkflowPhase.DIAGRAM if parent_role == ConversationTokenRole.DIAGRAM else default_phase
    )
    pending_invoke_meta: List[Tuple[Optional[str], WorkflowPhase]] = []
    pending_swarm_add_meta: List[Tuple[Optional[str], WorkflowPhase]] = []
    pending_swarm_statuses = 0
    pending_list_subagents = 0
    pending_other_tools = 0

    def _record_child(
        cid: Optional[str],
        role: ConversationTokenRole,
        agent_name: Optional[str],
        phase: Optional[WorkflowPhase] = None,
    ) -> None:
        if not cid or not is_valid_conversation_id(cid):
            return
        if cid == parent_conversation_id:
            return
        eff_phase = phase if (phase is not None and phase != WorkflowPhase.UNKNOWN) else current_phase
        existing = discovered.get(cid)
        if existing is None:
            discovered[cid] = DiscoveredChildConversation(
                conversation_id=cid,
                role=role,
                agent_name=agent_name,
                parent_conversation_id=parent_conversation_id,
                phase=eff_phase,
            )
        else:
            if existing.agent_name is None and agent_name:
                existing.agent_name = agent_name
            if existing.phase == WorkflowPhase.UNKNOWN and eff_phase != WorkflowPhase.UNKNOWN:
                existing.phase = eff_phase

    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue

                rec_source = str(data.get("source") or "").strip().upper()
                rec_type = str(data.get("type") or "").strip().upper()

                if rec_type == "USER_INPUT" or rec_source == "USER_EXPLICIT":
                    current_phase = _detect_phase_from_user_input(
                        str(data.get("content") or ""),
                        current_phase,
                        parent_role,
                    )
                    continue

                if rec_source == "MODEL" and rec_type == "PLANNER_RESPONSE":
                    pending_invoke_meta = []
                    pending_swarm_add_meta = []
                    pending_swarm_statuses = 0
                    pending_list_subagents = 0
                    pending_other_tools = 0

                    raw_tools = data.get("tool_calls") or []
                    if not isinstance(raw_tools, list):
                        continue
                    for tc in raw_tools:
                        if not isinstance(tc, dict):
                            continue
                        tc_name = str(tc.get("name") or tc.get("tool_name") or "").strip().lower()
                        args = _extract_tool_args_dict(tc)
                        if tc_name == "invoke_subagent":
                            pending_invoke_meta.append(
                                (
                                    _extract_agent_name(
                                        args,
                                        keys=("Role", "role", "name", "Name", "TypeName", "type_name", "type"),
                                    ),
                                    _infer_child_phase_from_spawn_args(args, current_phase),
                                )
                            )
                        elif tc_name == "swarm":
                            action = _arg_str(args, "action", "Action").lower()
                            if action == "add":
                                pending_swarm_add_meta.append(
                                    (
                                        _extract_agent_name(
                                            args,
                                            keys=("name", "Name", "Role", "role", "TypeName", "type_name"),
                                        ),
                                        _infer_child_phase_from_spawn_args(args, current_phase),
                                    )
                                )
                            elif action == "status":
                                pending_swarm_statuses += 1
                            else:
                                pending_other_tools += 1
                        elif tc_name == "manage_subagents":
                            action = _arg_str(args, "Action", "action").lower()
                            if action == "list":
                                pending_list_subagents += 1
                            else:
                                pending_other_tools += 1
                        else:
                            pending_other_tools += 1

                elif rec_type == "GENERIC":
                    if (
                        not pending_invoke_meta
                        and not pending_swarm_add_meta
                        and pending_swarm_statuses == 0
                        and pending_list_subagents == 0
                    ):
                        continue

                    raw_content = data.get("content")
                    if not isinstance(raw_content, str) or not raw_content.strip():
                        continue
                    body = _strip_generic_header(raw_content)
                    if not body or body.startswith(_SKIP_GENERIC_PREFIXES):
                        continue

                    # 1. manage_subagents{Action:"list"}
                    if pending_list_subagents > 0 and "active subagent(s)" in body:
                        if "You have 0 active subagent(s)" not in body:
                            for item in _extract_json_array(body):
                                cid = _extract_cid(item)
                                name = _extract_agent_name(
                                    item,
                                    keys=("Role", "role", "name", "Name", "TypeName", "type_name", "type"),
                                )
                                _record_child(cid, ConversationTokenRole.SUBAGENT, name, current_phase)
                        pending_list_subagents = max(0, pending_list_subagents - 1)
                        continue

                    # 2. swarm{action:"add" | "status"}
                    if pending_swarm_add_meta or pending_swarm_statuses > 0:
                        matched_swarm = False
                        for obj in _extract_json_dicts(body):
                            status_val = str(obj.get("status") or "").strip().lower()
                            if pending_swarm_add_meta and status_val == "added":
                                fallback_name, child_phase = pending_swarm_add_meta.pop(0)
                                top_cid = _extract_cid(obj)
                                top_name = (
                                    _extract_agent_name(
                                        obj,
                                        keys=("name", "Name", "Role", "role", "TypeName", "type_name"),
                                    )
                                    or fallback_name
                                )
                                _record_child(
                                    top_cid, ConversationTokenRole.SWARM_WORKER, top_name, child_phase
                                )
                                members = obj.get("members")
                                if isinstance(members, list):
                                    for member in members:
                                        if isinstance(member, dict):
                                            m_cid = _extract_cid(member)
                                            m_name = (
                                                _extract_agent_name(
                                                    member,
                                                    keys=("name", "Name", "Role", "role", "TypeName", "type_name"),
                                                )
                                                or fallback_name
                                            )
                                            _record_child(
                                                m_cid,
                                                ConversationTokenRole.SWARM_WORKER,
                                                m_name,
                                                child_phase,
                                            )
                                matched_swarm = True
                            elif pending_swarm_statuses > 0 and isinstance(obj.get("members"), list):
                                for member in obj["members"]:
                                    if isinstance(member, dict):
                                        m_cid = _extract_cid(member)
                                        m_name = _extract_agent_name(
                                            member,
                                            keys=("name", "Name", "Role", "role", "TypeName", "type_name"),
                                        )
                                        _record_child(
                                            m_cid,
                                            ConversationTokenRole.SWARM_WORKER,
                                            m_name,
                                            current_phase,
                                        )
                                pending_swarm_statuses = max(0, pending_swarm_statuses - 1)
                                matched_swarm = True
                        if matched_swarm:
                            continue

                    # 3. invoke_subagent
                    if pending_invoke_meta:
                        is_explicit_create = "Created the following subagent" in body
                        is_pure_json_reply = pending_other_tools == 0 and body.lstrip().startswith("{")
                        if is_explicit_create or is_pure_json_reply:
                            found_any = False
                            for obj in _extract_json_dicts(body):
                                cid = _extract_cid(obj)
                                if cid:
                                    fallback_name, child_phase = (
                                        pending_invoke_meta.pop(0)
                                        if pending_invoke_meta
                                        else (None, current_phase)
                                    )
                                    agent_name = (
                                        _extract_agent_name(
                                            obj,
                                            keys=("Role", "role", "name", "Name", "TypeName", "type_name"),
                                        )
                                        or fallback_name
                                    )
                                    _record_child(
                                        cid, ConversationTokenRole.SUBAGENT, agent_name, child_phase
                                    )
                                    found_any = True
                            if not found_any and is_explicit_create:
                                for match in _SUBAGENT_CID_RE.finditer(body):
                                    cid = match.group(1).strip()
                                    if is_valid_conversation_id(cid):
                                        fallback_name, child_phase = (
                                            pending_invoke_meta.pop(0)
                                            if pending_invoke_meta
                                            else (None, current_phase)
                                        )
                                        _record_child(
                                            cid,
                                            ConversationTokenRole.SUBAGENT,
                                            fallback_name,
                                            child_phase,
                                        )
    except OSError as exc:
        logger.warning("Failed scanning transcript %s for children: %s", transcript_path, exc)
        return []

    return list(discovered.values())


class IssueTokenTracker:
    """
    Incrementally parses and aggregates token usage across an issue's main runs,
    diagram conversations, and discovered subagent / swarm worker trees.
    """

    def __init__(
        self,
        repo: IssueRepository,
        *,
        brain_dirs: Optional[Sequence[Path]] = None,
    ) -> None:
        self.repo = repo
        self.brain_dirs = list(brain_dirs) if brain_dirs is not None else None

    def _find_transcript(self, conversation_id: str) -> Optional[Path]:
        if not is_valid_conversation_id(conversation_id):
            return None
        return find_transcript_path(
            conversation_id,
            prefer_full=True,
            brain_dirs=self.brain_dirs,
        )

    def sync_issue_tokens(self, issue_id: str, *, force: bool = False) -> Optional[IssueTokenUsage]:
        """Synchronizes per-conversation and aggregated token counters for one issue."""
        issue = self.repo.get_issue(issue_id)
        if issue is None:
            return None

        existing_records = self.repo.get_issue_conversation_tokens(
            issue_id, include_analytics=True
        )
        records_by_cid: Dict[str, ConversationTokenRecord] = {
            rec.conversation_id: rec for rec in existing_records
        }
        prev_by_cid: Dict[str, ConversationTokenRecord] = dict(records_by_cid)
        conv_stages: Dict[str, str] = (
            self.repo.list_issue_conversation_stages(issue_id)
            if hasattr(self.repo, "list_issue_conversation_stages")
            else {}
        )

        queue: Deque[
            Tuple[str, ConversationTokenRole, Optional[str], Optional[str], WorkflowPhase]
        ] = deque()
        enqueued: Set[str] = set()
        visited: Set[str] = set()
        phase_hints: Dict[str, WorkflowPhase] = {}

        def _enqueue(
            cid: Optional[str],
            role: ConversationTokenRole,
            agent_name: Optional[str] = None,
            parent_cid: Optional[str] = None,
            default_phase: WorkflowPhase = WorkflowPhase.UNKNOWN,
        ) -> None:
            if not cid or not is_valid_conversation_id(cid):
                return
            eff_phase = default_phase
            if eff_phase == WorkflowPhase.UNKNOWN:
                if role == ConversationTokenRole.DIAGRAM:
                    eff_phase = WorkflowPhase.DIAGRAM
                elif cid in conv_stages:
                    eff_phase = _stage_to_workflow_phase(conv_stages[cid])
                elif parent_cid and parent_cid in phase_hints:
                    eff_phase = phase_hints[parent_cid]
            if eff_phase != WorkflowPhase.UNKNOWN:
                phase_hints[cid] = eff_phase
            if cid in enqueued:
                return
            enqueued.add(cid)
            queue.append((cid, role, agent_name, parent_cid, eff_phase))

        # Seed primary issue conversations, historical workflow_runs, stage events, and diagram conversation
        _enqueue(issue.conversation_id, ConversationTokenRole.MAIN)
        for run_cid in self.repo.list_issue_run_conversation_ids(issue_id):
            _enqueue(run_cid, ConversationTokenRole.MAIN)
        if hasattr(self.repo, "list_issue_event_conversation_ids"):
            for ev_cid in self.repo.list_issue_event_conversation_ids(issue_id):
                _enqueue(ev_cid, ConversationTokenRole.MAIN)
        _enqueue(
            issue.diagram_conversation_id,
            ConversationTokenRole.DIAGRAM,
            default_phase=WorkflowPhase.DIAGRAM,
        )

        def _is_cached_analytics_current(rec: Optional[ConversationTokenRecord]) -> bool:
            if rec is None or not rec.analytics_json:
                return False
            try:
                parsed_meta = json.loads(rec.analytics_json)
                return (
                    isinstance(parsed_meta, dict)
                    and int(parsed_meta.get("analytics_version") or 1) >= ANALYTICS_SCHEMA_VERSION
                )
            except Exception:
                return False

        records_to_upsert: List[ConversationTokenRecord] = []

        def _drain_bfs() -> None:
            while queue:
                cid, role, agent_name, parent_cid, default_phase = queue.popleft()
                if cid in visited:
                    continue
                visited.add(cid)

                cached = records_by_cid.get(cid)
                path = self._find_transcript(cid)
                if path is None:
                    # Preserve any historical cached record even if transcript is absent on disk
                    continue

                try:
                    st = path.stat()
                except OSError as exc:
                    logger.warning("Failed stat on transcript %s: %s", path, exc)
                    continue

                st_mtime = max(0.0, float(st.st_mtime))
                st_size = max(0, int(st.st_size))

                if (
                    not force
                    and cached is not None
                    and abs(cached.file_mtime - st_mtime) < 1e-6
                    and cached.file_size == st_size
                    and _is_cached_analytics_current(cached)
                ):
                    continue

                fallback_name = agent_name or (cached.agent_name if cached else None)
                effective_role = cached.role if cached is not None else role
                if role in (ConversationTokenRole.MAIN, ConversationTokenRole.DIAGRAM):
                    effective_role = role

                eff_default_phase = default_phase
                if eff_default_phase == WorkflowPhase.UNKNOWN:
                    if effective_role == ConversationTokenRole.DIAGRAM:
                        eff_default_phase = WorkflowPhase.DIAGRAM
                    elif cid in conv_stages:
                        eff_default_phase = _stage_to_workflow_phase(conv_stages[cid])
                    elif parent_cid and parent_cid in phase_hints:
                        eff_default_phase = phase_hints[parent_cid]

                parsed = parse_transcript_token_usage(
                    path,
                    fallback_agent_name=fallback_name,
                    conversation_id=cid,
                    role=effective_role,
                    include_analytics=True,
                    default_phase=eff_default_phase,
                )
                if eff_default_phase == WorkflowPhase.UNKNOWN and parsed.analytics and parsed.analytics.steps:
                    first_known = next(
                        (s.phase for s in parsed.analytics.steps if s.phase != WorkflowPhase.UNKNOWN),
                        WorkflowPhase.UNKNOWN,
                    )
                    if first_known != WorkflowPhase.UNKNOWN:
                        eff_default_phase = first_known
                if eff_default_phase != WorkflowPhase.UNKNOWN:
                    phase_hints[cid] = eff_default_phase

                children = discover_child_conversations(
                    path,
                    parent_conversation_id=cid,
                    parent_role=effective_role,
                    default_phase=eff_default_phase,
                )

                new_rec = ConversationTokenRecord(
                    issue_id=issue_id,
                    conversation_id=cid,
                    role=effective_role,
                    agent_name=parsed.agent_name or (cached.agent_name if cached else None),
                    parent_conversation_id=parent_cid
                    or (cached.parent_conversation_id if cached else None),
                    model=parsed.model or (cached.model if cached else None),
                    input_tokens=parsed.input_tokens,
                    cache_read_tokens=parsed.cache_read_tokens,
                    output_tokens=parsed.output_tokens,
                    total_tokens=parsed.total_tokens,
                    step_count=parsed.step_count,
                    file_mtime=st_mtime,
                    file_size=st_size,
                    updated_at=utc_now_iso(),
                    analytics_json=parsed.analytics.model_dump_json() if parsed.analytics else None,
                )
                records_by_cid[cid] = new_rec
                records_to_upsert.append(new_rec)

                for child in children:
                    _enqueue(
                        child.conversation_id,
                        child.role,
                        child.agent_name,
                        cid,
                        child.phase,
                    )

        _drain_bfs()

        # Re-seed any previously cached conversations (e.g., children of an unchanged parent
        # or superseded diagram/run records) so their transcripts are still checked for growth.
        for cached_rec in existing_records:
            if cached_rec.conversation_id not in enqueued:
                _enqueue(
                    cached_rec.conversation_id,
                    cached_rec.role,
                    cached_rec.agent_name,
                    cached_rec.parent_conversation_id,
                )
        if queue:
            _drain_bfs()

        if records_to_upsert:
            self.repo.upsert_issue_conversation_tokens(records_to_upsert)
            self._emit_telemetry_deltas(issue, records_to_upsert, prev_by_cid)

        all_records = list(records_by_cid.values())
        input_tokens = sum(r.input_tokens for r in all_records)
        cache_read_tokens = sum(r.cache_read_tokens for r in all_records)
        output_tokens = sum(r.output_tokens for r in all_records)
        total_tokens = input_tokens + cache_read_tokens + output_tokens
        non_cached_tokens = input_tokens + output_tokens
        subagent_count = sum(
            1
            for r in all_records
            if r.role in (ConversationTokenRole.SUBAGENT, ConversationTokenRole.SWARM_WORKER)
        )
        step_count = sum(r.step_count for r in all_records)
        is_live = (
            issue.status in (IssueStatus.PLANNING, IssueStatus.IMPLEMENTING)
            or issue.diagram_status == DiagramStatus.GENERATING
        )

        usage = IssueTokenUsage(
            input_tokens=input_tokens,
            cache_read_tokens=cache_read_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            non_cached_tokens=non_cached_tokens,
            conversation_count=len(all_records),
            subagent_count=subagent_count,
            step_count=step_count,
            last_synced_at=utc_now_iso(),
            is_live=is_live,
        )
        self.repo.update_issue_token_totals(issue_id, usage)
        if is_live:
            self._update_running_quota_estimate(issue_id, usage)
        return usage

    def _update_running_quota_estimate(self, issue_id: str, usage: IssueTokenUsage) -> None:
        """Records quota baseline and updates the running quota-to-token estimate while an issue is active."""
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        try:
            from hub.quota_service import AccountQuotaService

            if not hasattr(self, "_account_quota_service"):
                self._account_quota_service = AccountQuotaService()
            current_pct = self._account_quota_service.get_account_quota().remaining_pct
            baseline_key = f"quota_baseline:{issue_id}"
            raw_baseline = self.repo.get_meta(baseline_key)
            if raw_baseline is None:
                self.repo.set_meta(baseline_key, str(current_pct))
                return
            baseline_pct = float(raw_baseline)
            if current_pct < baseline_pct and usage.total_tokens > 0:
                est = estimate_quota_capacity(
                    quota_pct_before=baseline_pct,
                    quota_pct_after=current_pct,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cache_read_tokens=usage.cache_read_tokens,
                )
                self.repo.set_meta("quota_capacity_estimate", est.model_dump_json())
        except Exception:
            pass

    def get_issue_token_analytics(
        self,
        issue_id: str,
        *,
        conversation_id: Optional[str] = None,
        sync: bool = True,
    ) -> Optional[IssueTokenAnalyticsResponse]:
        """
        Returns granular multi-chart token analytics for an issue, optionally
        filtered to a single conversation_id.
        """
        issue = self.repo.get_issue(issue_id)
        if issue is None:
            return None

        usage: Optional[IssueTokenUsage] = None
        if sync:
            usage = self.sync_issue_tokens(issue_id)

        records = self.repo.get_issue_conversation_tokens(issue_id, include_analytics=True)
        conv_stages: Dict[str, str] = (
            self.repo.list_issue_conversation_stages(issue_id)
            if hasattr(self.repo, "list_issue_conversation_stages")
            else {}
        )
        backfill_records: List[ConversationTokenRecord] = []
        per_conv: List[ConversationAnalytics] = []

        for rec in records:
            if conversation_id and rec.conversation_id != conversation_id:
                continue
            conv_analytics: Optional[ConversationAnalytics] = None
            if rec.analytics_json:
                try:
                    conv_analytics = ConversationAnalytics.model_validate_json(rec.analytics_json)
                except Exception:
                    conv_analytics = None
            if conv_analytics is None or conv_analytics.analytics_version < ANALYTICS_SCHEMA_VERSION:
                path = self._find_transcript(rec.conversation_id)
                if path is not None:
                    fallback_phase = (
                        WorkflowPhase.DIAGRAM
                        if rec.role == ConversationTokenRole.DIAGRAM
                        else _stage_to_workflow_phase(
                            conv_stages.get(rec.conversation_id)
                            or conv_stages.get(rec.parent_conversation_id or "")
                        )
                    )
                    conv_analytics = parse_transcript_analytics(
                        path,
                        conversation_id=rec.conversation_id,
                        role=rec.role,
                        fallback_agent_name=rec.agent_name,
                        default_phase=fallback_phase,
                    )
                    backfill_records.append(
                        rec.model_copy(update={"analytics_json": conv_analytics.model_dump_json()})
                    )
            if conv_analytics is not None:
                per_conv.append(conv_analytics)

        if backfill_records:
            self.repo.upsert_issue_conversation_tokens(backfill_records)

        # Merge steps chronologically across selected conversations
        merged_steps: List[TokenStepTelemetry] = []
        for ca in per_conv:
            merged_steps.extend(ca.steps)
        merged_steps.sort(
            key=lambda s: (s.timestamp or "", s.conversation_id, s.step_index, s.timeline_index)
        )

        running_cum = 0
        reindexed_steps: List[TokenStepTelemetry] = []
        for idx, st in enumerate(merged_steps):
            running_cum += st.total_tokens
            reindexed_steps.append(
                st.model_copy(update={"timeline_index": idx, "cumulative_tokens": running_cum})
            )

        total_in = sum(s.input_tokens for s in reindexed_steps)
        total_cache = sum(s.cache_read_tokens for s in reindexed_steps)
        total_out = sum(s.output_tokens for s in reindexed_steps)
        grand_total = total_in + total_cache + total_out

        phases = _aggregate_phases(reindexed_steps, grand_total)

        merged_tool_stats: Dict[str, Dict[str, int]] = {}
        for ca in per_conv:
            for t in ca.tools:
                b = merged_tool_stats.setdefault(
                    t.tool_name,
                    {"call_count": 0, "output_tokens": 0, "marginal_input_tokens": 0, "result_chars": 0},
                )
                b["call_count"] += t.call_count
                b["output_tokens"] += t.output_tokens
                b["marginal_input_tokens"] += t.marginal_input_tokens
                b["result_chars"] += t.result_chars
        tools = _aggregate_tools(merged_tool_stats)
        output_drivers = _aggregate_output_drivers(reindexed_steps, total_out)

        prompt_total = total_in + total_cache
        cache_hit_pct = round((total_cache / prompt_total) * 100.0, 2) if prompt_total > 0 else 0.0
        non_cached = total_in + total_out
        out_ratio = round(total_out / non_cached, 3) if non_cached > 0 else 0.0
        peak_ctx = max((s.context_tokens for s in reindexed_steps), default=0)

        top_phase_item = phases[0] if phases else None
        top_tool_item = tools[0] if tools else None
        top_driver_item = output_drivers[0] if output_drivers and output_drivers[0].output_tokens > 0 else None

        filtered_records = [
            r for r in records if not conversation_id or r.conversation_id == conversation_id
        ]
        top_conv_rec = max(filtered_records, key=lambda r: r.total_tokens, default=None)

        bottleneck = BottleneckSummary(
            cache_hit_rate_pct=cache_hit_pct,
            peak_context_tokens=peak_ctx,
            output_to_non_cached_ratio=out_ratio,
            top_phase=top_phase_item.phase if top_phase_item else None,
            top_phase_tokens=top_phase_item.total_tokens if top_phase_item else 0,
            top_tool=top_tool_item.tool_name if top_tool_item else None,
            top_tool_tokens=top_tool_item.total_tokens if top_tool_item else 0,
            top_output_driver=top_driver_item.category if top_driver_item else None,
            top_output_driver_tokens=top_driver_item.output_tokens if top_driver_item else 0,
            top_conversation_id=top_conv_rec.conversation_id if top_conv_rec else None,
            top_conversation_label=(
                (top_conv_rec.agent_name or top_conv_rec.role.value) if top_conv_rec else None
            ),
            top_conversation_tokens=top_conv_rec.total_tokens if top_conv_rec else 0,
        )

        if usage is None:
            usage = issue.token_usage

        return IssueTokenAnalyticsResponse(
            issue_id=issue_id,
            filter_conversation_id=conversation_id,
            token_usage=usage,
            conversations=records,
            steps=reindexed_steps,
            phases=phases,
            tools=tools,
            output_drivers=output_drivers,
            bottleneck=bottleneck,
        )

    @staticmethod
    def _emit_telemetry_deltas(
        issue: Any,
        records_to_upsert: List[ConversationTokenRecord],
        prev_by_cid: Dict[str, ConversationTokenRecord],
    ) -> None:
        """Forwards positive token deltas to hub TelemetryStorage so the quota widget stays current."""
        try:
            from gravitron_sdk.telemetry.models import TelemetryEvent
            from gravitron_sdk.telemetry.storage import TelemetryStorage
        except Exception:
            return

        model_tier = (
            issue.model_tier.value
            if hasattr(issue.model_tier, "value")
            else str(issue.model_tier or "flash")
        )
        storage = TelemetryStorage()
        for rec in records_to_upsert:
            prev = prev_by_cid.get(rec.conversation_id)
            prev_prompt = (prev.input_tokens + prev.cache_read_tokens) if prev else 0
            prev_completion = prev.output_tokens if prev else 0
            delta_prompt = max(0, (rec.input_tokens + rec.cache_read_tokens) - prev_prompt)
            delta_completion = max(0, rec.output_tokens - prev_completion)
            delta_total = delta_prompt + delta_completion
            if delta_total <= 0:
                continue
            try:
                storage.record_event(
                    TelemetryEvent(
                        plugin_slug="todo-issues",
                        agent_id=rec.agent_name or rec.role.value,
                        conversation_id=rec.conversation_id,
                        model_tier=model_tier,
                        prompt_tokens_est=delta_prompt,
                        completion_tokens_est=delta_completion,
                        total_tokens_est=delta_total,
                    )
                )
            except Exception:
                pass

    def sync_active_issues(
        self,
        *,
        project_path: Optional[str] = None,
        force: bool = False,
    ) -> List[IssueTokenUsage]:
        """Synchronizes token totals for all active or diagram-generating issues."""
        active_issues = self.repo.list_issues(
            project_path=project_path,
            statuses=[IssueStatus.PLANNING, IssueStatus.IMPLEMENTING],
            include_all_projects=(not project_path),
        )
        generating_issues = self.repo.list_generating_diagram_issues()

        seen_ids: Set[str] = set()
        target_ids: List[str] = []
        for iss in active_issues:
            if iss.id not in seen_ids:
                seen_ids.add(iss.id)
                target_ids.append(iss.id)
        for iss in generating_issues:
            if project_path and iss.project_path != project_path:
                continue
            if iss.id not in seen_ids:
                seen_ids.add(iss.id)
                target_ids.append(iss.id)

        results: List[IssueTokenUsage] = []
        for iss_id in target_ids:
            usage = self.sync_issue_tokens(iss_id, force=force)
            if usage is not None:
                results.append(usage)
        return results


def estimate_quota_capacity(
    quota_pct_before: float,
    quota_pct_after: float,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
) -> models.QuotaCapacityEstimate:
    """Calculates how many cached, input, output, and total tokens 100% and remaining quota represent."""
    before = max(0.0, min(100.0, float(quota_pct_before)))
    after = max(0.0, min(100.0, float(quota_pct_after)))
    pct_used = max(0.0, round(before - after, 4))

    in_tok = max(0, int(input_tokens))
    out_tok = max(0, int(output_tokens))
    cache_tok = max(0, int(cache_read_tokens))
    tot_tok = in_tok + out_tok + cache_tok

    if pct_used <= 0.0:
        return models.QuotaCapacityEstimate(
            quota_pct_before=before,
            quota_pct_after=after,
            quota_pct_used=pct_used,
            issue_input_tokens=in_tok,
            issue_output_tokens=out_tok,
            issue_cache_read_tokens=cache_tok,
            issue_total_tokens=tot_tok,
        )

    total_scale = 100.0 / pct_used
    rem_scale = after / pct_used

    return models.QuotaCapacityEstimate(
        quota_pct_before=before,
        quota_pct_after=after,
        quota_pct_used=pct_used,
        issue_input_tokens=in_tok,
        issue_output_tokens=out_tok,
        issue_cache_read_tokens=cache_tok,
        issue_total_tokens=tot_tok,
        estimated_total_input_tokens=round(in_tok * total_scale),
        estimated_total_output_tokens=round(out_tok * total_scale),
        estimated_total_cache_read_tokens=round(cache_tok * total_scale),
        estimated_total_tokens=round(tot_tok * total_scale),
        estimated_remaining_input_tokens=round(in_tok * rem_scale),
        estimated_remaining_output_tokens=round(out_tok * rem_scale),
        estimated_remaining_cache_read_tokens=round(cache_tok * rem_scale),
        estimated_remaining_tokens=round(tot_tok * rem_scale),
    )
