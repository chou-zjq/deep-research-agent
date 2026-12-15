"""手写 Agent Loop（L2）。

刻意**不用 LangGraph**：先把「LLM → tool_calls → 执行 → 结果回填 → 再调」
这个循环的骨架用最直白的 while 写出来，L4 再用框架替代它，
这样能清楚对比「框架替我做了什么」。

本层的三个保护（§8 L2 验收）：
1. ``max_steps``       —— 超步数优雅退出并说明原因
2. 重复调用检测         —— 同一 (tool, args) 重复出现即终止
3. 工具异常不外抛       —— 单工具失败回填成 error 结果，循环继续

运行：
    python -m app.agent.loop "帮我算一下 (23*47 + 108) / 3 等于多少"
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import logging
import operator
import sys
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.services.llm import ChatResult, LLMClient, LLMConfig, ToolCall

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# 工具：calculate
# --------------------------------------------------------------------------

# 只允许这些 AST 节点 —— 用 eval 就等于把机器交出去，绝不可接受。
_BIN_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

CALCULATE_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "calculate",
        "description": (
            "计算一个数学表达式。支持 + - * / // % ** 与括号，"
            "以及 sqrt/abs/round/min/max/log 等少量函数。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {
                    "type": "string",
                    "description": "要计算的表达式，例如 '(23*47 + 108) / 3'",
                }
            },
            "required": ["expression"],
            "additionalProperties": False,
        },
    },
}

_ALLOWED_FUNCS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "pow": pow,
}


def _eval_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return node.value
        raise ValueError(f"不支持的常量类型：{type(node.value).__name__}")
    if isinstance(node, ast.BinOp):
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"不支持的运算符：{type(node.op).__name__}")
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 64:
            raise ValueError("指数过大，拒绝计算（防跑飞）")
        return op(left, right)
    if isinstance(node, ast.UnaryOp):
        op = _UNARY_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"不支持的一元运算符：{type(node.op).__name__}")
        return op(_eval_node(node.operand))
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("只支持直接调用内置函数名")
        fn = _ALLOWED_FUNCS.get(node.func.id)
        if fn is None:
            raise ValueError(f"不允许调用函数：{node.func.id}")
        if node.keywords:
            raise ValueError("不支持关键字参数")
        return fn(*[_eval_node(a) for a in node.args])
    raise ValueError(f"不支持的语法：{type(node).__name__}")


def calculate(expression: str) -> float | int:
    """安全求值：白名单 AST，绝不 eval。"""
    if not expression or len(expression) > 200:
        raise ValueError("表达式为空或过长（>200 字符）")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"表达式语法错误：{exc.msg}") from exc
    return _eval_node(tree)


# --------------------------------------------------------------------------
# 循环本体
# --------------------------------------------------------------------------


@dataclass(slots=True)
class StepRecord:
    """一次循环迭代的可观测记录（L10 的 trace 会消费同样的结构）。"""

    index: int
    kind: str  # "assistant" | "tool"
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    result: str = ""
    error: str | None = None
    latency_ms: int = 0


@dataclass(slots=True)
class LoopResult:
    answer: str
    steps: list[StepRecord]
    stop_reason: str  # "final_answer" | "max_steps" | "duplicate_call" | "error"
    note: str = ""
    total_tokens: int = 0

    @property
    def ok(self) -> bool:
        return self.stop_reason == "final_answer"


SYSTEM_PROMPT = """你是一个会使用工具的助手。

规则：
1. 需要计算时必须调用 calculate 工具，不要心算。
2. 拿到工具结果后，用中文给出最终答案，并把关键数值说清楚。
3. 不要重复调用完全相同的工具和参数 —— 那说明你在原地打转。
"""


async def run_agent_loop(
    question: str,
    *,
    client: LLMClient | None = None,
    max_steps: int = 8,
    verbose: bool = True,
) -> LoopResult:
    """最朴素的 Agent Loop。

    ``max_steps`` 计的是**循环轮数**（每轮 = 一次 LLM 调用 + 其所有工具执行），
    不是工具调用次数 —— 这样「模型一直说话但不给答案」也能被兜住。
    """
    client = client or LLMClient(LLMConfig.from_env())
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]
    steps: list[StepRecord] = []
    seen_calls: set[tuple[str, str]] = set()
    total_tokens = 0

    for step in range(1, max_steps + 1):
        result: ChatResult = await client.chat(messages, tools=[CALCULATE_SCHEMA])
        total_tokens += result.usage.total_tokens

        if verbose:
            head = (result.content or "").strip().replace("\n", " ")[:80]
            print(f"[step {step}] assistant: {head or '(无文本)'}")
            for tc in result.tool_calls:
                print(f"           ↳ tool_call {tc.name}({tc.arguments})")

        # 没有工具调用 = 模型给出最终答案，循环正常结束
        if not result.has_tool_calls:
            answer = (result.content or "").strip()
            steps.append(
                StepRecord(index=step, kind="assistant", result=answer, latency_ms=result.latency_ms)
            )
            return LoopResult(
                answer=answer,
                steps=steps,
                stop_reason="final_answer",
                total_tokens=total_tokens,
            )

        steps.append(
            StepRecord(
                index=step,
                kind="assistant",
                result=result.content or "",
                args={"tool_calls": [tc.name for tc in result.tool_calls]},
                latency_ms=result.latency_ms,
            )
        )

        # 把 assistant 的 tool_calls 原样回填进历史（OpenAI 协议要求）
        messages.append(
            {
                "role": "assistant",
                "content": result.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.arguments},
                    }
                    for tc in result.tool_calls
                ],
            }
        )

        for tc in result.tool_calls:
            key = (tc.name, _canonical_args(tc))
            if key in seen_calls:
                note = (
                    f"检测到重复调用 {tc.name}({tc.arguments})，"
                    f"模型在原地打转，已终止循环（第 {step} 轮）。"
                )
                if verbose:
                    print(f"           ⚠ {note}")
                steps.append(
                    StepRecord(
                        index=step,
                        kind="tool",
                        tool=tc.name,
                        args=tc.parsed_args(),
                        error="duplicate_call",
                        result=note,
                    )
                )
                return LoopResult(
                    answer=_last_assistant_text(result) or "（模型未给出结论）",
                    steps=steps,
                    stop_reason="duplicate_call",
                    note=note,
                    total_tokens=total_tokens,
                )
            seen_calls.add(key)

            started = asyncio.get_running_loop().time()
            try:
                output = await _execute_tool(tc)
                err = None
            except Exception as exc:  # noqa: BLE001 - 单工具失败不炸整个流程
                output = f"工具执行失败：{exc}"
                err = str(exc)
            elapsed_ms = int((asyncio.get_running_loop().time() - started) * 1000)

            if verbose:
                mark = "✗" if err else "✓"
                print(f"           {mark} {output[:100]}  ({elapsed_ms}ms)")

            steps.append(
                StepRecord(
                    index=step,
                    kind="tool",
                    tool=tc.name,
                    args=tc.parsed_args(),
                    result=output,
                    error=err,
                    latency_ms=elapsed_ms,
                )
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "content": output,
                }
            )

    note = f"已达到最大步数 max_steps={max_steps}，未能收敛到最终答案。"
    if verbose:
        print(f"⚠ {note}")
    return LoopResult(
        answer="（未能在步数预算内完成，请缩小问题范围或提高 max_steps）",
        steps=steps,
        stop_reason="max_steps",
        note=note,
        total_tokens=total_tokens,
    )


def _canonical_args(tc: ToolCall) -> str:
    """把参数规范化后再比对，避免 {"a":1} 与 {"a": 1} 被当成两次不同调用。"""
    try:
        return json.dumps(tc.parsed_args(), sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return tc.arguments


def _last_assistant_text(result: ChatResult) -> str:
    return (result.content or "").strip()


async def _execute_tool(tc: ToolCall) -> str:
    if tc.name != "calculate":
        raise ValueError(f"未知工具：{tc.name}")
    args = tc.parsed_args()
    expression = args.get("expression")
    if not isinstance(expression, str):
        raise ValueError("缺少参数 expression（string）")
    value = calculate(expression)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return f"{expression} = {value}"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(prog="app.agent.loop", description="手写 Agent Loop 演示")
    parser.add_argument("question", nargs="?", default="帮我算一下 (23*47 + 108) / 3 等于多少")
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    result = asyncio.run(
        run_agent_loop(args.question, max_steps=args.max_steps, verbose=not args.quiet)
    )
    print("\n" + "=" * 60)
    print(f"stop_reason : {result.stop_reason}")
    print(f"tokens      : {result.total_tokens}")
    if result.note:
        print(f"note        : {result.note}")
    print(f"answer      : {result.answer}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
