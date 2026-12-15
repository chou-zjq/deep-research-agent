"""工具注册表（L3）。

每个工具 = 名字 + 描述 + Pydantic 入参 schema + 异步执行器 + 元数据
（超时、重试、结果截断上限）。

统一在这里做四件事，避免每个工具各写一套：
  1. 参数校验（Pydantic）—— 非法参数直接拒绝，不把脏数据发给执行器
  2. 超时              —— asyncio.wait_for，超时变成结构化错误
  3. 重试              —— 只对「可重试」错误（网络/5xx）重试
  4. 结果截断          —— 大网页正文不进 prompt，超出上限保留头尾

错误统一为 ToolResult(ok=False, error_code=..., error=...)，**永不外抛**，
这样单个工具失败只降级该步，不炸整个 run（§4.6 / §10）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, TypeVar

from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


# --------------------------------------------------------------------------
# 结果与错误
# --------------------------------------------------------------------------


class ToolErrorCode:
    INVALID_ARGS = "invalid_args"
    TIMEOUT = "timeout"
    NETWORK = "network"
    RATE_LIMITED = "rate_limited"
    NOT_FOUND = "not_found"
    BLOCKED = "blocked"
    UPSTREAM = "upstream"
    INTERNAL = "internal"


@dataclass(slots=True)
class ToolResult:
    ok: bool
    data: Any = None
    error: str | None = None
    error_code: str | None = None
    latency_ms: int = 0
    attempts: int = 1
    truncated: bool = False
    meta: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "data": self.data,
            "error": self.error,
            "error_code": self.error_code,
            "latency_ms": self.latency_ms,
            "attempts": self.attempts,
            "truncated": self.truncated,
            "meta": self.meta,
        }

    def to_text(self, *, max_chars: int = 4000) -> str:
        """给 LLM 看的扁平文本。失败时也要给模型可读信息，它才知道该换招。"""
        if not self.ok:
            return f"[工具失败:{self.error_code}] {self.error}"
        text, _ = truncate_text(_render_data(self.data), max_chars=max_chars)
        return text


def _render_data(data: Any) -> str:
    import json

    if isinstance(data, str):
        return data
    try:
        return json.dumps(data, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(data)


def truncate_text(text: str, *, max_chars: int) -> tuple[str, bool]:
    """超长文本保留头尾（头 70% / 尾 20%），中间标注省略量。

    只保留头会丢掉结论，只保留尾会丢掉标题与作者 —— 两头都留信息密度最高。
    """
    if len(text) <= max_chars:
        return text, False
    head_len = int(max_chars * 0.7)
    tail_len = int(max_chars * 0.2)
    omitted = len(text) - head_len - tail_len
    return (
        f"{text[:head_len]}\n\n…[已截断 {omitted} 字符]…\n\n{text[-tail_len:]}",
        True,
    )


# --------------------------------------------------------------------------
# 工具定义
# --------------------------------------------------------------------------


@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    executor: Callable[[Any], Awaitable[Any]]
    timeout_seconds: float = 20.0
    max_retries: int = 0
    max_result_chars: int = 6000
    tags: tuple[str, ...] = ()

    def json_schema(self) -> dict[str, Any]:
        """OpenAI tools 数组里的一项。"""
        schema = self.args_model.model_json_schema()
        # OpenAI 不接受 $defs/title 之外的顶层包装，做最小清洗
        schema.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": schema,
            },
        }

    def param_schema(self) -> dict[str, Any]:
        """给前端/文档看的裸 JSON Schema。"""
        schema = self.args_model.model_json_schema()
        schema.pop("title", None)
        return schema


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    # -- 注册 -------------------------------------------------------------

    def register(self, spec: ToolSpec) -> ToolSpec:
        if spec.name in self._tools:
            raise ValueError(f"工具重名：{spec.name}")
        self._tools[spec.name] = spec
        return spec

    def tool(
        self,
        *,
        name: str,
        description: str,
        timeout_seconds: float = 20.0,
        max_retries: int = 0,
        max_result_chars: int = 6000,
        tags: tuple[str, ...] = (),
    ) -> Callable[[type[T]], Callable[[Callable[[T], Awaitable[Any]]], Callable[[T], Awaitable[Any]]]]:
        """装饰器写法：把 Pydantic 模型当作 args_model。"""

        def wrap_args_model(args_model: type[T]):
            def wrap_fn(fn: Callable[[T], Awaitable[Any]]):
                self.register(
                    ToolSpec(
                        name=name,
                        description=description,
                        args_model=args_model,
                        executor=fn,
                        timeout_seconds=timeout_seconds,
                        max_retries=max_retries,
                        max_result_chars=max_result_chars,
                        tags=tags,
                    )
                )
                return fn

            return wrap_fn

        return wrap_args_model

    # -- 查询 -------------------------------------------------------------

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def openai_tools(self, *, only: list[str] | None = None) -> list[dict[str, Any]]:
        keys = only if only is not None else self.names()
        out: list[dict[str, Any]] = []
        for k in keys:
            spec = self._tools.get(k)
            if spec is None:
                raise KeyError(f"未注册的工具：{k}")
            out.append(spec.json_schema())
        return out

    def export_schemas(self) -> dict[str, Any]:
        """枚举并导出全部 JSON Schema（L3 验收：工具可枚举并导出）。"""
        return {
            "count": len(self._tools),
            "tools": [
                {
                    "name": s.name,
                    "description": s.description,
                    "parameters": s.param_schema(),
                    "timeout_seconds": s.timeout_seconds,
                    "max_retries": s.max_retries,
                    "max_result_chars": s.max_result_chars,
                    "tags": list(s.tags),
                }
                for s in (self._tools[k] for k in self.names())
            ],
        }

    # -- 执行 -------------------------------------------------------------

    async def execute(self, name: str, raw_args: dict[str, Any] | str | None) -> ToolResult:
        """统一执行入口。**永不抛异常** —— 所有失败都变成 ToolResult(ok=False)。"""
        started = time.perf_counter()

        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(
                ok=False,
                error=f"未知工具 '{name}'。可用工具：{', '.join(self.names())}",
                error_code=ToolErrorCode.INVALID_ARGS,
                latency_ms=0,
            )

        # 1) 参数解析 + 校验
        import json

        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args or "{}")
            except json.JSONDecodeError as exc:
                return ToolResult(
                    ok=False,
                    error=f"参数不是合法 JSON：{exc.msg}",
                    error_code=ToolErrorCode.INVALID_ARGS,
                )
        if raw_args is None:
            raw_args = {}
        if not isinstance(raw_args, dict):
            return ToolResult(
                ok=False,
                error=f"参数必须是 JSON 对象，收到 {type(raw_args).__name__}",
                error_code=ToolErrorCode.INVALID_ARGS,
            )

        try:
            args = spec.args_model.model_validate(raw_args)
        except ValidationError as exc:
            return ToolResult(
                ok=False,
                error=_format_validation_error(exc),
                error_code=ToolErrorCode.INVALID_ARGS,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )

        # 2) 执行 + 超时 + 重试
        attempts = 0
        last: ToolResult | None = None
        for attempt in range(spec.max_retries + 1):
            attempts = attempt + 1
            try:
                data = await asyncio.wait_for(
                    spec.executor(args), timeout=spec.timeout_seconds
                )
                truncated = False
                if isinstance(data, str) and len(data) > spec.max_result_chars:
                    data, truncated = truncate_text(data, max_chars=spec.max_result_chars)
                return ToolResult(
                    ok=True,
                    data=data,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    attempts=attempts,
                    truncated=truncated,
                )
            except asyncio.TimeoutError:
                last = ToolResult(
                    ok=False,
                    error=f"工具 {name} 超时（{spec.timeout_seconds:.0f}s）",
                    error_code=ToolErrorCode.TIMEOUT,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    attempts=attempts,
                )
                # 超时不重试：重试只会让用户再等一个 timeout
                break
            except ToolFailure as exc:
                last = ToolResult(
                    ok=False,
                    error=exc.message,
                    error_code=exc.code,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    attempts=attempts,
                )
                if not exc.retryable:
                    break
                if attempt < spec.max_retries:
                    await asyncio.sleep(1.0 * (attempt + 1))
            except Exception as exc:  # noqa: BLE001
                logger.exception("工具 %s 未捕获异常", name)
                last = ToolResult(
                    ok=False,
                    error=f"工具内部错误：{type(exc).__name__}: {exc}",
                    error_code=ToolErrorCode.INTERNAL,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    attempts=attempts,
                )
                break

        assert last is not None
        return last


class ToolFailure(Exception):
    """工具内部主动抛出的、带错误码的失败（比裸 Exception 信息量大）。"""

    def __init__(self, message: str, *, code: str = ToolErrorCode.INTERNAL, retryable: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.retryable = retryable


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ()))
        parts.append(f"{loc}: {err.get('msg')}")
    return "参数校验失败 → " + "; ".join(parts)


# 全局默认注册表（工具模块 import 时自动注册）
registry = ToolRegistry()
