"""事件信封 v1（§4.6）—— 前后端唯一契约。

冻结约定：**字段只增不改**；新增能力用新 ``type``，不改字段语义。

    {
      "seq": 42,
      "run_id": "r_01JABCD",
      "ts": "2026-10-27T20:22:15.123+08:00",
      "type": "tool_call",
      "node": "researcher",
      "status": "running",
      "duration_ms": null,
      "payload": {}
    }
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

EVENT_TYPES = (
    "run_started",
    "clarification_asked",
    "clarification_answered",
    "clarification_timeout",
    "plan_created",
    "plan_updated",
    "task_started",
    "task_finished",
    "tool_call",
    "tool_result",
    "evidence_added",
    "verification",
    "memory_updated",
    "artifact_updated",
    "interrupt_received",
    "steer_applied",
    "report_delta",
    "token_usage",
    "infra_error",
    "run_finished",
    "error",
)

EventType = Literal[
    "run_started",
    "clarification_asked",
    "clarification_answered",
    "clarification_timeout",
    "plan_created",
    "plan_updated",
    "task_started",
    "task_finished",
    "tool_call",
    "tool_result",
    "evidence_added",
    "verification",
    "memory_updated",
    "artifact_updated",
    "interrupt_received",
    "steer_applied",
    "report_delta",
    "token_usage",
    "infra_error",
    "run_finished",
    "error",
]

NODE_NAMES = (
    "clarify",
    "planner",
    "researcher",
    "verifier",
    "reporter",
    "runtime",
)


def new_run_id() -> str:
    """r_ + 12 位十六进制，够短好读，冲突概率可忽略（单机单用户）。"""
    return f"r_{uuid.uuid4().hex[:12]}"


def now_iso() -> str:
    """带本地时区偏移的 ISO 时间（前端要直接显示，不猜时区）。"""
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass(slots=True)
class Event:
    seq: int
    run_id: str
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    node: str | None = None
    status: str | None = None
    duration_ms: int | None = None
    ts: str = field(default_factory=now_iso)

    def as_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "run_id": self.run_id,
            "ts": self.ts,
            "type": self.type,
            "node": self.node,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "payload": self.payload,
        }

    def to_sse(self) -> str:
        """SSE 帧：``id`` 用于 Last-Event-ID 重连补发。"""
        return (
            f"id: {self.seq}\n"
            f"event: {self.type}\n"
            f"data: {json.dumps(self.as_dict(), ensure_ascii=False)}\n\n"
        )

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), ensure_ascii=False)


class EventBus:
    """进程内事件总线：为每个 run 维护一个 asyncio.Queue + 内存回放缓冲。

    - ``emit``   写入队列并分配自增 seq（seq 连续无洞，§6 验收要求）
    - ``stream`` 供 SSE 消费；支持 ``last_event_id`` 补发
    - ``history`` 供「刷新页面恢复」与「断线重连」使用

    L8 会把每个事件同时落 SQLite ``events`` 表；此处先保证单进程语义正确。
    """

    def __init__(self, *, replay_limit: int = 2000) -> None:
        import asyncio

        self._queues: dict[str, "asyncio.Queue[Event | None]"] = {}
        self._history: dict[str, list[Event]] = {}
        self._seq: dict[str, int] = {}
        self._replay_limit = replay_limit
        # 落库回调（L8 注入）：签名 (event) -> None。为 None 时纯内存。
        self._persist: Any = None

    def set_persister(self, fn: Any) -> None:
        """注入持久化函数。L8 之后所有事件同时写 SQLite ``events`` 表。"""
        self._persist = fn

    # -- 写入 -------------------------------------------------------------

    def ensure(self, run_id: str) -> None:
        import asyncio

        if run_id not in self._queues:
            self._queues[run_id] = asyncio.Queue()
            self._history[run_id] = []
            self._seq[run_id] = 0

    def next_seq(self, run_id: str) -> int:
        self.ensure(run_id)
        self._seq[run_id] += 1
        return self._seq[run_id]

    def emit(
        self,
        run_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        node: str | None = None,
        status: str | None = None,
        duration_ms: int | None = None,
    ) -> Event:
        self.ensure(run_id)
        event = Event(
            seq=self.next_seq(run_id),
            run_id=run_id,
            type=event_type,
            payload=payload or {},
            node=node,
            status=status,
            duration_ms=duration_ms,
        )
        history = self._history[run_id]
        history.append(event)
        if len(history) > self._replay_limit:
            del history[: len(history) - self._replay_limit]
        self._queues[run_id].put_nowait(event)

        if self._persist is not None:
            try:
                self._persist(event)
            except Exception:  # noqa: BLE001 - 落库失败不能阻断事件流
                import logging

                logging.getLogger(__name__).exception("事件落库失败 seq=%s", event.seq)

        return event

    def close(self, run_id: str) -> None:
        """放入哨兵，通知所有消费者结束。"""
        self.ensure(run_id)
        self._queues[run_id].put_nowait(None)

    # -- 读取 -------------------------------------------------------------

    def history(self, run_id: str, *, after_seq: int = 0) -> list[Event]:
        return [e for e in self._history.get(run_id, []) if e.seq > after_seq]

    async def stream(self, run_id: str, *, last_event_id: int | None = None):
        """异步生成器：先补发历史，再持续消费新事件。

        ``last_event_id`` 语义（SSE 重连）：该 id **之前**的事件都视为已送达。
        注意队列里可能还压着补发过的事件，因此消费时必须按 seq 过滤，
        否则重连会收到重复事件（前端时间线会重复渲染）。
        """
        import asyncio

        self.ensure(run_id)
        queue = self._queues[run_id]

        # 补发：Last-Event-ID 之后的所有事件
        replayed_upto = 0
        if last_event_id is not None:
            for event in self.history(run_id, after_seq=last_event_id):
                replayed_upto = event.seq
                yield event

        # 队列里残留的旧事件（<= 补发终点或 <= last_event_id）一律跳过
        skip_upto = max(replayed_upto, last_event_id or 0)

        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                # 心跳：防止代理掐断长连接
                yield None
                continue
            if event is None:
                break
            if event.seq <= skip_upto:
                continue
            yield event

    def drop(self, run_id: str) -> None:
        self._queues.pop(run_id, None)
        self._history.pop(run_id, None)
        self._seq.pop(run_id, None)

    def seq_of(self, run_id: str) -> int:
        return self._seq.get(run_id, 0)


# 全局单例：单进程单用户，一个够用
bus = EventBus()
