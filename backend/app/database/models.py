"""SQLAlchemy 模型（§11 表结构）。

约定：
- ``sources`` 独立成表（按 url 去重、被报告反复引用）
- 其他产物统一进 ``artifacts``，侧边栏新增视图不需要加表
- ``runs.model_snapshot_json`` 是评测可比性的前提
- ``settings`` 存 api_key 明文（本地单机），但任何读接口/日志/事件都走掩码
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Base(DeclarativeBase):
    pass


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    created_at: Mapped[str] = mapped_column(String(40), default=_now)
    updated_at: Mapped[str] = mapped_column(String(40), default=_now)
    interrupted_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    model_snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    # 额外：便于前端会话列表直接展示
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    parent_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    @property
    def model_snapshot(self) -> dict[str, Any]:
        try:
            return json.loads(self.model_snapshot_json or "{}")
        except json.JSONDecodeError:
            return {}

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "question": self.question,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "interrupted_at": self.interrupted_at,
            "total_tokens": self.total_tokens,
            "duration_ms": self.duration_ms,
            "model": self.model_snapshot,
            "error": self.error,
            "parent_run_id": self.parent_run_id,
        }


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("client_msg_id", name="uq_messages_client_msg_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("runs.id"), index=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, default="")
    client_msg_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=_now)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "role": self.role,
            "content": self.content,
            "client_msg_id": self.client_msg_id,
            "created_at": self.created_at,
        }


class ClarificationRow(Base):
    __tablename__ = "clarifications"
    __table_args__ = (UniqueConstraint("client_msg_id", name="uq_clarifications_client_msg_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("runs.id"), index=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    answer_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    answered_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    client_msg_id: Mapped[str | None] = mapped_column(String(80), nullable=True)


class EventRow(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_events_run_seq"),
        Index("ix_events_run_seq", "run_id", "seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("runs.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    node: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    ts: Mapped[str] = mapped_column(String(40), default=_now)

    def as_dict(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.payload_json or "{}")
        except json.JSONDecodeError:
            payload = {}
        return {
            "seq": self.seq,
            "run_id": self.run_id,
            "ts": self.ts,
            "type": self.type,
            "node": self.node,
            "status": self.status,
            "duration_ms": payload.pop("__duration_ms__", None),
            "payload": payload,
        }


class MemoryItemRow(Base):
    __tablename__ = "memory_items"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("runs.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    pinned: Mapped[int] = mapped_column(Integer, default=0)
    importance: Mapped[float] = mapped_column(Float, default=0.5)
    updated_at: Mapped[str] = mapped_column(String(40), default=_now)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "kind": self.kind,
            "content": self.content,
            "pinned": bool(self.pinned),
            "importance": self.importance,
            "updated_at": self.updated_at,
        }


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (
        UniqueConstraint("run_id", "url_fingerprint", name="uq_sources_run_fp"),
        Index("ix_sources_run", "run_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("runs.id"), index=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    url_fingerprint: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(Text, default="")
    domain: Mapped[str] = mapped_column(String(120), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    source_type: Mapped[str] = mapped_column(String(24), default="webpage")
    relevance: Mapped[float] = mapped_column(Float, default=0.0)
    retrieved_at: Mapped[str] = mapped_column(String(40), default=_now)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id.split(":", 1)[-1] if ":" in self.id else self.id,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "url": self.url,
            "title": self.title,
            "domain": self.domain,
            "snippet": self.snippet,
            "source_type": self.source_type,
            "relevance": self.relevance,
            "retrieved_at": self.retrieved_at,
        }


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("run_id", "kind", "version", name="uq_artifacts_run_kind_ver"),
        Index("ix_artifacts_run_kind", "run_id", "kind"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("runs.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)  # plan|report|trace|evidence
    version: Mapped[int] = mapped_column(Integer, default=1)
    content_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[str] = mapped_column(String(40), default=_now)

    def content(self) -> dict[str, Any]:
        try:
            return json.loads(self.content_json or "{}")
        except json.JSONDecodeError:
            return {}

    def as_dict(self, *, with_content: bool = True) -> dict[str, Any]:
        out = {
            "id": self.id,
            "run_id": self.run_id,
            "kind": self.kind,
            "version": self.version,
            "created_at": self.created_at,
        }
        if with_content:
            out["content"] = self.content()
        return out


class Trace(Base):
    __tablename__ = "traces"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("runs.id"), index=True)
    node: Mapped[str] = mapped_column(String(32), nullable=False)
    input_digest: Mapped[str] = mapped_column(Text, default="")
    output_digest: Mapped[str] = mapped_column(Text, default="")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    ts: Mapped[str] = mapped_column(String(40), default=_now)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "node": self.node,
            "input_digest": self.input_digest,
            "output_digest": self.output_digest,
            "latency_ms": self.latency_ms,
            "tokens": self.tokens,
            "ts": self.ts,
        }


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[str] = mapped_column(String(40), default=_now)

    def value(self) -> Any:
        try:
            return json.loads(self.value_json or "null")
        except json.JSONDecodeError:
            return None
