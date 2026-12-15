"""研究流水线的领域模型（L5）。

Evidence 是「证据优先」原则的载体：任何结论都必须绑定 source_id。
Task 是 Planner 的产物，Researcher 逐条消费。
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

TaskStatus = Literal["pending", "running", "done", "failed", "skipped"]
SourceType = Literal["webpage", "search_result", "github", "manual"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Evidence(BaseModel):
    """一条证据 = 一个可引用的来源。"""

    id: str  # S1, S2, ... 报告里用 [S1] 引用
    title: str
    url: str
    domain: str = ""
    content: str = ""
    source_type: SourceType = "webpage"
    retrieved_at: str = Field(default_factory=_now)
    task_id: str | None = None
    snippet: str = ""
    relevance: float = 0.0  # 0-1，Researcher 自评，用于排序与淘汰

    def to_citation(self, max_chars: int = 600) -> str:
        body = self.content or self.snippet
        if len(body) > max_chars:
            body = body[:max_chars] + "…"
        return f"[{self.id}] {self.title}\nURL: {self.url}\n{body}"

    def as_source_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "url": self.url,
            "domain": self.domain,
            "source_type": self.source_type,
            "retrieved_at": self.retrieved_at,
            "task_id": self.task_id,
            "snippet": self.snippet or (self.content or "")[:300],
            # relevance 必须带上：漏了它，sources 表里全是 0，
            # 排序、筛选、UI 展示都失去依据（实测踩过）
            "relevance": self.relevance,
        }


class ResearchTask(BaseModel):
    """Planner 产出的一个可执行子任务。"""

    id: str
    question: str = Field(..., min_length=4, max_length=300)
    purpose: str = Field("", max_length=200, description="这个子任务为了回答什么")
    suggested_tools: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    status: TaskStatus = "pending"
    attempts: int = 0
    evidence_ids: list[str] = Field(default_factory=list)
    error: str | None = None

    @field_validator("suggested_tools")
    @classmethod
    def _known_tools_only(cls, v: list[str]) -> list[str]:
        allowed = {
            "search_web",
            "fetch_webpage",
            "search_github",
            "github_releases",
            "github_file",
            "calculate",
        }
        return [t for t in v if t in allowed]


class Plan(BaseModel):
    """Planner 的整体计划。"""

    objective: str
    tasks: list[ResearchTask] = Field(..., min_length=1, max_length=8)
    rationale: str = ""

    def task_map(self) -> dict[str, ResearchTask]:
        return {t.id: t for t in self.tasks}

    def pending_tasks(self) -> list[ResearchTask]:
        return [t for t in self.tasks if t.status == "pending"]

    def all_done(self) -> bool:
        return all(t.status in {"done", "failed", "skipped"} for t in self.tasks)


class VerificationResult(BaseModel):
    """Verifier 的判断。"""

    sufficient: bool
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    missing: list[str] = Field(default_factory=list, description="还缺什么")
    conflicts: list[str] = Field(default_factory=list, description="冲突点")
    follow_up_questions: list[str] = Field(
        default_factory=list, description="建议追加的研究问题（驱动回环）"
    )
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump()


def make_evidence_id(existing: set[str]) -> str:
    """生成 S1/S2/... 形式的稳定短 id。"""
    n = len(existing) + 1
    while f"S{n}" in existing:
        n += 1
    return f"S{n}"


def url_fingerprint(url: str) -> str:
    """用于 sources 表按 URL 去重（去协议、去 www、去尾斜杠、去锚点）。"""
    u = (url or "").strip().lower()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    u = u.split("#")[0].rstrip("/")
    return hashlib.sha1(u.encode("utf-8")).hexdigest()[:16]


def domain_of(url: str) -> str:
    from urllib.parse import urlparse

    try:
        host = urlparse(url).netloc.lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host
