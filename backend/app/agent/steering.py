"""插话通道（§4.3）—— 软插话的载体。

语义：
- 运行中用户发消息 → 进 ``steer_queue``，**不打断**当前工具调用
- 在**下一个节点边界**由 ``drain_steer()`` 消费，注入 State
- 幂等：同 ``client_msg_id`` 只接受一次（前端重试不会造成重复）
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SteerMessage:
    id: str
    content: str
    client_msg_id: str
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    applied: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "content": self.content,
            "client_msg_id": self.client_msg_id,
            "created_at": self.created_at,
            "applied": self.applied,
        }


class SteerQueue:
    """幂等的 FIFO 插话队列。"""

    def __init__(self) -> None:
        self._pending: list[SteerMessage] = []
        self._seen_client_ids: set[str] = set()
        self._history: list[SteerMessage] = []
        self._counter = 0

    def push(self, content: str, client_msg_id: str) -> SteerMessage | None:
        """返回 None 表示幂等命中（这条消息之前已经收过）。"""
        content = (content or "").strip()
        if not content:
            return None
        if client_msg_id and client_msg_id in self._seen_client_ids:
            logger.info("插话幂等命中，忽略重复消息 %s", client_msg_id)
            return None
        if client_msg_id:
            self._seen_client_ids.add(client_msg_id)

        self._counter += 1
        msg = SteerMessage(
            id=f"steer_{self._counter}",
            content=content,
            client_msg_id=client_msg_id,
        )
        self._pending.append(msg)
        self._history.append(msg)
        return msg

    def drain(self) -> list[SteerMessage]:
        """节点入口调用：取走全部待处理消息并标记已应用。"""
        if not self._pending:
            return []
        taken = self._pending
        self._pending = []
        for m in taken:
            m.applied = True
        return taken

    def peek(self) -> list[SteerMessage]:
        return list(self._pending)

    def history(self) -> list[SteerMessage]:
        return list(self._history)

    def __len__(self) -> int:
        return len(self._pending)

    def render_for_prompt(self, messages: list[SteerMessage]) -> str:
        """把插话渲染成注入 State 的提示块。"""
        if not messages:
            return ""
        lines = "\n".join(f"- {m.content}" for m in messages)
        return (
            "【用户在研究过程中补充了以下要求，请据此调整你的计划与检索方向】\n"
            f"{lines}"
        )


def detect_interrupt_command(text: str) -> bool:
    """``/interrupt`` 走硬中断语义（§4.3）。"""
    return (text or "").strip().lower() in {"/interrupt", "/stop", "/cancel"}


def detect_new_goal(text: str) -> bool:
    """带新目标重新规划：以 ``/goal `` 前缀显式声明，避免误判普通追问。"""
    return (text or "").strip().lower().startswith("/goal ")
