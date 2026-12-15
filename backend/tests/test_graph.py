"""L4 测试：LangGraph 图结构、路由、checkpoint 续跑（用假 LLM，不触网）。"""

from __future__ import annotations

from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.agent.graph import (
    build_graph,
    initial_state,
    make_route_after_agent,
    mermaid,
    route_after_tools,
)
from app.services.llm import ChatResult, ToolCall, Usage


class FakeClient:
    """按剧本返回 ChatResult，并记录每轮收到的 messages。"""

    def __init__(self, script: list[ChatResult]) -> None:
        self._script = list(script)
        self.calls: list[list[dict[str, Any]]] = []

    async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
        self.calls.append(list(messages))
        if not self._script:
            raise AssertionError("剧本耗尽")
        return self._script.pop(0)


def _assistant(content: str = "", calls: list[ToolCall] | None = None) -> ChatResult:
    return ChatResult(content=content, tool_calls=calls or [], usage=Usage(1, 1, 0, 2))


def _call(expr: str, cid: str = "c1") -> ToolCall:
    return ToolCall(id=cid, name="calculate", arguments=f'{{"expression": "{expr}"}}')


class TestRouting:
    def test_routes_to_tools_when_tool_calls_present(self) -> None:
        route = make_route_after_agent(8)
        state = {
            "messages": [
                {"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {}}]}
            ],
            "step": 1,
            "stop_reason": "",
        }
        assert route(state) == "tools"

    def test_routes_to_end_when_final_answer(self) -> None:
        route = make_route_after_agent(8)
        state = {"messages": [{"role": "assistant", "content": "done"}], "step": 1, "stop_reason": "final_answer"}
        assert route(state) == "__end__"

    def test_routes_to_end_at_max_steps_even_with_tool_calls(self) -> None:
        route = make_route_after_agent(2)
        state = {
            "messages": [{"role": "assistant", "content": "", "tool_calls": [{"id": "c"}]}],
            "step": 2,
            "stop_reason": "",
        }
        assert route(state) == "__end__"

    def test_stale_max_steps_stop_reason_does_not_block_resume(self) -> None:
        """关键回归：stop_reason='max_steps' 是持久化的，不能让续跑立刻结束。"""
        route = make_route_after_agent(8)
        state = {
            "messages": [{"role": "assistant", "content": "", "tool_calls": [{"id": "c"}]}],
            "step": 2,
            "stop_reason": "max_steps",  # 上一次跑留下的
        }
        assert route(state) == "tools"

    def test_tools_always_return_to_agent(self) -> None:
        assert route_after_tools({"messages": [], "step": 1}) == "agent"
        assert route_after_tools({"messages": [], "step": 99, "stop_reason": "max_steps"}) == "agent"


class TestGraphExecution:
    async def test_single_tool_then_answer(self) -> None:
        client = FakeClient([_assistant("", [_call("2+2")]), _assistant("答案是 4")])
        graph = build_graph(client, max_steps=5)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_state("2+2"))
        assert state["stop_reason"] == "final_answer"
        assert "4" in state["final_answer"]
        assert state["step"] == 2

    async def test_tool_message_flows_back_to_llm(self) -> None:
        client = FakeClient([_assistant("", [_call("3*3")]), _assistant("9")])
        graph = build_graph(client, max_steps=5)  # type: ignore[arg-type]
        await graph.ainvoke(initial_state("3*3"))
        second_call_msgs = client.calls[1]
        tool_msgs = [m for m in second_call_msgs if m.get("role") == "tool"]
        assert tool_msgs and tool_msgs[0]["name"] == "calculate"
        assert "9" in tool_msgs[0]["content"]

    async def test_max_steps_stops_loop(self) -> None:
        script = [_assistant("", [_call(f"{i}+1", f"c{i}")]) for i in range(10)]
        client = FakeClient(script)
        graph = build_graph(client, max_steps=3)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_state("永远算不完"))
        assert state["step"] == 3
        assert len(client.calls) == 3

    async def test_mermaid_export_contains_nodes(self) -> None:
        client = FakeClient([])
        text = mermaid(client)  # type: ignore[arg-type]
        assert "agent" in text and "tools" in text
        assert "graph TD" in text


class TestCheckpoint:
    async def test_state_persists_and_resumes(self) -> None:
        """核心验收：中断后换一个图实例，用同一 thread_id 继续。"""
        thread = "t_resume_test"
        config = {"configurable": {"thread_id": thread}}
        saver = MemorySaver()

        # 第一次：在 tools 前中断
        c1 = FakeClient([_assistant("", [_call("6*7")])])
        g1 = build_graph(c1, checkpointer=saver, interrupt_before=["tools"])  # type: ignore[arg-type]
        await g1.ainvoke(initial_state("6*7"), config)

        snap = await g1.aget_state(config)
        assert snap.next == ("tools",)

        # 第二次：新的图实例（等价于进程重启），从 checkpoint 续跑
        c2 = FakeClient([_assistant("42")])
        g2 = build_graph(c2, checkpointer=saver)  # type: ignore[arg-type]
        resumed = await g2.ainvoke(None, config)

        assert resumed["stop_reason"] == "final_answer"
        assert "42" in resumed["final_answer"]

    async def test_different_threads_are_isolated(self) -> None:
        saver = MemorySaver()
        c = FakeClient([_assistant("A"), _assistant("B")])
        g = build_graph(c, checkpointer=saver)  # type: ignore[arg-type]

        a = await g.ainvoke(initial_state("q1"), {"configurable": {"thread_id": "t1"}})
        b = await g.ainvoke(initial_state("q2"), {"configurable": {"thread_id": "t2"}})
        assert a["final_answer"] == "A"
        assert b["final_answer"] == "B"

    async def test_token_accumulates_in_state(self) -> None:
        saver = MemorySaver()
        c = FakeClient([_assistant("", [_call("1+1")]), _assistant("2")])
        g = build_graph(c, checkpointer=saver)  # type: ignore[arg-type]
        state = await g.ainvoke(initial_state("1+1"), {"configurable": {"thread_id": "t"}})
        assert state["total_tokens"] == 4  # 两次调用各 2


class TestInitialState:
    def test_initial_state_shape(self) -> None:
        s = initial_state("hello")
        assert len(s["messages"]) == 2
        assert s["messages"][0]["role"] == "system"
        assert s["messages"][1]["content"] == "hello"
        assert s["step"] == 0
        assert s["total_tokens"] == 0
