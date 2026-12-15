"""防跑飞 Guard（§10）。

六道闸，触顶一律产生 ``error`` 事件并优雅收尾，**不静默截断**：
1. max_steps        —— LLM 轮数
2. max_tool_calls   —— 工具调用总次数
3. 单工具超时        —— 由 ToolSpec.timeout_seconds 负责
4. run 总时长预算    —— 到点主动中止
5. 相同 (tool, args) 去重
6. token 预算上限
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


class GuardExceeded(Exception):
    """触顶。message 直接给用户看，所以要写清楚「哪个闸、上限多少、现在多少」。"""

    def __init__(self, code: str, message: str, *, limit: Any = None, actual: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.limit = limit
        self.actual = actual

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "limit": self.limit,
            "actual": self.actual,
        }


@dataclass
class Guard:
    max_steps: int = 40
    max_tool_calls: int = 60
    max_duration_seconds: float = 900.0
    max_tokens: int = 400_000

    steps: int = 0
    tool_calls: int = 0
    tokens: int = 0
    started_at: float = field(default_factory=time.monotonic)

    _seen_calls: set[tuple[str, str]] = field(default_factory=set)

    # -- 计数 -------------------------------------------------------------

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at

    def tick_step(self) -> None:
        self.steps += 1
        if self.steps > self.max_steps:
            raise GuardExceeded(
                "max_steps",
                f"已达到最大步数上限（{self.max_steps} 步），主动收尾以免无限循环。",
                limit=self.max_steps,
                actual=self.steps,
            )
        self._check_duration()

    def tick_tool_call(self, name: str, args_key: str) -> None:
        self.tool_calls += 1
        if self.tool_calls > self.max_tool_calls:
            raise GuardExceeded(
                "max_tool_calls",
                f"工具调用次数已达上限（{self.max_tool_calls} 次），主动收尾。",
                limit=self.max_tool_calls,
                actual=self.tool_calls,
            )
        self._check_duration()

    def add_tokens(self, n: int) -> None:
        self.tokens += max(0, n)
        if self.tokens > self.max_tokens:
            raise GuardExceeded(
                "token_budget",
                f"token 消耗已达预算上限（{self.max_tokens}），主动收尾。",
                limit=self.max_tokens,
                actual=self.tokens,
            )

    def _check_duration(self) -> None:
        if self.elapsed() > self.max_duration_seconds:
            raise GuardExceeded(
                "timeout",
                f"运行时长已达上限（{self.max_duration_seconds:.0f}s），主动收尾。",
                limit=self.max_duration_seconds,
                actual=round(self.elapsed(), 1),
            )

    # -- 去重 -------------------------------------------------------------

    def is_duplicate(self, name: str, args_key: str) -> bool:
        key = (name, args_key)
        if key in self._seen_calls:
            return True
        self._seen_calls.add(key)
        return False

    def reset_duplicates(self) -> None:
        """回环重研时允许重新调用同样的工具（语境已变）。"""
        self._seen_calls.clear()

    # -- 快照 -------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        return {
            "steps": self.steps,
            "max_steps": self.max_steps,
            "tool_calls": self.tool_calls,
            "max_tool_calls": self.max_tool_calls,
            "tokens": self.tokens,
            "max_tokens": self.max_tokens,
            "elapsed_seconds": round(self.elapsed(), 1),
            "max_duration_seconds": self.max_duration_seconds,
        }
