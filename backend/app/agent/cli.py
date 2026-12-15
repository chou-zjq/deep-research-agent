"""L6 验收 CLI：事件流打印器 + 澄清/插话/中断演示（先不做前端）。

运行：
    python -m app.agent.cli run "比较 LangGraph、CrewAI、AutoGen"
    python -m app.agent.cli demo-clarify     # 澄清卡 → 按推荐开始 → 报告出现表格
    python -m app.agent.cli demo-chart       # output_form=图表为主 → 报告出现 Chart
    python -m app.agent.cli demo-skip        # 明确问题 → 0 问直接进 Planner
    python -m app.agent.cli demo-steer       # 运行中插话 → plan_updated
    python -m app.agent.cli demo-interrupt   # 中断 → paused → 可继续
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Any

from app.agent.clarify import build_default_clarification
from app.agent.events import Event, bus
from app.agent.runtime_manager import manager
from app.services.llm import LLMClient, LLMConfig

ICONS = {
    "run_started": "🚀",
    "clarification_asked": "❓",
    "clarification_answered": "✅",
    "clarification_timeout": "⏰",
    "plan_created": "📋",
    "plan_updated": "🔁",
    "task_started": "⟳",
    "task_finished": "✔",
    "tool_call": "🔧",
    "tool_result": "📥",
    "evidence_added": "📄",
    "verification": "🔍",
    "memory_updated": "🧠",
    "artifact_updated": "📦",
    "interrupt_received": "⛔",
    "steer_applied": "💬",
    "report_delta": "✍",
    "token_usage": "🔢",
    "run_finished": "🏁",
    "error": "❌",
}


def print_event(event: Event) -> None:
    icon = ICONS.get(event.type, "·")
    head = f"{icon} [{event.seq:03d}] {event.type:<22} node={event.node or '-':<10} status={event.status or '-'}"
    if event.duration_ms is not None:
        head += f" {event.duration_ms}ms"
    print(head)
    payload = event.payload
    if event.type == "clarification_asked":
        c = payload["clarification"]
        print(f"      问了 {len(c['questions'])} 个问题：")
        for q in c["questions"]:
            opts = " / ".join(
                f"{o['label']}{'★' if o['recommended'] else ''}" for o in q["options"]
            )
            print(f"        · {q['title']}  [{q['type']}]  {opts}  默认={q['default']}")
    elif event.type == "plan_created":
        plan = payload["plan"]
        print(f"      目标：{plan['objective']}")
        for t in plan["tasks"]:
            print(f"        · {t['id']} {t['question'][:70]}")
    elif event.type == "verification":
        print(f"      sufficient={payload['sufficient']} conf={payload['confidence']:.2f} "
              f"round={payload.get('round')}")
        if payload.get("conflicts"):
            print(f"      ⚡ 冲突：{payload['conflicts'][:1]}")
    elif event.type == "tool_call":
        print(f"      {payload['tool']} ok={payload['ok']} {payload.get('error') or ''}")
    elif event.type == "evidence_added":
        e = payload["evidence"]
        print(f"      [{e['id']}] {e['title'][:60]} ({e['domain']})")
    elif event.type == "run_finished":
        print(f"      status={payload['status']} duration={payload.get('duration_ms')}ms "
              f"evidence={payload.get('evidence_count')}")
    elif event.type == "error":
        print(f"      {payload.get('message')}")
    elif event.type == "steer_applied":
        print(f"      {payload.get('note') or payload.get('message', {}).get('content', '')}")


async def stream_until_finished(run_id: str, *, timeout: float = 600.0) -> list[Event]:
    """消费事件直到 run_finished，打印并返回全部事件。"""
    seen: list[Event] = []
    deadline = asyncio.get_running_loop().time() + timeout
    async for event in bus.stream(run_id):
        if event is None:
            continue
        seen.append(event)
        print_event(event)
        if event.type == "run_finished":
            break
        if asyncio.get_running_loop().time() > deadline:
            print("⚠ 事件流超时")
            break
    return seen


def check_report(record: Any, *, expect_table: bool = False, expect_chart: bool = False) -> bool:
    report = record.report
    if report is None:
        print("❌ 没有产出报告")
        return False
    tables = len(report.tables())
    charts = len(report.charts())
    missing = report.missing_sections()
    dangling = report.validate_citations({e.id for e in record.evidence})
    print("\n" + "=" * 66)
    print("报告检查")
    print("=" * 66)
    print(f"  块数 {len(report.blocks)} | 表格 {tables} | 图表 {charts}")
    print(f"  缺失章节 {missing or '无'} | 悬空引用 {dangling or '无'}")
    ok = not missing and not dangling
    if expect_table and tables < 1:
        print("  ❌ 期望至少 1 张表格")
        ok = False
    if expect_chart and charts < 1:
        print("  ❌ 期望至少 1 张图表")
        ok = False
    print("  " + ("✅ 通过" if ok else "❌ 未通过"))
    return ok


# --------------------------------------------------------------------------
# 演示场景
# --------------------------------------------------------------------------


async def demo_clarify(question: str) -> int:
    print("=" * 66)
    print("演示 1：澄清卡 → 按推荐开始（0 打字）")
    print("=" * 66)
    record = manager.create(question)
    await manager.start(record.run_id, skip_clarify=False, force_clarify=True)

    # 等到澄清卡出现
    for _ in range(300):
        if record.clarification is not None:
            break
        await asyncio.sleep(0.1)

    c = record.clarification
    if c is None or not c.questions:
        print("❌ 没有生成澄清卡")
        return 1

    print(f"\n澄清卡：{len(c.questions)} 个问题")
    print(f"  预期收益：回答更快更准 · 约 10 秒")
    defaults = c.defaults_as_answers()
    print(f"  「按推荐开始」= {json.dumps(defaults, ensure_ascii=False)}")

    from app.agent.clarify import summarize_answers

    print(f"  回显摘要：{summarize_answers(c, defaults)}")

    await manager.submit_clarification(record.run_id, defaults)
    events = await stream_until_finished(record.run_id)
    ok = check_report(record, expect_table=True)

    # 验证答案真的影响了下游
    print(f"  下游 settings = {record.settings}")
    if record.settings.get("output_form") != "table":
        print("  ❌ output_form 没有传递到下游")
        ok = False
    return 0 if ok else 1


async def demo_chart(question: str) -> int:
    print("=" * 66)
    print("演示 2：output_form=图表为主 → 报告必须出现 Chart")
    print("=" * 66)
    record = manager.create(question)
    await manager.start(record.run_id, skip_clarify=False, force_clarify=True)
    for _ in range(300):
        if record.clarification is not None:
            break
        await asyncio.sleep(0.1)

    c = record.clarification
    assert c is not None
    answers = c.defaults_as_answers()
    # 把 output_form 改成 chart
    for q in c.questions:
        if q.dimension == "output_form":
            chart_opt = next((o.id for o in q.options if o.id == "chart"), None)
            if chart_opt:
                answers[q.id] = [chart_opt]
    print(f"  改成：{json.dumps(answers, ensure_ascii=False)}")
    await manager.submit_clarification(record.run_id, answers)
    await stream_until_finished(record.run_id)
    ok = check_report(record, expect_chart=True)
    print(f"  下游 settings = {record.settings}")
    return 0 if ok else 1


async def demo_skip(question: str) -> int:
    print("=" * 66)
    print("演示 3：问题已足够明确 → 0 问直接进 Planner")
    print("=" * 66)
    record = manager.create(question)
    await manager.start(record.run_id, skip_clarify=False, force_clarify=False)
    events = await stream_until_finished(record.run_id)

    asked = [e for e in events if e.type == "clarification_asked"]
    print(f"\n  澄清事件数：{len(asked)}（期望 0）")
    ok = len(asked) == 0 and record.report is not None
    print("  " + ("✅ 通过" if ok else "❌ 未通过"))
    return 0 if ok else 1


async def demo_steer(question: str) -> int:
    print("=" * 66)
    print("演示 4：运行中软插话 → 进入记忆 + 计划可更新")
    print("=" * 66)
    record = manager.create(question)
    await manager.start(record.run_id, skip_clarify=True)

    # 等第一个任务开始再插话，模拟真实时机
    for _ in range(200):
        if record.status == "researching":
            break
        await asyncio.sleep(0.1)

    res = await manager.steer(
        record.run_id, "只要 2025 年后的信息", client_msg_id="msg_1"
    )
    print(f"\n  插话结果：{res['accepted']} / {res.get('note', '已收到，将在下一步生效')}")

    # 幂等验证
    dup = await manager.steer(record.run_id, "只要 2025 年后的信息", client_msg_id="msg_1")
    print(f"  重复同一 client_msg_id：accepted={dup['accepted']} reason={dup.get('reason')}")

    await stream_until_finished(record.run_id)
    in_memory = any("2025" in c for c in record.memory.constraints)
    print(f"\n  插话已写入工作记忆：{in_memory}")
    print(f"  记忆：{record.memory.summary_line()}")
    return 0 if (res["accepted"] and not dup["accepted"] and in_memory) else 1


async def demo_interrupt(question: str) -> int:
    print("=" * 66)
    print("演示 5：硬中断 → paused → 可继续")
    print("=" * 66)
    record = manager.create(question)
    await manager.start(record.run_id, skip_clarify=True)

    for _ in range(300):
        if record.status == "researching" and record.evidence:
            break
        await asyncio.sleep(0.1)

    print(f"\n  中断前：status={record.status} evidence={len(record.evidence)}")
    result = await manager.interrupt(record.run_id)
    print(f"  中断结果：{result}")

    events = bus.history(record.run_id)
    has_interrupt = any(e.type == "interrupt_received" for e in events)
    print(f"  产生 interrupt_received 事件：{has_interrupt}")
    print(f"  中断后 status={record.status}（期望 paused）")
    print(f"  保留证据 {len(record.evidence)} 条")
    print(f"  已完成任务：{[t.id for t in (record.plan.tasks if record.plan else []) if t.status == 'done']}")

    # seq 连续性检查
    seqs = [e.seq for e in events]
    contiguous = seqs == list(range(1, len(seqs) + 1))
    print(f"  事件 seq 连续无洞：{contiguous}（{len(seqs)} 个事件）")

    ok = record.status == "paused" and has_interrupt and contiguous
    print("  " + ("✅ 通过" if ok else "❌ 未通过"))
    return 0 if ok else 1


async def cmd_run(question: str, *, skip_clarify: bool) -> int:
    record = manager.create(question)
    await manager.start(record.run_id, skip_clarify=skip_clarify)
    await stream_until_finished(record.run_id)
    return 0 if check_report(record) else 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    p = argparse.ArgumentParser(prog="app.agent.cli", description="L6 交互内核演示")
    p.add_argument(
        "command",
        choices=["run", "demo-clarify", "demo-chart", "demo-skip", "demo-steer", "demo-interrupt"],
        nargs="?",
        default="run",
    )
    p.add_argument("question", nargs="?", default="比较 LangGraph、CrewAI、AutoGen 在功能、生态、学习成本与适用场景上的差异")
    p.add_argument("--skip-clarify", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    q = args.question
    if args.command == "demo-clarify":
        return asyncio.run(demo_clarify(q))
    if args.command == "demo-chart":
        return asyncio.run(demo_chart(q))
    if args.command == "demo-skip":
        return asyncio.run(demo_skip("LangGraph 是什么？它和 LangChain 的关系是什么？"))
    if args.command == "demo-steer":
        return asyncio.run(demo_steer(q))
    if args.command == "demo-interrupt":
        return asyncio.run(demo_interrupt(q))
    return asyncio.run(cmd_run(q, skip_clarify=args.skip_clarify))


if __name__ == "__main__":
    raise SystemExit(main())
