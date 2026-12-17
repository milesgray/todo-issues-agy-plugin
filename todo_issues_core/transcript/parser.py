"""
Antigravity transcript.jsonl / transcript_full.jsonl discovery and parsing utilities.
Reusable across Gravitron Hub routers, sidecars, and consumer plugins.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from .models import (
    TranscriptFeedResponse,
    TranscriptRecord,
    TranscriptToolCall,
)

logger = logging.getLogger("Gravitron.Transcript")


def default_brain_dirs() -> List[Path]:
    """Return the standard Antigravity brain directories in priority order."""
    dirs: List[Path] = []
    env_dir = (os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or "").strip()
    if env_dir:
        dirs.append(Path(env_dir).expanduser() / "brain")
    for candidate in (
        Path.home() / ".gemini" / "antigravity" / "brain",
        Path.home() / ".gemini" / "antigravity-ide" / "brain",
    ):
        if candidate not in dirs:
            dirs.append(candidate)
    return dirs


def parse_iso_to_epoch(iso_str: Optional[str]) -> Optional[float]:
    """Convert an ISO-8601 timestamp string into a POSIX epoch float."""
    if not iso_str:
        return None
    try:
        cleaned = str(iso_str).replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned).timestamp()
    except Exception:
        return None


def find_transcript_path(
    conversation_id: str,
    *,
    prefer_full: bool = False,
    brain_dirs: Optional[Sequence[Path]] = None,
) -> Optional[Path]:
    """Locate transcript.jsonl (or transcript_full.jsonl when prefer_full=True) for a conversation."""
    if not conversation_id:
        return None
    order = (
        ("transcript_full.jsonl", "transcript.jsonl")
        if prefer_full
        else ("transcript.jsonl", "transcript_full.jsonl")
    )
    search_dirs = list(brain_dirs) if brain_dirs is not None else default_brain_dirs()
    for brain in search_dirs:
        for filename in order:
            candidate = brain / conversation_id / ".system_generated" / "logs" / filename
            if candidate.is_file():
                return candidate
    return None


def read_transcript_records(
    conversation_id: str,
    limit: int = 200,
    *,
    prefer_full: bool = False,
    brain_dirs: Optional[Sequence[Path]] = None,
) -> Tuple[bool, int, List[TranscriptRecord]]:
    """Read and parse transcript steps into strongly typed TranscriptRecord objects."""
    path = find_transcript_path(
        conversation_id,
        prefer_full=prefer_full,
        brain_dirs=brain_dirs,
    )
    if path is None:
        return False, 0, []

    records: List[TranscriptRecord] = []
    total_steps = 0
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        non_empty = [ln.strip() for ln in raw_lines if ln.strip()]
        total_steps = len(non_empty)
        selected = non_empty[-limit:] if limit > 0 else non_empty
        for ln in selected:
            try:
                data = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue

            raw_tools = data.get("tool_calls") or []
            parsed_tools: List[TranscriptToolCall] = []
            if isinstance(raw_tools, list):
                for tc in raw_tools:
                    if isinstance(tc, dict):
                        parsed_tools.append(
                            TranscriptToolCall(
                                name=str(tc.get("name") or tc.get("tool_name") or "tool"),
                                arguments=tc.get("arguments") if "arguments" in tc else tc.get("args"),
                            )
                        )

            created_at = data.get("created_at")
            source = str(data.get("source") or "MODEL")
            records.append(
                TranscriptRecord(
                    step_index=int(data.get("step_index", 0)),
                    source=source,
                    type=str(data.get("type") or "PLANNER_RESPONSE"),
                    status=str(data.get("status") or "DONE"),
                    agent_id="User" if "USER" in source.upper() else "Antigravity",
                    content=data.get("content"),
                    thinking=data.get("thinking"),
                    tool_calls=parsed_tools,
                    created_at=created_at,
                    timestamp=parse_iso_to_epoch(created_at),
                )
            )
    except Exception as exc:
        logger.warning("Failed reading transcript %s: %s", path, exc)
        return True, 0, []

    return True, total_steps, records


def get_transcript_feed(
    conversation_id: Optional[str],
    limit: int = 200,
    *,
    prefer_full: bool = False,
    brain_dirs: Optional[Sequence[Path]] = None,
) -> TranscriptFeedResponse:
    """Return a structured TranscriptFeedResponse for a conversation ID."""
    if not conversation_id:
        return TranscriptFeedResponse(
            conversation_id=conversation_id,
            transcript_found=False,
            total_steps=0,
            records=[],
        )
    found, total, records = read_transcript_records(
        conversation_id,
        limit=limit,
        prefer_full=prefer_full,
        brain_dirs=brain_dirs,
    )
    return TranscriptFeedResponse(
        conversation_id=conversation_id,
        transcript_found=found,
        total_steps=total,
        records=records,
    )
