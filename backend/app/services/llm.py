"""统一 LLM Client（OpenAI 兼容协议）。

设计要点（对应 §4.9）：
- 只依赖 httpx，不引入 openai SDK —— 换端点就是换 base_url，行为可预测。
- 三种调用形态：
    1. ``chat()``            非流式，返回完整 message（含 tool_calls）
    2. ``stream()``          流式，逐字 yield 文本增量
    3. ``complete_structured()`` 结构化输出，自动在 json_schema 与
       「prompt 强约束 + 一次修复重试」之间降级
- 错误统一成 ``LLMError``，带 code / status / 可读中文 message，
  且 message 已过 redact（密钥不泄漏）。
- 超时与重试：连接错误、429、5xx 重试；4xx（除 429）不重试，直接报错。

CLI 自检：
    python -m app.services.llm --check
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Literal

import httpx

from app.config import get_settings
from app.services.masking import install_log_filter, mask_secret, redact
from app.services.providers import get_preset
from app.services.tls import get_ssl_context

logger = logging.getLogger(__name__)
install_log_filter()


# --------------------------------------------------------------------------
# 数据契约
# --------------------------------------------------------------------------


@dataclass(slots=True)
class LLMConfig:
    """一次调用所用的模型配置快照。run 创建时会被快照进 runs 表。"""

    provider: str = "agnes"
    base_url: str = "https://apihub.agnes-ai.com/v1"
    api_key: str = ""
    model: str = "agnes-2.5-flash"
    temperature: float = 0.3
    max_tokens: int = 4096
    supports_tool_calling: bool = True
    supports_json_schema: bool = True
    is_reasoning: bool = True
    timeout_seconds: float = 120.0
    max_retries: int = 2

    @classmethod
    def from_env(cls, *, fast: bool = False) -> "LLMConfig":
        s = get_settings()
        provider = s.default_provider
        preset = get_preset(provider)
        cfg = cls(
            provider=provider,
            base_url=s.default_base_url or preset.base_url,
            api_key=s.default_api_key,
            model=s.default_model or preset.default_model,
            temperature=s.default_temperature,
            max_tokens=s.default_max_tokens,
            supports_tool_calling=preset.supports_tool_calling,
            supports_json_schema=preset.supports_json_schema,
            is_reasoning=preset.is_reasoning,
            timeout_seconds=s.llm_timeout_seconds,
            max_retries=s.llm_max_retries,
        )
        if fast and s.fast_model:
            cfg.model = s.fast_model
            cfg.api_key = s.fast_api_key or cfg.api_key
        # 推理模型的 max_tokens 必须够大，否则被 reasoning 吃光（§4.9.1）
        if cfg.is_reasoning and cfg.max_tokens < 1024:
            cfg.max_tokens = 1024
        return cfg

    def snapshot(self) -> dict[str, Any]:
        """落库/评测用的快照 —— **绝不含 api_key 明文**。"""
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "supports_tool_calling": self.supports_tool_calling,
            "supports_json_schema": self.supports_json_schema,
            "is_reasoning": self.is_reasoning,
        }

    def masked_key(self) -> str:
        return mask_secret(self.api_key)


@dataclass(slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.reasoning_tokens += other.reasoning_tokens
        self.total_tokens += other.total_tokens

    def as_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # 原始 JSON 字符串，交给调用方解析

    def parsed_args(self) -> dict[str, Any]:
        try:
            v = json.loads(self.arguments or "{}")
            return v if isinstance(v, dict) else {}
        except json.JSONDecodeError:
            return {}


@dataclass(slots=True)
class ChatResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    reasoning: str = ""
    finish_reason: str = "stop"
    model: str = ""
    usage: Usage = field(default_factory=Usage)
    latency_ms: int = 0

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)


class LLMError(Exception):
    """统一 LLM 异常。message 已脱敏，可直接进事件流/日志。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "llm_error",
        status: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(redact(message))
        self.code = code
        self.status = status
        self.retryable = retryable
        self.message = redact(message)


#: 「不是模型不会，而是连不上」的错误码。
#: 这类失败必须和「模型能力不足」区分开：前者该标 run 失败（或重试），
#: 后者才是研究质量问题。实测一次端点评测里 3 道题在 150s 内空跑，
#: run 却记成 completed —— 用户只会看到一份空报告。
INFRA_ERROR_CODES = frozenset(
    {"connect_error", "read_timeout", "http_error", "rate_limited", "server_error"}
)

_INFRA_TEXT_HINTS = (
    "无法连接",
    "connection",
    "timed out",
    "timeout",
    "connection reset",
    "temporarily unavailable",
)


def is_infra_error(err: object) -> bool:
    """判断一个异常（或错误文本）是不是「基础设施层」失败。"""
    if isinstance(err, LLMError):
        return err.code in INFRA_ERROR_CODES
    text = str(err or "").lower()
    return any(hint in text for hint in _INFRA_TEXT_HINTS)


class JSONSchemaUnsupported(LLMError):
    """模型/端点不支持 response_format=json_schema，需降级。"""

    def __init__(self, message: str = "provider does not support json_schema") -> None:
        super().__init__(message, code="json_schema_unsupported", retryable=False)


class _TruncatedOutput(Exception):
    """内部信号：输出因 max_tokens 被截断（finish_reason=length）。

    不上抛给业务层 —— comp 结构化输出的外层会扩大预算重试。
    """


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------


def _retry_delay(err: LLMError | None, attempt: int) -> float:
    """重试等待时长。

    429（限流）要单独处理：免费额度的限流窗口通常按分钟计，
    1.5s/3s 这种网络型退避根本等不到恢复，只会白白失败掉整条任务。
    实测 Agnes 免费档在连续多轮研究时会触发 429，两个任务因此失败。
    """
    if err is not None and getattr(err, "code", "") == "rate_limited":
        # 5s → 15s → 30s（指数退避，封顶 30s）
        return min(30.0, 5.0 * (3**attempt))
    return 1.5 * (attempt + 1)


class LLMClient:
    """一个 run 一个实例即可；内部不持有连接（每次请求建 client 更省心）。"""

    def __init__(self, config: LLMConfig | None = None) -> None:
        self.config = config or LLMConfig.from_env()
        self._json_schema_broken = False  # 一旦探测到不支持，本实例后续都走降级

    # -- 底层请求 ---------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.config.api_key:
            h["Authorization"] = f"Bearer {self.config.api_key}"
        return h

    def _url(self, path: str = "/chat/completions") -> str:
        return self.config.base_url.rstrip("/") + path

    @staticmethod
    def _parse_usage(raw: dict | None) -> Usage:
        if not raw:
            return Usage()
        details = raw.get("completion_tokens_details") or {}
        return Usage(
            prompt_tokens=int(raw.get("prompt_tokens") or 0),
            completion_tokens=int(raw.get("completion_tokens") or 0),
            reasoning_tokens=int(details.get("reasoning_tokens") or 0),
            total_tokens=int(raw.get("total_tokens") or 0),
        )

    @staticmethod
    def _error_from_response(status: int, body: str) -> LLMError:
        # 尽量把服务端的可读原因挖出来
        detail = body
        try:
            obj = json.loads(body)
            err = obj.get("error") if isinstance(obj, dict) else None
            if isinstance(err, dict):
                detail = err.get("message") or err.get("code") or body
            elif isinstance(err, str):
                detail = err
        except (json.JSONDecodeError, TypeError):
            pass

        detail = redact(detail, max_len=200)
        if status == 401:
            return LLMError(f"鉴权失败（401）：API Key 无效或已过期。{detail}", code="auth_failed", status=status)
        if status == 403:
            return LLMError(f"无权限（403）：{detail}", code="forbidden", status=status)
        if status == 404:
            return LLMError(f"端点不存在（404）：请检查 base_url 是否正确。{detail}", code="not_found", status=status)
        if status == 429:
            return LLMError(f"触发限流（429）：{detail}", code="rate_limited", status=status, retryable=True)
        if status >= 500:
            return LLMError(f"服务端错误（{status}）：{detail}", code="server_error", status=status, retryable=True)
        return LLMError(f"请求被拒绝（{status}）：{detail}", code="bad_request", status=status)

    async def _post(
        self,
        payload: dict[str, Any],
        *,
        stream: bool = False,
    ) -> httpx.Response:
        """带重试的 POST。流式时返回未读取的 Response（由调用方 aiter）。

        420/429 限流单独给更长的重试预算：免费档在连续多轮研究时必然触发，
        用网络型退避（1.5s/3s）等不到恢复，会让整条研究任务白白失败。
        """
        last_err: LLMError | None = None
        attempts = max(1, self.config.max_retries + 1)
        timeout = httpx.Timeout(self.config.timeout_seconds, connect=15.0)
        attempt = 0

        while attempt < attempts:
            try:
                client = httpx.AsyncClient(
                    timeout=timeout, follow_redirects=True, verify=get_ssl_context()
                )
                if stream:
                    req = client.build_request(
                        "POST", self._url(), headers=self._headers(), json=payload
                    )
                    resp = await client.send(req, stream=True)
                else:
                    resp = await client.post(
                        self._url(), headers=self._headers(), json=payload
                    )
                    await client.aclose()

                if resp.status_code >= 400:
                    body = await resp.aread() if stream else resp.content
                    if stream:
                        await resp.aclose()
                    err = self._error_from_response(
                        resp.status_code, body.decode("utf-8", "replace")
                    )
                    if err.retryable and attempt < attempts - 1:
                        last_err = err
                        attempt += 1
                        await asyncio.sleep(_retry_delay(err, attempt - 1))
                        continue
                    if err.code == "rate_limited" and attempts < 8:
                        # 限流：再给自己争取几次机会（总预算封顶 8 次尝试）
                        attempts += 1
                        last_err = err
                        attempt += 1
                        delay = _retry_delay(err, attempt - 1)
                        logger.warning(
                            "触发限流，%.0fs 后重试（第 %d 次）", delay, attempt
                        )
                        await asyncio.sleep(delay)
                        continue
                    raise err
                return resp

            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_err = LLMError(
                    f"无法连接 {self.config.base_url}：{exc}。请检查网络/代理/base_url。",
                    code="connect_error",
                    retryable=True,
                )
            except httpx.ReadTimeout as exc:
                last_err = LLMError(
                    f"读取超时（{self.config.timeout_seconds:.0f}s）：{exc}",
                    code="read_timeout",
                    retryable=True,
                )
            except httpx.HTTPError as exc:
                last_err = LLMError(f"HTTP 异常：{exc}", code="http_error", retryable=True)

            attempt += 1
            if attempt < attempts:
                await asyncio.sleep(_retry_delay(last_err, attempt - 1))

        raise last_err or LLMError("未知网络错误", code="unknown")

    # -- 非流式 -----------------------------------------------------------

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> ChatResult:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature if temperature is None else temperature,
            "max_tokens": self.config.max_tokens if max_tokens is None else max_tokens,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if response_format:
            payload["response_format"] = response_format
        if extra_body:
            payload.update(extra_body)

        started = time.perf_counter()
        resp = await self._post(payload)
        latency_ms = int((time.perf_counter() - started) * 1000)

        try:
            data = resp.json()
        except json.JSONDecodeError as exc:
            raise LLMError(
                f"响应不是合法 JSON：{redact(resp.text, max_len=200)}", code="bad_response"
            ) from exc

        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"响应缺少 choices：{redact(json.dumps(data)[:200])}", code="bad_response")

        msg = choices[0].get("message") or {}
        raw_calls = msg.get("tool_calls") or []
        tool_calls = [
            ToolCall(
                id=c.get("id") or f"call_{i}",
                name=(c.get("function") or {}).get("name", ""),
                arguments=(c.get("function") or {}).get("arguments") or "{}",
            )
            for i, c in enumerate(raw_calls)
        ]

        return ChatResult(
            content=msg.get("content") or "",
            tool_calls=tool_calls,
            reasoning=msg.get("reasoning_content") or "",
            finish_reason=choices[0].get("finish_reason") or "stop",
            model=data.get("model") or self.config.model,
            usage=self._parse_usage(data.get("usage")),
            latency_ms=latency_ms,
        )

    # -- 流式 -------------------------------------------------------------

    async def stream(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        yield_reasoning: bool = False,
    ) -> AsyncIterator[tuple[str, str]]:
        """逐块 yield ``(kind, text)``，kind ∈ {"content", "reasoning"}。

        流式场景不返回 tool_calls（工具调用走非流式 ``chat``，语义更清晰）。
        """
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature if temperature is None else temperature,
            "max_tokens": self.config.max_tokens if max_tokens is None else max_tokens,
            "stream": True,
        }
        resp = await self._post(payload, stream=True)
        try:
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    obj = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                reasoning = delta.get("reasoning_content")
                if reasoning and yield_reasoning:
                    yield "reasoning", reasoning
                content = delta.get("content")
                if content:
                    yield "content", content
        finally:
            await resp.aclose()

    async def stream_text(self, messages: list[dict[str, Any]], **kwargs: Any) -> AsyncIterator[str]:
        async for kind, text in self.stream(messages, **kwargs):
            if kind == "content":
                yield text

    # -- 结构化输出 -------------------------------------------------------

    #: 结构化输出被截断时，单次调用预算的上限
    MAX_STRUCTURED_TOKENS = 16384

    async def complete_structured(
        self,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
        *,
        schema_name: str = "Output",
        max_repair_retries: int = 1,
        max_tokens: int | None = None,
        max_escalations: int = 2,
    ) -> dict[str, Any]:
        """结构化输出，带三层降级（§4.9.4）。

        1. ``response_format={"type":"json_schema"}``（模型支持时最优）
        2. prompt 强约束 + 一次修复重试（模型不支持 json_schema 时）
        3. **输出被截断时自动扩大预算重试**

        ``max_tokens`` 是按调用类型给的基准预算（澄清/验证只需小 JSON，
        不该继承全局上限——推理模型会按上限猛写 reasoning，单次调用能拖到 2 分钟）。

        第 3 层是实测加上的：推理模型的 reasoning token 计入 completion_tokens，
        基准预算被 reasoning 吃光后 JSON 只写了一半（`finish_reason=length`），
        表现为「模型输出 JSON 解析失败」。这不该让整条流水线降级，
        自动加倍预算重试即可。
        """
        use_schema = self.config.supports_json_schema and not self._json_schema_broken
        budget = max_tokens
        last_err: Exception | None = None

        for round_idx in range(max_escalations + 1):
            try:
                return await self._structured_once(
                    messages,
                    schema,
                    schema_name=schema_name,
                    max_repair_retries=max_repair_retries,
                    budget=budget,
                    use_schema=use_schema,
                )
            except _TruncatedOutput as exc:
                last_err = exc
                current = budget or self.config.max_tokens
                nxt = min(self.MAX_STRUCTURED_TOKENS, max(current * 2, 2048))
                if round_idx >= max_escalations or nxt <= current:
                    logger.error(
                        "结构化输出连续被截断（预算 %s），放弃并上抛", current
                    )
                    raise LLMError(
                        f"模型输出被截断，扩大预算到 {nxt} 仍不足：{exc}",
                        code="output_truncated",
                    ) from exc
                logger.warning(
                    "输出被截断（finish_reason=length，预算 %s），扩大到 %s 重试",
                    current,
                    nxt,
                )
                budget = nxt
                continue

        raise LLMError(f"结构化输出失败：{last_err}", code="structured_failed")

    async def _structured_once(
        self,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
        *,
        schema_name: str,
        max_repair_retries: int,
        budget: int | None,
        use_schema: bool,
    ) -> dict[str, Any]:
        """单轮尝试（内部用，截断时抛 _TruncatedOutput 交由外层升预算）。"""
        if use_schema:
            try:
                result = await self.chat(
                    messages,
                    max_tokens=budget,
                    response_format={
                        "type": "json_schema",
                        "json_schema": {
                            "name": schema_name,
                            "strict": True,
                            "schema": schema,
                        },
                    },
                )
                if result.finish_reason == "length":
                    raise _TruncatedOutput(
                        f"content_len={len(result.content)} budget={budget}"
                    )
                return self._extract_json(result.content)
            except JSONSchemaUnsupported:
                self._json_schema_broken = True
                logger.warning(
                    "provider %s 不支持 json_schema，降级为 prompt 约束模式",
                    self.config.provider,
                )
            except LLMError as exc:
                # 有些端点用 400 表达「不认识 response_format」
                if exc.status == 400 and "response_format" in exc.message:
                    self._json_schema_broken = True
                    logger.warning("端点拒绝 response_format，降级为 prompt 约束模式")
                else:
                    raise

        # 路径 B：prompt 强约束
        schema_text = json.dumps(schema, ensure_ascii=False, indent=2)
        guarded = [
            *messages,
            {
                "role": "system",
                "content": (
                    "你只能输出一个 JSON 对象，不要输出 markdown 代码块、不要输出任何解释文字。\n"
                    f"必须严格符合下面的 JSON Schema：\n{schema_text}"
                ),
            },
        ]
        last_raw = ""
        for attempt in range(max_repair_retries + 1):
            result = await self.chat(guarded, temperature=0.0, max_tokens=budget)
            if result.finish_reason == "length":
                raise _TruncatedOutput(f"content_len={len(result.content)} budget={budget}")
            last_raw = result.content
            try:
                return self._extract_json(last_raw)
            except LLMError:
                if attempt < max_repair_retries:
                    guarded = [
                        *guarded,
                        {"role": "assistant", "content": last_raw},
                        {
                            "role": "user",
                            "content": "上面的输出不是合法 JSON 或不符合 Schema。请只输出合法 JSON 对象，重来一次。",
                        },
                    ]
        raise JSONSchemaUnsupported(
            f"两次尝试仍未产出合法 JSON（最后一次：{redact(last_raw, max_len=160)}）"
        )

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any]:
        """容忍 ```json 包裹、前后废话、以及尾随逗号。"""
        raw = (text or "").strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1] if "```" in raw[3:] else raw[3:]
            if raw.lower().startswith("json"):
                raw = raw[4:]
            raw = raw.strip()
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            start, end = raw.find("{"), raw.rfind("}")
            if start == -1 or end <= start:
                raise LLMError(
                    f"模型输出不是 JSON：{redact(text, max_len=160)}", code="json_parse_error"
                ) from None
            try:
                obj = json.loads(raw[start : end + 1])
            except json.JSONDecodeError as exc:
                raise LLMError(
                    f"模型输出 JSON 解析失败：{redact(text, max_len=160)}", code="json_parse_error"
                ) from exc
        if not isinstance(obj, dict):
            raise LLMError("模型输出的 JSON 顶层不是对象", code="json_parse_error")
        return obj

    # -- 连通性测试 -------------------------------------------------------

    async def test_connection(self) -> dict[str, Any]:
        """§4.9.1：发一条 ping，返回是否连通 / 首 token 延迟 / 服务端模型名 / 错误原文。

        **不抛异常** —— 失败也是一种可返回的结果，前端要能直接渲染。
        """
        started = time.perf_counter()
        try:
            resp = await self._post(
                {
                    "model": self.config.model,
                    "messages": [{"role": "user", "content": "ping"}],
                    "max_tokens": 16,
                    "stream": True,
                    "temperature": 0,
                },
                stream=True,
            )
        except LLMError as exc:
            return {
                "ok": False,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "model_echo": None,
                "error": redact(exc.message, max_len=200),
                "error_code": exc.code,
            }

        first_token_ms: int | None = None
        model_echo: str | None = None
        try:
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    obj = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                model_echo = obj.get("model") or model_echo
                choices = obj.get("choices") or []
                if choices:
                    delta = choices[0].get("delta") or {}
                    if delta.get("content") or delta.get("reasoning_content"):
                        if first_token_ms is None:
                            first_token_ms = int((time.perf_counter() - started) * 1000)
                        break
        except LLMError as exc:
            return {
                "ok": False,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "model_echo": model_echo,
                "error": redact(exc.message, max_len=200),
                "error_code": exc.code,
            }
        finally:
            await resp.aclose()

        return {
            "ok": True,
            "latency_ms": first_token_ms
            if first_token_ms is not None
            else int((time.perf_counter() - started) * 1000),
            "model_echo": model_echo or self.config.model,
            "error": None,
            "error_code": None,
        }


# --------------------------------------------------------------------------
# CLI: python -m app.services.llm --check / --ask "..." / --stream "..."
# --------------------------------------------------------------------------


async def _cli_check(cfg: LLMConfig) -> int:
    print("=" * 62)
    print("LLM 启动自检")
    print("=" * 62)
    print(f"provider   : {cfg.provider}")
    print(f"base_url   : {cfg.base_url}")
    print(f"model      : {cfg.model}")
    print(f"api_key    : {cfg.masked_key() or '(未配置)'}")
    print(f"temperature: {cfg.temperature}")
    print(f"max_tokens : {cfg.max_tokens}")
    print(
        "capability : "
        f"tool_calling={cfg.supports_tool_calling} "
        f"json_schema={cfg.supports_json_schema} "
        f"reasoning={cfg.is_reasoning}"
    )
    print("-" * 62)

    if not cfg.api_key:
        print("[FAIL] 未配置 api_key：请复制 .env.example 为 .env 并填写 DEFAULT_API_KEY")
        return 2

    result = await LLMClient(cfg).test_connection()
    if result["ok"]:
        print(f"[OK]   连通 | 首 token {result['latency_ms']} ms | 服务端模型 {result['model_echo']}")
        return 0
    print(f"[FAIL] {result.get('error_code')} | {result['error']}")
    return 1


async def _cli_ask(prompt: str, *, stream: bool, fast: bool) -> int:
    client = LLMClient(LLMConfig.from_env(fast=fast))
    messages = [{"role": "user", "content": prompt}]
    if stream:
        async for chunk in client.stream_text(messages):
            print(chunk, end="", flush=True)
        print()
    else:
        result = await client.chat(messages)
        print(result.content)
        print(f"\n--- tokens: {result.usage.as_dict()} | {result.latency_ms} ms", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    # Windows 控制台默认 GBK，掩码里的 • 与中文都会炸；强制 UTF-8 输出。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(prog="app.services.llm", description="LLM 客户端自检与单轮问答")
    parser.add_argument("--check", action="store_true", help="打印 provider / 连通性 / 延迟")
    parser.add_argument("--ask", metavar="PROMPT", help="单轮问答（非流式）")
    parser.add_argument("--stream", metavar="PROMPT", help="单轮问答（流式逐字打印）")
    parser.add_argument("--fast", action="store_true", help="使用 fast 辅助模型")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if args.check:
        return asyncio.run(_cli_check(LLMConfig.from_env(fast=args.fast)))
    if args.stream:
        return asyncio.run(_cli_ask(args.stream, stream=True, fast=args.fast))
    if args.ask:
        return asyncio.run(_cli_ask(args.ask, stream=False, fast=args.fast))
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
