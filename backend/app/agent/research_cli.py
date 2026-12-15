"""L5 验收：跑一个真实研究问题，端到端产出带引用的结构化报告。

运行：
    python -m app.agent.research_cli "比较 LangGraph、CrewAI、AutoGen 的差异"
    python -m app.agent.research_cli "..." --output-form chart --depth brief
    python -m app.agent.research_cli --mermaid
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

from app.agent.models import Evidence, Plan, ResearchTask, VerificationResult
from app.agent.research_graph import (
    ResearchHooks,
    build_research_graph,
    initial_research_state,
    research_mermaid,
)
from app.config import get_settings
from app.services.llm import LLMClient, LLMConfig


class ConsoleHooks(ResearchHooks):
    """把流水线过程打到控制台（L6 会换成事件流）。"""

    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.evidence_count = 0

    def _t(self) -> str:
        return f"{time.perf_counter() - self.started:6.1f}s"

    async def on_plan(self, plan: Plan) -> None:
        print(f"\n[{self._t()}] 📋 PLAN  {plan.objective}")
        print(f"          理由：{plan.rationale}")
        for t in plan.tasks:
            print(f"          · {t.id} {t.question}  → {t.suggested_tools}")

    async def on_phase(self, phase: str, **kwargs: Any) -> None:
        extra = f" ({kwargs.get('total')} 个待办)" if kwargs.get("total") else ""
        print(f"\n[{self._t()}] ▶ 阶段：{phase}{extra}")

    async def on_task_started(self, task: ResearchTask, **kwargs: Any) -> None:
        print(f"[{self._t()}]   ⟳ {task.id} {task.question[:60]}")

    async def on_task_finished(self, task: ResearchTask, **kwargs: Any) -> None:
        n = kwargs.get("evidence_count", 0)
        print(f"[{self._t()}]   {'✓' if task.status == 'done' else '✗'} {task.id} "
              f"status={task.status} +{n} 条证据")

    async def on_evidence(self, evidence: Evidence) -> None:
        self.evidence_count += 1

    async def on_tool_call(self, payload: dict[str, Any]) -> None:
        mark = "✓" if payload["ok"] else "✗"
        print(f"[{self._t()}]     {mark} {payload['name']} {payload['latency_ms']}ms"
              + (f" — {payload['error']}" if not payload["ok"] else ""))

    async def on_verification(
        self, result: VerificationResult, **kwargs: Any
    ) -> None:
        print(f"\n[{self._t()}] 🔍 VERIFY round={kwargs.get('round_index')} "
              f"sufficient={result.sufficient} confidence={result.confidence:.2f}")
        print(f"          理由：{result.reason}")
        if result.missing:
            print(f"          缺口：{result.missing}")
        if result.conflicts:
            print(f"          ⚡ 冲突：{result.conflicts}")
        if result.follow_up_questions:
            print(f"          追问：{result.follow_up_questions}")

    async def on_report(self, report: Any) -> None:
        print(f"\n[{self._t()}] 📝 REPORT  {report.title} "
              f"({len(report.blocks)} 块, {len(report.tables())} 表, {len(report.charts())} 图)")


async def run(question: str, args: argparse.Namespace) -> int:
    client = LLMClient(LLMConfig.from_env())
    hooks = ConsoleHooks()
    graph = build_research_graph(
        client, max_rounds=args.max_rounds, hooks=hooks
    )
    state = initial_research_state(
        question,
        output_form=args.output_form,
        depth=args.depth,
        compare_axes=args.axes.split(",") if args.axes else [],
        max_rounds=args.max_rounds,
    )

    started = time.perf_counter()
    final = await graph.ainvoke(state)
    elapsed = time.perf_counter() - started

    report = final.get("report")
    evidence = final.get("evidence") or []
    verification_history = final.get("verification_history") or []

    print("\n" + "=" * 70)
    print("结果摘要")
    print("=" * 70)
    print(f"耗时        : {elapsed:.1f}s")
    print(f"证据数      : {len(evidence)}")
    print(f"验证轮数    : {len(verification_history)}")
    print(f"回环触发    : {'是' if len(verification_history) > 1 else '否'}")
    print(f"stop_reason : {final.get('stop_reason')}")

    if report is None:
        print("❌ 未产出报告")
        return 1

    print(f"报告块      : {len(report.blocks)}")
    print(f"表格        : {len(report.tables())}")
    print(f"图表        : {len(report.charts())}")
    print(f"章节        : {report.headings()}")
    print(f"缺失章节    : {report.missing_sections() or '无'}")
    dangling = report.validate_citations({e.id for e in evidence})
    print(f"悬空引用    : {dangling or '无'}")

    md = report.to_markdown()
    out_path = Path(get_settings().data_dir) / "report_preview.md"
    out_path.write_text(md, encoding="utf-8")
    print(f"\nMarkdown 已写入：{out_path}")

    if args.print_report:
        print("\n" + "=" * 70)
        print(md)

    ok = not report.missing_sections() and not dangling
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    p = argparse.ArgumentParser(prog="app.agent.research_cli", description="Deep Research 流水线")
    p.add_argument("question", nargs="?", default="比较 LangGraph、CrewAI、AutoGen 在功能、生态、学习成本与适用场景上的差异")
    p.add_argument("--output-form", default="table", choices=["table", "chart", "narrative"])
    p.add_argument("--depth", default="standard", choices=["brief", "standard", "deep"])
    p.add_argument("--axes", default="", help="对比维度，逗号分隔")
    p.add_argument("--max-rounds", type=int, default=3)
    p.add_argument("--print-report", action="store_true")
    p.add_argument("--mermaid", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    if args.mermaid:
        print(research_mermaid())
        return 0

    return asyncio.run(run(args.question, args))


if __name__ == "__main__":
    raise SystemExit(main())
