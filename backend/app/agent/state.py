"""L4 图的 State 定义。

L4 只做「单 Agent + 工具循环」，所以 State 刻意很小：
messages（对话历史）+ 循环计数 + 终止原因。

L5 会在此基础上扩展成研究流水线的 State（plan / tasks / evidence / memory…），
但**事件信封与 checkpoint 机制不变** —— 这是分层的意义。
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


def _merge_messages(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """messages 用「追加」语义合并（LangGraph 的 reducer）。

    直接 operator.add 也行，但显式函数便于以后插入去重/裁剪逻辑。
    """
    return [*(left or []), *(right or [])]


class AgentState(TypedDict, total=False):
    """单 Agent 图的状态。

    - messages: OpenAI 协议格式的消息列表（含 tool_calls / tool 结果）
    - step:     已执行的 LLM 轮数，用于 max_steps 保护
    - stop_reason: 终止原因，节点里写，路由函数读
    - final_answer: 最终答案文本
    - total_tokens: 累计 token
    """

    messages: Annotated[list[dict[str, Any]], _merge_messages]
    step: Annotated[int, operator.add]
    stop_reason: str
    final_answer: str
    total_tokens: Annotated[int, operator.add]
