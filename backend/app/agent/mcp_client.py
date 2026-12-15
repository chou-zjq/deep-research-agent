"""MCP Client（L7）—— 通过 stdio 连接自建 server，发现并调用工具。

关键设计：``MCPToolProvider`` 实现与 ``ToolRegistry`` **相同**的
``openai_tools()`` / ``execute()`` 接口，因此研究流水线不需要知道
自己用的是直调还是 MCP —— 这就是「配置里只增删 server 即可换工具集」。

开关（便于 L7 验收对比两条路径）：
    USE_MCP=true   → 走 MCP
    否则            → 直调 app.tools.registry
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from app.tools import registry as local_registry
from app.tools.registry import ToolResult

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent  # app/agent/mcp_client.py → backend/
SERVER_MODULE = "mcp_server.server"
LOG_PATH = BACKEND_DIR / "data" / "mcp_server.log"


def server_params() -> StdioServerParameters:
    """用当前解释器启动 server —— 避免依赖 PATH 上的 python。

    ``PYTHONPATH`` 必须显式带上 backend 目录：子进程 cwd 虽然是 backend，
    但 `python -m` 只把 cwd 加进 sys.path 的前提是当前目录存在且未被隔离，
    显式传更可靠（Windows 上尤其如此）。
    """
    existing = os.environ.get("PYTHONPATH", "")
    pythonpath = str(BACKEND_DIR) + (os.pathsep + existing if existing else "")
    env = {
        **os.environ,
        "PYTHONPATH": pythonpath,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
    }
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", SERVER_MODULE],
        env=env,
        cwd=str(BACKEND_DIR),
        encoding="utf-8",
        encoding_error_handler="replace",
    )


def _tool_schema(tool: Any) -> dict[str, Any]:
    """取工具的 JSON Schema，兼容 MCP SDK v1/v2 两种字段名。

    优先 ``input_schema``（v2 正名），回退 ``inputSchema``（v1）。
    用 ``__dict__`` 直读，避免触发 Pydantic 的属性查找兼容路径。
    """
    for attr in ("input_schema", "inputSchema"):
        try:
            value = getattr(tool, attr, None)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(value, dict) and value:
            return value
    return {"type": "object", "properties": {}}


class MCPToolProvider:
    """长连接持有者：一次 start，多次调用，close 时释放子进程。

    接口与 ToolRegistry 对齐，可直接替换：
        provider.openai_tools()
        await provider.execute(name, args)
    """

    def __init__(self, params: StdioServerParameters | None = None) -> None:
        self._params = params or server_params()
        self._session: ClientSession | None = None
        self._exit_stack: Any = None
        self._tools: list[dict[str, Any]] = []
        self._tool_names: list[str] = []
        self._lock = asyncio.Lock()

    # -- 生命周期 ---------------------------------------------------------

    async def start(self) -> None:
        """启动子进程并握手（initialize + list_tools）。"""
        from contextlib import AsyncExitStack

        if self._session is not None:
            return

        stack = AsyncExitStack()
        try:
            # errlog 必须显式给：默认是 sys.stderr，在 Windows 上被重定向到
            # 管道时子进程 stderr 写入可能阻塞握手，落到文件最稳。
            #
            # 关闭顺序很关键：callback 是 LIFO，若把 errlog.close 先注册，
            # 它会在 stdio_client 关闭子进程**之前**执行，子进程后续写 stderr
            # 就会撞上已关闭的句柄，导致 close() 永久阻塞。因此用 exit()
            # 注册成「最后执行」。
            errlog = open(LOG_PATH, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
            stack.push(lambda *a: errlog.close())
            read, write = await stack.enter_async_context(
                stdio_client(self._params, errlog=errlog)
            )
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            listed = await session.list_tools()
        except Exception:
            await stack.aclose()
            raise

        self._exit_stack = stack
        self._session = session
        # 注意：MCP SDK v2 的字段名是 ``input_schema``（v1 才是 ``inputSchema``）。
        # 访问不存在的 ``inputSchema`` 会走 Pydantic 的 getattr 兼容路径并**卡死**，
        # 这是实测踩到的坑，务必用 input_schema。
        self._tools = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description or "",
                    "parameters": _tool_schema(t),
                },
            }
            for t in listed.tools
        ]
        self._tool_names = [t.name for t in listed.tools]
        logger.info("MCP 已连接，发现工具：%s", ", ".join(self._tool_names))

    async def close(self) -> None:
        if self._exit_stack is not None:
            await self._exit_stack.aclose()
        self._exit_stack = None
        self._session = None
        self._tools = []
        self._tool_names = []

    async def __aenter__(self) -> "MCPToolProvider":
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    # -- 与 ToolRegistry 对齐的接口 ---------------------------------------

    def names(self) -> list[str]:
        return list(self._tool_names)

    def openai_tools(self, *, only: list[str] | None = None) -> list[dict[str, Any]]:
        if only is None:
            return list(self._tools)
        allowed = set(only)
        return [t for t in self._tools if t["function"]["name"] in allowed]

    async def execute(self, name: str, raw_args: dict[str, Any] | str | None) -> ToolResult:
        """调用远端工具，把 MCP 结果转回统一的 ToolResult（永不抛异常）。"""
        import json

        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args or "{}")
            except json.JSONDecodeError as exc:
                return ToolResult(
                    ok=False,
                    error=f"参数不是合法 JSON：{exc.msg}",
                    error_code="invalid_args",
                )
        if raw_args is None:
            raw_args = {}

        if self._session is None:
            return ToolResult(
                ok=False, error="MCP 会话未建立", error_code="internal"
            )

        # 本地先查一遍：MCP server 对未知工具会返回一条
        # ``{"text": "Unknown tool: x"}`` 的「成功」结果，不能靠 isError 判断。
        if self._tool_names and name not in self._tool_names:
            return ToolResult(
                ok=False,
                error=f"未知工具 '{name}'。可用工具：{', '.join(self._tool_names)}",
                error_code="invalid_args",
            )

        try:
            async with self._lock:
                result = await asyncio.wait_for(
                    self._session.call_tool(name, raw_args), timeout=60.0
                )
        except asyncio.TimeoutError:
            return ToolResult(ok=False, error=f"MCP 工具 {name} 超时", error_code="timeout")
        except Exception as exc:  # noqa: BLE001
            logger.exception("MCP 调用 %s 失败", name)
            return ToolResult(
                ok=False,
                error=f"MCP 调用失败：{type(exc).__name__}: {exc}",
                error_code="upstream",
            )

        return _result_from_mcp(result)


def _result_from_mcp(result: Any) -> ToolResult:
    """把 CallToolResult 解包成 ToolResult。

    MCP 结果有两处要处理：
    1. ``isError`` 为真 → 工具失败
    2. ``structuredContent`` 优先（我们的 server 返回 dict），否则拼 text content
    """
    structured = getattr(result, "structuredContent", None)
    is_error = bool(getattr(result, "isError", False))

    if structured is None:
        texts = []
        for item in getattr(result, "content", []) or []:
            text = getattr(item, "text", None)
            if text:
                texts.append(text)
        if texts:
            import json

            joined = "\n".join(texts)
            try:
                structured = json.loads(joined)
            except json.JSONDecodeError:
                structured = {"text": joined}

    if is_error:
        message = "MCP 工具返回错误"
        if isinstance(structured, dict):
            message = str(structured.get("error") or structured.get("text") or message)
        return ToolResult(ok=False, error=message, error_code="upstream")

    if isinstance(structured, dict) and "ok" in structured:
        if structured["ok"]:
            return ToolResult(ok=True, data=structured.get("data"))
        return ToolResult(
            ok=False,
            error=str(structured.get("error") or "未知错误"),
            error_code=str(structured.get("error_code") or "upstream"),
        )

    return ToolResult(ok=True, data=structured)


# --------------------------------------------------------------------------
# 统一的工具提供者选择
# --------------------------------------------------------------------------


def use_mcp() -> bool:
    return os.environ.get("USE_MCP", "").strip().lower() in {"1", "true", "yes", "on"}


@asynccontextmanager
async def tool_provider(force: str | None = None):
    """产出工具提供者（MCP 或直调），并在退出时正确释放。

    ``force`` 可显式指定 "mcp" / "local"，便于验收脚本对比两条路径。
    """
    mode = force or ("mcp" if use_mcp() else "local")

    if mode == "local":
        yield local_registry
        return

    provider = MCPToolProvider()
    try:
        await provider.start()
    except Exception as exc:  # noqa: BLE001
        logger.error("MCP 启动失败，回退直调：%s", exc)
        yield local_registry
        return

    try:
        yield provider
    finally:
        await provider.close()
