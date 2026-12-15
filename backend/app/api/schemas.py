"""Pydantic 请求/响应模型（API 契约）。

与 §4.2.3 / §4.9.3 的字段名严格一致 —— 前端按这些字段渲染，改名即破坏契约。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------


class CreateRunRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)
    skip_clarify: bool = False
    # 强制出澄清卡（忽略 LLM 的「问题已足够明确」判断）。
    # 用途：演示 / 验收「0 打字完成决策」流程时，需要稳定复现澄清卡。
    force_clarify: bool = False
    # 可选：直接带上澄清答案（前端「按推荐开始」时可以一步到位）
    clarification_answers: dict[str, list[str]] | None = None
    parent_run_id: str | None = None


class RunSummary(BaseModel):
    id: str
    question: str
    status: str
    created_at: str
    updated_at: str
    total_tokens: int
    duration_ms: int
    model: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    parent_run_id: str | None = None


class RunDetail(RunSummary):
    clarification: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    evidence_count: int = 0
    report_version: int | None = None
    memory: list[dict[str, Any]] = Field(default_factory=list)


# --------------------------------------------------------------------------
# Messages / Steering
# --------------------------------------------------------------------------


class PostMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=4000)
    client_msg_id: str = Field(..., min_length=1, max_length=80)


class PostMessageResponse(BaseModel):
    accepted: bool
    applied: bool
    kind: Literal["steer", "interrupt", "duplicate", "ignored"] = "steer"
    note: str = ""
    message_id: str | None = None


# --------------------------------------------------------------------------
# Clarification
# --------------------------------------------------------------------------


class SubmitClarificationRequest(BaseModel):
    answers: dict[str, list[str]]
    client_msg_id: str = Field(..., min_length=1, max_length=80)


class SubmitClarificationResponse(BaseModel):
    accepted: bool
    summary: str = ""
    settings: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------
# Interrupt / Resume
# --------------------------------------------------------------------------


class InterruptResponse(BaseModel):
    interrupted: bool
    status: str
    evidence_count: int = 0
    completed_tasks: list[str] = Field(default_factory=list)


class ResumeRequest(BaseModel):
    # 留空 = 从 checkpoint 继续；填了 = 带新目标重新规划
    new_goal: str | None = None


# --------------------------------------------------------------------------
# Settings（模型盒子）
# --------------------------------------------------------------------------


class ModelFlags(BaseModel):
    supports_tool_calling: bool = True
    supports_json_schema: bool = True
    is_reasoning: bool = False


class ModelEntryRequest(BaseModel):
    id: str = "primary"
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    # 传空字符串 = 不修改已保存的 key
    api_key: str | None = None
    temperature: float | None = Field(None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(None, ge=16, le=200_000)
    flags: ModelFlags | None = None
    is_default: bool | None = None


class ModelEntryResponse(BaseModel):
    id: str
    provider: str
    label: str | None = None
    base_url: str
    model: str
    temperature: float
    max_tokens: int
    flags: dict[str, Any] = Field(default_factory=dict)
    api_key_mask: str = ""
    has_api_key: bool = False
    is_default: bool = False


class TestModelRequest(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None


class TestModelResponse(BaseModel):
    ok: bool
    latency_ms: int
    model_echo: str | None = None
    error: str | None = None
    error_code: str | None = None


# --------------------------------------------------------------------------
# Artifacts
# --------------------------------------------------------------------------


class ArtifactSummary(BaseModel):
    id: str
    run_id: str
    kind: str
    version: int
    created_at: str


class ReportResponse(BaseModel):
    run_id: str
    version: int
    title: str
    blocks: list[dict[str, Any]]
    markdown: str
    # 置信度徽章用的元信息（旧报告没有这两个字段，保持可选）
    verification: dict[str, Any] | None = None
    stats: dict[str, Any] | None = None
