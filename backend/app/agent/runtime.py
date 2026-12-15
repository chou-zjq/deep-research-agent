"""L4 运行时：带 SqliteSaver checkpoint 的单 Agent 执行 + 断点续跑演示。

运行：
    python -m app.agent.runtime "帮我算一下 (23*47+108)/3"     # 正常跑
    python -m app.agent.runtime --demo-resume                  # 演示「重启后继续」
    python -m app.agent.runtime --mermaid                      # 打印图
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.agent.graph import build_graph, initial_state, mermaid
from app.config import get_settings
from app.services.llm import LLMClient, LLMConfig

logger = logging.getLogger(__name__)


def checkpoint_path() -> Path:
    """checkpoint 与业务库分开存：一个是 LangGraph 的，一个是我们自己的表。"""
    d = get_settings().data_dir
    return d / "checkpoints.sqlite"


async def run_agent(
    question: str,
    *,
    thread_id: str | None = None,
    max_steps: int = 8,
    verbose: bool = True,
) -> dict[str, Any]:
    """跑一次单 Agent，返回 {thread_id, final_answer, steps, stop_reason}。"""
    thread_id = thread_id or f"t_{uuid.uuid4().hex[:12]}"
    client = LLMClient(LLMConfig.from_env())

    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_path())) as saver:
        graph = build_graph(client, max_steps=max_steps, checkpointer=saver)
        config = {"configurable": {"thread_id": thread_id}}

        state = await graph.ainvoke(initial_state(question), config)

        if verbose:
            _print_trace(state)

        return {
            "thread_id": thread_id,
            "final_answer": state.get("final_answer") or "",
            "stop_reason": state.get("stop_reason") or "unknown",
            "steps": state.get("step", 0),
            "total_tokens": state.get("total_tokens", 0),
        }


async def demo_resume() -> None:
    """演示 L4 的核心验收：进程重启后从 checkpoint 继续。

    做法：
      1. 第一次运行在 ``tools`` 节点前 interrupt —— 图停在「刚决定要调工具」处，
         状态（含 tool_calls）已落盘
      2. 关闭连接（模拟进程退出）
      3. 重新打开 saver，用同一个 thread_id 传 ``None`` 继续跑到结束
    """
    thread_id = f"resume_{uuid.uuid4().hex[:8]}"
    client = LLMClient(LLMConfig.from_env())
    config = {"configurable": {"thread_id": thread_id}}

    print("=" * 66)
    print(f"阶段 1：在 tools 节点前中断（thread_id={thread_id}）")
    print("=" * 66)
    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_path())) as saver:
        graph = build_graph(client, checkpointer=saver, interrupt_before=["tools"])
        state = await graph.ainvoke(
            initial_state("帮我算一下 (23*47+108)/3，然后告诉我结果"), config
        )
        print(f"  停在 stop_reason={state.get('stop_reason')!r}, step={state.get('step')}")
        print(f"  messages 条数={len(state.get('messages') or [])}")
        snapshot = await graph.aget_state(config)
        print(f"  next 节点={snapshot.next}  ← 说明确实挂起在 tools 之前")
        pending = snapshot.values.get("messages") or []
        print(f"  待执行的 tool_calls={[tc['function']['name'] for tc in (pending[-1].get('tool_calls') or [])]}")
        assert snapshot.next == ("tools",), "应停在 tools 之前"

    print("\n" + "=" * 66)
    print("阶段 2：连接已关闭（等价于进程退出），重新打开并从 checkpoint 继续")
    print("=" * 66)
    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_path())) as saver:
        # 这次不再 interrupt，用同一个 thread_id 直接续跑
        graph2 = build_graph(client, max_steps=8, checkpointer=saver)
        snapshot2 = await graph2.aget_state(config)
        print(f"  从磁盘读回：{len(snapshot2.values.get('messages') or [])} 条消息, "
              f"step={snapshot2.values.get('step')}, next={snapshot2.next}")
        assert snapshot2.next == ("tools",), "重启后应仍停在 tools 之前"

        resumed = await graph2.ainvoke(None, config)
        print(f"  继续跑完：stop_reason={resumed.get('stop_reason')!r}, "
              f"step={resumed.get('step')}")
        answer = (resumed.get("final_answer") or "").strip()
        print(f"  最终答案：{answer[:120]}")
        assert resumed.get("stop_reason") == "final_answer", "续跑应正常收敛"
        assert answer, "续跑后应有最终答案"

    print("\n✅ checkpoint 持久化与续跑验证通过")


def _print_trace(state: dict[str, Any]) -> None:
    msgs = state.get("messages") or []
    for i, m in enumerate(msgs):
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            names = [tc["function"]["name"] for tc in m["tool_calls"]]
            print(f"  [{i}] assistant → tool_calls {names}")
        elif role == "tool":
            body = (m.get("content") or "").replace("\n", " ")[:90]
            print(f"  [{i}] tool({m.get('name')}) → {body}")
        elif role == "assistant":
            body = (m.get("content") or "").replace("\n", " ")[:90]
            print(f"  [{i}] assistant → {body}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(prog="app.agent.runtime", description="LangGraph 单 Agent")
    parser.add_argument("question", nargs="?", default="帮我算一下 (23*47 + 108) / 3 等于多少")
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--demo-resume", action="store_true", help="演示 checkpoint 断点续跑")
    parser.add_argument("--mermaid", action="store_true", help="打印 mermaid 图源码")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    if args.mermaid:
        print(mermaid())
        return 0

    if args.demo_resume:
        asyncio.run(demo_resume())
        return 0

    result = asyncio.run(run_agent(args.question, max_steps=args.max_steps))
    print("\n" + "=" * 66)
    print(json.dumps({k: v for k, v in result.items() if k != "final_answer"}, ensure_ascii=False))
    print(f"answer: {result['final_answer']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
