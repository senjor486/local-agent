from typing import Any

from pydantic import BaseModel, Field


class SessionRecord(BaseModel):
    id: str
    user_id: str
    agent_id: str
    title: str
    created_at: str
    updated_at: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class RunRecord(BaseModel):
    id: str
    session_id: str
    agent_id: str
    status: str
    error: str | None = None
    created_at: str
    updated_at: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class MessageRecord(BaseModel):
    id: str
    session_id: str
    run_id: str | None = None
    role: str
    content: str
    created_at: str
    attachments: list[dict[str, Any]] = Field(default_factory=list)


class RunEventRecord(BaseModel):
    id: str
    session_id: str
    run_id: str
    event_type: str
    data_json: str
    created_at: str


class SessionDetail(BaseModel):
    session: SessionRecord
    runs: list[RunRecord] = Field(default_factory=list)
    messages: list[MessageRecord] = Field(default_factory=list)
    events: list[RunEventRecord] = Field(default_factory=list)
