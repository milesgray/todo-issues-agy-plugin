"""
Strongly typed Pydantic v2 models for Antigravity live transcript feeds and IDE file opening.
Shared across Gravitron Hub and all consumer plugins.
"""

from __future__ import annotations

from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class TranscriptToolCall(BaseModel):
    """Structured tool invocation captured in a transcript step."""

    model_config = ConfigDict(extra="ignore")

    name: str = Field(default="tool")
    arguments: Any = Field(default=None)


class TranscriptRecord(BaseModel):
    """Normalized transcript step formatted for GravitronUI.LiveTranscript."""

    model_config = ConfigDict(extra="ignore")

    step_index: int = Field(default=0)
    source: str = Field(default="MODEL")
    type: str = Field(default="PLANNER_RESPONSE")
    status: str = Field(default="DONE")
    agent_id: str = Field(default="Antigravity")
    content: Optional[str] = Field(default=None)
    thinking: Optional[str] = Field(default=None)
    tool_calls: List[TranscriptToolCall] = Field(default_factory=list)
    created_at: Optional[str] = Field(default=None)
    timestamp: Optional[float] = Field(default=None)


class TranscriptFeedResponse(BaseModel):
    """Generic live transcript feed payload for any Antigravity conversation."""

    model_config = ConfigDict(extra="ignore")

    conversation_id: Optional[str] = Field(default=None)
    transcript_found: bool = Field(default=False)
    total_steps: int = Field(default=0)
    records: List[TranscriptRecord] = Field(default_factory=list)


class OpenFileRequest(BaseModel):
    """Request payload for opening a local file path or file:// URI in an IDE."""

    model_config = ConfigDict(extra="ignore")

    path: str
    line: Optional[int] = Field(default=None, ge=1)


class OpenFileResponse(BaseModel):
    """Response payload after launching an IDE or OS opener for a local file."""

    model_config = ConfigDict(extra="ignore")

    ok: bool
    editor: str
    path: str
    message: str
