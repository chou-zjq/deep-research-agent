"""外部 MCP server 接入（MCP_SERVERS）的单元测试。

不真的起子进程：用假 session 替换 ``_connect``，只验证
「配置解析 → schema 建模 → 注册 → 调用」这条链路。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.services import mcp_external as mx
from app.tools.registry import ToolRegistry


class _FakeTool:
    def __init__(self, name: str, schema: dict[str, Any]) -> None:
        self.name = name
        self.description = f"{name} 的描述"
        self.input_schema = schema


class _FakeSession:
    def __init__(self, tools: list[_FakeTool], *, calls: list[tuple[str, dict]]) -> None:
        self._tools = tools
        self._calls = calls

    async def list_tools(self) -> Any:
        return SimpleNamespace(tools=self._tools)

    async def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        self._calls.append((name, args))
        return SimpleNamespace(
            isError=False,
            structuredContent={"ok": True, "data": {"echo": args}},
            content=[],
        )


def test_load_configs_parses_stdio_and_http() -> None:
    raw = (
        '[{"name":"arxiv","command":"npx","args":["-y","arxiv-mcp-server"]},'
        '{"name":"docs","url":"http://127.0.0.1:8765/mcp"}]'
    )
    configs = mx.load_configs(raw)
    assert [c.name for c in configs] == ["arxiv", "docs"]
    assert configs[0].transport == "stdio"
    assert configs[1].transport == "http"
    assert configs[1].url.endswith("/mcp")


def test_load_configs_ignores_broken_input(caplog: pytest.LogCaptureFixture) -> None:
    assert mx.load_configs("") == []
    assert mx.load_configs("{not json") == []
    # 缺 command 的 stdio 配置要跳过，而不是让启动崩掉
    assert [c.name for c in mx.load_configs('[{"name":"x"}]')] == []


def test_tool_name_is_openai_safe() -> None:
    assert mx.tool_name_for("arxiv", "search papers") == "arxiv__search_papers"
    assert mx.tool_name_for("my server!", "a/b") == "my_server__a_b"


def test_args_model_keeps_required_and_defaults() -> None:
    model = mx.args_model_from_schema(
        "demo",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词"},
                "limit": {"type": "integer", "default": 5},
            },
            "required": ["query"],
        },
    )
    # 必填缺失 → 校验失败
    with pytest.raises(Exception):
        model.model_validate({})
    # 可选字段有默认值
    parsed = model.model_validate({"query": "x"})
    assert parsed.query == "x"
    assert parsed.limit == 5


async def test_bridge_registers_proxy_tool_and_calls_it(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict]] = []
    session = _FakeSession(
        [_FakeTool("ping", {"type": "object", "properties": {"q": {"type": "string"}}})],
        calls=calls,
    )

    bridge = mx.ExternalMCPBridge([mx.ExternalServer(name="fake", command="echo")])

    async def _fake_connect(cfg: mx.ExternalServer) -> None:
        bridge._sessions[cfg.name] = session  # noqa: SLF001
        import asyncio

        bridge._locks[cfg.name] = asyncio.Lock()  # noqa: SLF001

    monkeypatch.setattr(bridge, "_connect", _fake_connect)

    registry = ToolRegistry()
    specs = await bridge.start(registry)
    assert [s.name for s in specs] == ["fake__ping"]

    # 注册后能像本地工具一样被校验并执行
    result = await registry.execute("fake__ping", {"q": "hello"})
    assert result.ok is True
    assert result.data == {"echo": {"q": "hello"}}
    assert calls == [("ping", {"q": "hello"})]


async def test_bridge_skips_tool_name_collision(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession([_FakeTool("search_web", {})], calls=[])
    bridge = mx.ExternalMCPBridge([mx.ExternalServer(name="dup", command="echo")])

    async def _fake_connect(cfg: mx.ExternalServer) -> None:
        bridge._sessions[cfg.name] = session  # noqa: SLF001
        import asyncio

        bridge._locks[cfg.name] = asyncio.Lock()  # noqa: SLF001

    monkeypatch.setattr(bridge, "_connect", _fake_connect)

    registry = ToolRegistry()

    async def _local(args):  # noqa: ANN001
        return {"ok": True}

    from pydantic import BaseModel

    class _Args(BaseModel):
        q: str = ""

    from app.tools.registry import ToolSpec

    registry.register(
        ToolSpec(name="dup__search_web", description="本地占位", args_model=_Args, executor=_local)
    )

    specs = await bridge.start(registry)
    assert specs == [], "重名工具应跳过，而不是覆盖本地实现"
