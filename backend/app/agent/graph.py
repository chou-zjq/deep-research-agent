"""L4：用 LangGraph 重写 L2 的手写循环。

对照表（README 里也写一份，说明「框架替我做了什么」）：

| 手写循环（L2）                    | LangGraph（L4）                        |
|----------------------------------|----------------------------------------|
| ``for step in range(max_steps)`` | ``StateGraph`` 的边 + 条件边            |
| ``if result.tool_calls: ...``    | ``route_after_agent`` 条件路由          |
| 手工 ``messages.append(...)``    | State 的 reducer（``_merge_messages``） |
| 自己保存中间态                    | ``SqliteSaver`` checkpoint 自动持久化   |
| 无                               | ``graph.get_graph().draw_mermaid()``    |

L4 的验收重点：**进程重启后能从 checkpoint 继续**。
所以 ``build_graph`` 接受一个 saver，``run_agent`` 接受 thread_id。
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph

from app.agent.state import AgentState
from app.services.llm import LLMClient, LLMConfig, ToolCall
from app.tools import registry

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """你是一个会使用工具的助手。

规则：
1. 需要计算时必须调用 calculate 工具，不要心算。
2. 需要外部事实时，用 search_web 搜索，再用 fetch_webpage 读正文。
3. 拿到工具结果后，用中文给出最终答案。
4. 不要重复调用完全相同的工具和参数 —— 那说明你在原地打转。
5. 信息足够时立即给答案，不要为了用工具而用工具。
"""


# --------------------------------------------------------------------------
# 节点
# --------------------------------------------------------------------------


def make_agent_node(client: LLMClient, max_steps: int):
    """LLM 节点：读 messages，产出 assistant 消息（可能带 tool_calls）。"""

    async def agent_node(state: AgentState) -> dict[str, Any]:
        step = state.get("step", 0)
        if step >= max_steps:
            # 到顶了就不再调 LLM，直接让路由收尾
            return {"stop_reason": "max_steps"}

        messages = state.get("messages") or []
        result = await client.chat(messages, tools=registry.openai_tools())

        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": result.content or "",
        }
        if result.tool_calls:
            assistant_msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": tc.arguments},
                }
                for tc in result.tool_calls
            ]

        update: dict[str, Any] = {
            "messages": [assistant_msg],
            "step": 1,
            "total_tokens": result.usage.total_tokens,
        }
        if not result.tool_calls:
            update["final_answer"] = (result.content or "").strip()
            update["stop_reason"] = "final_answer"
        return update

    return agent_node


def make_tool_node():
    """工具节点：执行上一条 assistant 消息里的全部 tool_calls。"""

    async def tool_node(state: AgentState) -> dict[str, Any]:
        messages = state.get("messages") or []
        if not messages:
            return {"stop_reason": "error"}

        last = messages[-1]
        raw_calls = last.get("tool_calls") or []
        if not raw_calls:
            return {}

        out: list[dict[str, Any]] = []
        for raw in raw_calls:
            fn = raw.get("function") or {}
            call = ToolCall(
                id=raw.get("id") or "call",
                name=fn.get("name", ""),
                arguments=fn.get("arguments") or "{}",
            )
            result = await registry.execute(call.name, call.arguments)
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "name": call.name,
                    "content": result.to_text(max_chars=6000),
                }
            )
            if not result.ok:
                logger.warning("工具 %s 失败：%s (%s)", call.name, result.error, result.error_code)
        return {"messages": out}

    return tool_node


# --------------------------------------------------------------------------
# 路由
# --------------------------------------------------------------------------


def make_route_after_agent(max_steps: int):
    """有 tool_calls 就去执行工具，否则结束。

    注意判定顺序：**先看步数，再看 stop_reason**。
    因为 ``stop_reason="max_steps"`` 会被 checkpoint 持久化，如果先看它，
    那么「用更大的 max_steps 从 checkpoint 续跑」就会立刻结束 —— 续跑功能失效。
    先按当前 max_steps 判断，续跑时自然继续。
    """

    def route(state: AgentState) -> Literal["tools", "__end__"]:
        if state.get("step", 0) >= max_steps:
            return END
        if state.get("stop_reason") in {"final_answer", "error"}:
            return END
        messages = state.get("messages") or []
        if messages and (messages[-1].get("tool_calls") or []):
            return "tools"
        return END

    return route


def route_after_tools(state: AgentState) -> Literal["agent", "__end__"]:
    """工具执行完总是回 agent —— 是否继续由 agent 前的条件边按步数决定。

    这里不再看 stop_reason，理由同 ``make_route_after_agent``：它被持久化了，
    用它做判断会让续跑失效。
    """
    return "agent"


# --------------------------------------------------------------------------
# 建图
# --------------------------------------------------------------------------


def build_graph(
    client: LLMClient,
    *,
    max_steps: int = 8,
    checkpointer: Any = None,
    interrupt_before: list[str] | None = None,
):
    """构建单 Agent 图。

    ``checkpointer`` 传 ``SqliteSaver`` 即可获得持久化；传 None 则纯内存。
    ``interrupt_before`` 让图在指定节点前停住并把状态落盘 —— 这就是
    「进程重启后继续」的实现基础（L6 的澄清挂起也用同一机制）。
    """
    graph = StateGraph(AgentState)

    graph.add_node("agent", make_agent_node(client, max_steps))
    graph.add_node("tools", make_tool_node())

    graph.add_edge(START, "agent")
    graph.add_conditional_edges(
        "agent",
        make_route_after_agent(max_steps),
        {"tools": "tools", END: END},
    )
    graph.add_conditional_edges(
        "tools",
        route_after_tools,
        {"agent": "agent", END: END},
    )

    return graph.compile(
        checkpointer=checkpointer,
        interrupt_before=interrupt_before or [],
    )


def build_plain_graph(client: LLMClient, *, max_steps: int = 8):
    """无 checkpoint 版本，供快速试跑。"""
    return build_graph(client, max_steps=max_steps, checkpointer=None)


def initial_state(question: str) -> AgentState:
    return {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ],
        "step": 0,
        "stop_reason": "",
        "final_answer": "",
        "total_tokens": 0,
    }


def mermaid(client: LLMClient | None = None) -> str:
    """导出 mermaid 图（L4 验收项）。"""
    g = build_plain_graph(client or LLMClient(LLMConfig.from_env()))
    return g.get_graph().draw_mermaid()
