"""外部 MCP server 接入（可选）。

原来 ``mcp_client.py`` 只连**自建** server（stdio 硬编码），于是「MCP」在本项目里
只是「另一条调用自家工具的通道」，用户没法把现成的 arxiv / 文件系统 / 数据库
这类成熟 MCP server 挂进来。这个模块补上那一步：

    MCP_SERVERS=[{"name":"arxiv","command":"npx","args":["-y","arxiv-mcp-server"]}]
    MCP_SERVERS=[{"name":"docs","url":"http://127.0.0.1:8765/mcp"}]

设计取舍：
- **启动时注册，进程内长连接**。工具名会进 LLM 的 tools 列表，必须在第一次
  研究之前就确定，不能「用到再连」。
- **工具名加 server 前缀**（``arxiv__search``），避免和本地工具重名冲突；
  名字里的非法字符统一换成下划线（OpenAI 只接受 ``[a-zA-Z0-9_-]``）。
- **失败不致命**：某个外部 server 起不来，只记日志并跳过该 server，
  不影响本地 6 个工具（单机单用户，可用性优先）。
- **入参 schema 动态建模**：外部工具的 JSON Schema 不可预知，按类型映射成
  Pydantic 模型，保留 required / default / description，让模型看到的参数说明
  与远端一致。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, create_model

from app.tools.registry import ToolErrorCode, ToolResult, ToolSpec

logger = logging.getLogger(__name__)

_ENV_KEY = "MCP_SERVERS"
_NAME_SANITIZE = re.compile(r"[^a-zA-Z0-9_-]+")


@dataclass(slots=True)
class ExternalServer:
    name: str
    transport: str = "stdio"          # stdio | http
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""

    def as_params(self) -> Any:
        """转成 MCP SDK 需要的参数对象。"""
        if self.transport == "http":
            return self.url
        from mcp.client.stdio import StdioServerParameters

        return StdioServerParameters(
            command=self.command,
            args=list(self.args),
            env={**os.environ, **self.env} if self.env else None,
            encoding="utf-8",
            encoding_error_handler="replace",
        )


def load_configs(raw: str | None = None) -> list[ExternalServer]:
    """从 ``MCP_SERVERS``（JSON 数组）解析配置。非法内容只记日志。"""
    text = (raw if raw is not None else os.environ.get(_ENV_KEY, "")).strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        logger.error("MCP_SERVERS 不是合法 JSON，已忽略：%s", exc)
        return []
    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        logger.error("MCP_SERVERS 必须是数组，收到 %s", type(payload).__name__)
        return []

    out: list[ExternalServer] = []
    for item in payload:
        if not isinstance(item, dict) or not item.get("name"):
            logger.warning("跳过无效的 MCP server 配置：%r", item)
            continue
        url = str(item.get("url") or "")
        transport = str(item.get("transport") or ("http" if url else "stdio"))
        if transport not in {"stdio", "http"}:
            logger.warning("不支持的 transport=%s（server=%s）", transport, item["name"])
            continue
        if transport == "stdio" and not item.get("command"):
            logger.warning("stdio server 缺少 command：%s", item["name"])
            continue
        if transport == "http" and not url:
            logger.warning("http server 缺少 url：%s", item["name"])
            continue
        out.append(
            ExternalServer(
                name=str(item["name"]),
                transport=transport,
                command=str(item.get("command") or ""),
                args=[str(a) for a in (item.get("args") or [])],
                env={str(k): str(v) for k, v in (item.get("env") or {}).items()},
                url=url,
            )
        )
    return out


def tool_name_for(server: str, tool: str) -> str:
    """``arxiv`` + ``search`` → ``arxiv__search``（LLM 可读且合法）。"""
    clean_server = _NAME_SANITIZE.sub("_", server).strip("_") or "mcp"
    clean_tool = _NAME_SANITIZE.sub("_", tool).strip("_") or "tool"
    return f"{clean_server}__{clean_tool}"[:64]


# --------------------------------------------------------------------------
# JSON Schema → Pydantic 模型
# --------------------------------------------------------------------------

_PY_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list,
    "object": dict,
}


def _py_type(prop: dict[str, Any]) -> Any:
    kind = prop.get("type")
    if isinstance(kind, list):
        # ["string", "null"] 这类联合类型：取第一个非 null 的
        for item in kind:
            if item != "null" and item in _PY_TYPES:
                return _PY_TYPES[item]
        return Any
    return _PY_TYPES.get(str(kind), Any)


def args_model_from_schema(model_name: str, schema: dict[str, Any] | None) -> type[BaseModel]:
    """把外部工具的 inputSchema 变成 Pydantic 模型。

    容错优先：看不懂的类型一律 ``Any``，未知字段允许透传（``extra="allow"``）——
    外部 server 的 schema 各种方言都有，卡住校验比放过脏参数更糟。
    """
    schema = schema or {}
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])

    fields: dict[str, Any] = {}
    for key, raw in props.items():
        prop = raw if isinstance(raw, dict) else {}
        desc = str(prop.get("description") or "")
        py_type = _py_type(prop)
        if key in required:
            fields[key] = (py_type, Field(..., description=desc))
        else:
            default = prop.get("default")
            fields[key] = (
                py_type | None if py_type is not Any else Any,
                Field(default, description=desc),
            )

    safe_name = _NAME_SANITIZE.sub("_", model_name) or "ExternalArgs"
    return create_model(
        f"{safe_name}Args",
        __config__=ConfigDict(extra="allow"),
        **fields,
    )


# --------------------------------------------------------------------------
# 会话与注册
# --------------------------------------------------------------------------


class ExternalMCPBridge:
    """持有外部 server 会话，并把它们的工具注册进本地 registry。"""

    def __init__(self, configs: list[ExternalServer] | None = None) -> None:
        self._configs = configs if configs is not None else load_configs()
        self._sessions: dict[str, Any] = {}
        self._stacks: dict[str, Any] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._specs: list[ToolSpec] = []
        self._tools_by_server: dict[str, list[str]] = {}

    @property
    def registered(self) -> list[ToolSpec]:
        return list(self._specs)

    async def start(self, registry: Any, *, timeout: float = 15.0) -> list[ToolSpec]:
        """逐个连上外部 server 并注册工具；单个失败不影响其他。"""
        if not self._configs:
            return []

        for cfg in self._configs:
            try:
                await asyncio.wait_for(self._connect(cfg), timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "外部 MCP server '%s' 连接失败，已跳过：%s: %s",
                    cfg.name,
                    type(exc).__name__,
                    exc,
                )

        for cfg in self._configs:
            session = self._sessions.get(cfg.name)
            if session is None:
                continue
            try:
                listed = await asyncio.wait_for(session.list_tools(), timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                logger.warning("外部 MCP server '%s' 列工具失败：%s", cfg.name, exc)
                continue
            for tool in getattr(listed, "tools", []) or []:
                spec = self._build_spec(cfg.name, tool, registry)
                if spec is None:
                    continue
                try:
                    registry.register(spec)
                except ValueError as exc:  # 名字被占用
                    logger.warning("注册外部工具 %s 失败：%s", spec.name, exc)
                    continue
                self._specs.append(spec)
                self._tools_by_server.setdefault(cfg.name, []).append(spec.name)
            logger.info(
                "外部 MCP server '%s' 已接入：%s",
                cfg.name,
                ", ".join(self._tools_by_server.get(cfg.name, [])),
            )
        return list(self._specs)

    async def _connect(self, cfg: ExternalServer) -> None:
        from contextlib import AsyncExitStack

        from mcp import ClientSession

        stack = AsyncExitStack()
        if cfg.transport == "http":
            from mcp.client.streamable_http import streamablehttp_client

            read, write, _ = await stack.enter_async_context(
                streamablehttp_client(cfg.url)
            )
        else:
            from mcp.client.stdio import stdio_client

            read, write = await stack.enter_async_context(stdio_client(cfg.as_params()))

        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        self._stacks[cfg.name] = stack
        self._sessions[cfg.name] = session
        self._locks[cfg.name] = asyncio.Lock()

    def _build_spec(self, server: str, tool: Any, registry: Any) -> ToolSpec | None:
        raw_name = getattr(tool, "name", "") or ""
        if not raw_name:
            return None
        name = tool_name_for(server, raw_name)
        if name in registry:
            logger.warning("外部工具名与本地工具冲突，跳过：%s", name)
            return None

        schema = None
        for attr in ("input_schema", "inputSchema"):
            value = getattr(tool, attr, None)
            if isinstance(value, dict) and value:
                schema = value
                break

        model = args_model_from_schema(name, schema)

        async def _executor(args: BaseModel, _server: str = server, _tool: str = raw_name) -> Any:
            payload = args.model_dump(exclude_none=True)
            result = await self.call(_server, _tool, payload)
            if not result.ok:
                from app.tools.registry import ToolFailure

                raise ToolFailure(
                    result.error or "外部工具失败",
                    code=result.error_code or ToolErrorCode.UPSTREAM,
                    retryable=result.error_code in {ToolErrorCode.NETWORK, ToolErrorCode.TIMEOUT},
                )
            return result.data

        return ToolSpec(
            name=name,
            description=f"[{server}] {getattr(tool, 'description', '') or raw_name}",
            args_model=model,
            executor=_executor,
            timeout_seconds=60.0,
            max_retries=0,
            max_result_chars=20000,
            tags=("mcp", server),
        )

    async def call(self, server: str, tool: str, args: dict[str, Any]) -> ToolResult:
        session = self._sessions.get(server)
        if session is None:
            return ToolResult(
                ok=False, error=f"外部 MCP server '{server}' 未连接", error_code=ToolErrorCode.INTERNAL
            )
        lock = self._locks[server]
        try:
            async with lock:
                result = await asyncio.wait_for(
                    session.call_tool(tool, args), timeout=60.0
                )
        except asyncio.TimeoutError:
            return ToolResult(
                ok=False, error=f"外部工具 {server}/{tool} 超时", error_code=ToolErrorCode.TIMEOUT
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("外部工具 %s/%s 调用失败", server, tool)
            return ToolResult(
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
                error_code=ToolErrorCode.UPSTREAM,
            )

        from app.agent.mcp_client import _result_from_mcp

        return _result_from_mcp(result)

    async def close(self) -> None:
        for name, stack in list(self._stacks.items()):
            try:
                await stack.aclose()
            except Exception as exc:  # noqa: BLE001
                logger.warning("关闭外部 MCP server '%s' 时出错：%s", name, exc)
        self._stacks.clear()
        self._sessions.clear()
        self._locks.clear()


_bridge: ExternalMCPBridge | None = None


def bridge() -> ExternalMCPBridge | None:
    return _bridge


async def register_from_env(registry: Any) -> list[ToolSpec]:
    """应用启动时调用：把 ``MCP_SERVERS`` 里的工具注册进 registry。"""
    global _bridge
    configs = load_configs()
    if not configs:
        return []
    _bridge = ExternalMCPBridge(configs)
    specs = await _bridge.start(registry)
    logger.info("外部 MCP：共接入 %d 个工具", len(specs))
    return specs


async def shutdown() -> None:
    global _bridge
    if _bridge is not None:
        await _bridge.close()
        _bridge = None
