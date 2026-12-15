"""L2 测试：calculate 安全求值 + 循环的三种终止路径。

用一个假 LLMClient 驱动，不触网、不花钱。
"""

from __future__ import annotations

import pytest

from app.agent.loop import (
    CALCULATE_SCHEMA,
    calculate,
    run_agent_loop,
)
from app.services.llm import ChatResult, ToolCall, Usage


# --------------------------------------------------------------------------
# calculate 的白名单语义
# --------------------------------------------------------------------------


class TestCalculate:
    @pytest.mark.parametrize(
        ("expr", "expected"),
        [
            ("1+2", 3),
            ("(23*47 + 108) / 3", 396.3333333333333),
            ("2**10", 1024),
            ("7 // 2", 3),
            ("7 % 2", 1),
            ("-5 + 3", -2),
            ("abs(-4) + round(3.6)", 8),
            ("max(1, 9, 5)", 9),
        ],
    )
    def test_valid(self, expr: str, expected: float) -> None:
        assert calculate(expr) == expected

    @pytest.mark.parametrize(
        "expr",
        [
            "__import__('os').system('dir')",
            "open('x')",
            "[1,2][0]",
            "lambda: 1",
            "a + 1",
            "'abc'",
            "2**99999",
            "",
            "1+" ,
        ],
    )
    def test_rejects_unsafe_or_invalid(self, expr: str) -> None:
        with pytest.raises(ValueError):
            calculate(expr)

    def test_length_cap(self) -> None:
        with pytest.raises(ValueError):
            calculate("1+" * 200 + "1")

    def test_schema_shape(self) -> None:
        fn = CALCULATE_SCHEMA["function"]
        assert fn["name"] == "calculate"
        assert fn["parameters"]["required"] == ["expression"]


# --------------------------------------------------------------------------
# 假客户端
# --------------------------------------------------------------------------


class ScriptedClient:
    """按剧本依次返回 ChatResult，记录收到的 messages。"""

    def __init__(self, script: list[ChatResult]) -> None:
        self._script = list(script)
        self.calls: list[list[dict]] = []
        self.config = None

    async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
        self.calls.append(list(messages))
        if not self._script:
            raise AssertionError("剧本已用完，但循环还在调 LLM")
        return self._script.pop(0)


def _tool_call(call_id: str, expr: str) -> ToolCall:
    return ToolCall(id=call_id, name="calculate", arguments=f'{{"expression": "{expr}"}}')


def _assistant(content: str = "", calls: list[ToolCall] | None = None) -> ChatResult:
    return ChatResult(
        content=content,
        tool_calls=calls or [],
        usage=Usage(1, 1, 0, 2),
        latency_ms=1,
    )


class TestLoopTermination:
    async def test_final_answer_after_one_tool(self) -> None:
        client = ScriptedClient(
            [
                _assistant("", [_tool_call("c1", "2+2")]),
                _assistant("答案是 4"),
            ]
        )
        result = await run_agent_loop("2+2 等于几", client=client, verbose=False)  # type: ignore[arg-type]
        assert result.ok
        assert result.stop_reason == "final_answer"
        assert "4" in result.answer
        # 第二轮请求必须包含 tool 结果
        second = client.calls[1]
        assert any(m.get("role") == "tool" for m in second)
        assert second[-1]["content"].startswith("2+2 = 4")

    async def test_max_steps_graceful(self) -> None:
        script = [_assistant("", [_tool_call(f"c{i}", f"{i}+1")]) for i in range(10)]
        client = ScriptedClient(script)
        result = await run_agent_loop(
            "永远算不完", client=client, max_steps=3, verbose=False  # type: ignore[arg-type]
        )
        assert result.stop_reason == "max_steps"
        assert not result.ok
        assert "max_steps=3" in result.note
        assert len(client.calls) == 3

    async def test_duplicate_call_detected(self) -> None:
        client = ScriptedClient(
            [
                _assistant("", [_tool_call("c1", "2+2")]),
                _assistant("", [_tool_call("c2", "2+2")]),  # 同参数再来一次
                _assistant("不该到这里"),
            ]
        )
        result = await run_agent_loop("2+2", client=client, verbose=False)  # type: ignore[arg-type]
        assert result.stop_reason == "duplicate_call"
        assert "重复调用" in result.note
        assert len(client.calls) == 2  # 没有第三次

    async def test_duplicate_detection_ignores_whitespace(self) -> None:
        client = ScriptedClient(
            [
                ChatResult(
                    content="",
                    tool_calls=[ToolCall(id="c1", name="calculate", arguments='{"expression":"2+2"}')],
                    usage=Usage(1, 1, 0, 2),
                ),
                ChatResult(
                    content="",
                    tool_calls=[
                        ToolCall(id="c2", name="calculate", arguments='{ "expression" : "2+2" }')
                    ],
                    usage=Usage(1, 1, 0, 2),
                ),
            ]
        )
        result = await run_agent_loop("2+2", client=client, verbose=False)  # type: ignore[arg-type]
        assert result.stop_reason == "duplicate_call"

    async def test_tool_failure_does_not_kill_loop(self) -> None:
        client = ScriptedClient(
            [
                _assistant("", [_tool_call("c1", "1/0")]),
                _assistant("除零了，无法计算"),
            ]
        )
        result = await run_agent_loop("1/0", client=client, verbose=False)  # type: ignore[arg-type]
        assert result.ok
        tool_step = [s for s in result.steps if s.kind == "tool"][0]
        assert tool_step.error is not None
        assert "失败" in tool_step.result

    async def test_unknown_tool_reported_not_raised(self) -> None:
        client = ScriptedClient(
            [
                _assistant("", [ToolCall(id="c1", name="rm_rf", arguments="{}")]),
                _assistant("工具不可用"),
            ]
        )
        result = await run_agent_loop("x", client=client, verbose=False)  # type: ignore[arg-type]
        assert result.ok
        assert "未知工具" in result.steps[1].result

    async def test_token_accumulation(self) -> None:
        client = ScriptedClient(
            [
                _assistant("", [_tool_call("c1", "1+1")]),
                _assistant("2"),
            ]
        )
        result = await run_agent_loop("1+1", client=client, verbose=False)  # type: ignore[arg-type]
        assert result.total_tokens == 4
