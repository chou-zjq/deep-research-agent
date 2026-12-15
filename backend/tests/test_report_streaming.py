"""报告摘要草稿的流式（report_delta）测试。

设计取舍的回归保护：草稿只走 ``stream_text``，正式报告仍由
``complete_structured`` 一次生成 —— 草稿失败绝不能影响报告。
"""

from __future__ import annotations

from typing import Any

from app.agent.models import Evidence, Plan, VerificationResult
from app.agent.reporter import write_report
from app.services.llm import LLMError


def _plan() -> Plan:
    return Plan.model_validate(
        {
            "objective": "解释 SQLite WAL",
            "rationale": "直接查官方文档",
            "tasks": [
                {
                    "id": "T1",
                    "question": "SQLite WAL 是什么",
                    "purpose": "定义",
                    "suggested_tools": ["search_web"],
                    "depends_on": [],
                }
            ],
        }
    )


def _evidence() -> list[Evidence]:
    return [
        Evidence(
            id="S1",
            title="SQLite WAL",
            url="https://sqlite.org/wal.html",
            domain="sqlite.org",
            content="WAL 即 write-ahead logging，预写日志。" * 20,
            snippet="WAL 即预写日志",
            source_type="webpage",
            relevance=0.95,
        )
    ]


def _report_payload() -> dict[str, Any]:
    return {
        "title": "SQLite WAL 说明",
        "blocks": [
            {"type": "heading", "level": 2, "text": "Executive Summary"},
            {"type": "paragraph", "text": "WAL 是预写日志机制[S1]。", "source_refs": ["S1"]},
            {"type": "heading", "level": 2, "text": "Research Method"},
            {"type": "paragraph", "text": "读取官方文档[S1]。", "source_refs": ["S1"]},
            {"type": "heading", "level": 2, "text": "Main Findings"},
            {"type": "paragraph", "text": "写入先落日志再回写页[S1]。", "source_refs": ["S1"]},
            {"type": "heading", "level": 2, "text": "Comparison"},
            {
                "type": "table",
                "columns": ["模式", "写入方式"],
                "rows": [["WAL", "追加日志"]],
                "source_refs": ["S1"],
            },
            {"type": "heading", "level": 2, "text": "Conclusion"},
            {"type": "paragraph", "text": "适合读多写少场景[S1]。", "source_refs": ["S1"]},
            {"type": "heading", "level": 2, "text": "Sources"},
            {"type": "citation_group", "source_ids": ["S1"]},
        ],
    }


class _StreamingLLM:
    """既能流式吐草稿，也能结构化出报告。"""

    def __init__(self, *, fail_stream: bool = False) -> None:
        self.fail_stream = fail_stream
        self.stream_calls = 0
        self.structured_calls = 0

    async def stream_text(self, messages, **kwargs):  # noqa: ANN001, ANN003
        self.stream_calls += 1
        if self.fail_stream:
            raise LLMError("流式中断", code="read_timeout")
        for chunk in ["SQLite 的 WAL 是", "预写日志机制，", "写入先追加到日志再回写页。"]:
            yield chunk

    async def complete_structured(self, messages, schema, **kwargs):  # noqa: ANN001, ANN003
        self.structured_calls += 1
        return _report_payload()


class _NoStreamLLM(_StreamingLLM):
    """没有 stream_text 的客户端（应退化为「不流式」而不是报错）。"""

    stream_text = None  # type: ignore[assignment]


async def test_draft_is_streamed_and_report_still_generated() -> None:
    client = _StreamingLLM()
    chunks: list[str] = []

    async def on_delta(text: str) -> None:
        chunks.append(text)

    report = await write_report(
        question="SQLite 的 WAL 模式是什么",
        plan=_plan(),
        evidence=_evidence(),
        verification=VerificationResult(sufficient=True, confidence=0.9),
        client=client,  # type: ignore[arg-type]
        on_delta=on_delta,
    )

    assert "".join(chunks).startswith("SQLite 的 WAL 是")
    assert client.stream_calls == 1
    assert client.structured_calls == 1, "正式报告必须仍然只生成一次"
    assert len(report.blocks) >= 8
    assert report.missing_sections() == []


async def test_stream_failure_does_not_break_report() -> None:
    client = _StreamingLLM(fail_stream=True)
    chunks: list[str] = []

    async def on_delta(text: str) -> None:
        chunks.append(text)

    report = await write_report(
        question="SQLite 的 WAL 模式是什么",
        plan=_plan(),
        evidence=_evidence(),
        verification=VerificationResult(sufficient=True, confidence=0.9),
        client=client,  # type: ignore[arg-type]
        on_delta=on_delta,
    )

    assert chunks == []
    assert len(report.blocks) >= 8, "草稿失败不能拖累正式报告"


async def test_client_without_stream_support_is_fine() -> None:
    client = _NoStreamLLM()

    async def on_delta(text: str) -> None:  # pragma: no cover - 不该被调用
        raise AssertionError("没有 stream_text 时不应调用 on_delta")

    report = await write_report(
        question="SQLite 的 WAL 模式是什么",
        plan=_plan(),
        evidence=_evidence(),
        verification=VerificationResult(sufficient=True, confidence=0.9),
        client=client,  # type: ignore[arg-type]
        on_delta=on_delta,
    )
    assert len(report.blocks) >= 8
