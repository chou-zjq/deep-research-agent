"""工作记忆（§4.5）。

不是把所有东西塞进 message 历史，而是维护一份**结构化、可见、可编辑**的记忆块。

关键约束：
- 上限 30 条，按 pinned → 最近使用 → 重要度淘汰
- 注入 prompt 时有 token 预算（按字符估算，够用且不需要 tokenizer）
- 用户的修改在下一次节点边界生效
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Iterable, Literal

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

MemoryKind = Literal[
    "goal", "constraint", "decision", "open_question", "glossary", "finding"
]

MAX_ITEMS = 30
# 注入 prompt 的字符预算（中文约 1 字 ≈ 1 token 量级，留足余量）
INJECT_CHAR_BUDGET = 2000


class MemoryItem(BaseModel):
    id: str
    kind: MemoryKind
    content: str
    pinned: bool = False
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    used_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    importance: float = 0.5

    def touch(self) -> None:
        self.used_at = datetime.now(timezone.utc).isoformat()


class Memory(BaseModel):
    """一个 run 的工作记忆。字段名与 §4.5 的 Memory 契约对齐。"""

    user_goal: str = ""
    constraints: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    entity_glossary: dict[str, str] = Field(default_factory=dict)
    findings_digest: list[str] = Field(default_factory=list)

    items: list[MemoryItem] = Field(default_factory=list)

    # -- 写入 -------------------------------------------------------------

    def _next_id(self) -> str:
        n = len(self.items) + 1
        while any(i.id == f"m{n}" for i in self.items):
            n += 1
        return f"m{n}"

    def add(
        self,
        kind: MemoryKind,
        content: str,
        *,
        pinned: bool = False,
        importance: float = 0.5,
        dedupe: bool = True,
    ) -> MemoryItem | None:
        content = (content or "").strip()
        if not content:
            return None
        if dedupe and any(i.content == content and i.kind == kind for i in self.items):
            return None

        item = MemoryItem(
            id=self._next_id(),
            kind=kind,
            content=content,
            pinned=pinned,
            importance=importance,
        )
        self.items.append(item)
        self._mirror_into_legacy_fields(item)
        self._enforce_limit()
        return item

    def _mirror_into_legacy_fields(self, item: MemoryItem) -> None:
        """同时维护 §4.5 里的扁平字段，方便 Reporter/Verifier 直接读。"""
        if item.kind == "goal":
            self.user_goal = item.content
        elif item.kind == "constraint" and item.content not in self.constraints:
            self.constraints.append(item.content)
        elif item.kind == "decision" and item.content not in self.decisions:
            self.decisions.append(item.content)
        elif item.kind == "open_question" and item.content not in self.open_questions:
            self.open_questions.append(item.content)
        elif item.kind == "finding" and item.content not in self.findings_digest:
            self.findings_digest.append(item.content)
        elif item.kind == "glossary":
            if "：" in item.content:
                k, v = item.content.split("：", 1)
                self.entity_glossary[k.strip()] = v.strip()

    # -- 淘汰 -------------------------------------------------------------

    def _enforce_limit(self) -> list[MemoryItem]:
        """超限时按 pinned → 最近使用 → 重要度淘汰，返回被淘汰项。"""
        if len(self.items) <= MAX_ITEMS:
            return []

        def keep_rank(item: MemoryItem) -> tuple:
            # 越大越该留
            return (item.pinned, item.used_at, item.importance)

        ranked = sorted(self.items, key=keep_rank, reverse=True)
        kept = ranked[:MAX_ITEMS]
        evicted = [i for i in self.items if i not in kept]
        self.items = kept
        if evicted:
            logger.info("工作记忆淘汰 %d 条（上限 %d）", len(evicted), MAX_ITEMS)
        return evicted

    # -- 更新 / 删除 -------------------------------------------------------

    def update(self, item_id: str, content: str) -> bool:
        for item in self.items:
            if item.id == item_id:
                item.content = content.strip()
                item.touch()
                return True
        return False

    def pin(self, item_id: str, pinned: bool = True) -> bool:
        for item in self.items:
            if item.id == item_id:
                item.pinned = pinned
                return True
        return False

    def remove(self, item_id: str) -> bool:
        before = len(self.items)
        self.items = [i for i in self.items if i.id != item_id]
        return len(self.items) < before

    # -- 读取 -------------------------------------------------------------

    def by_kind(self, kind: MemoryKind) -> list[MemoryItem]:
        return [i for i in self.items if i.kind == kind]

    def touch_all(self, ids: Iterable[str]) -> None:
        ids = set(ids)
        for item in self.items:
            if item.id in ids:
                item.touch()

    def inject_text(self, *, budget: int = INJECT_CHAR_BUDGET) -> str:
        """生成注入 prompt 的记忆片段（受字符预算约束）。

        排序：pinned 优先，其次 importance，最后最近使用 —— 保证预算不够时
        丢的是最不重要的，而不是随机的。
        """
        if not self.items:
            return ""

        ordered = sorted(
            self.items,
            key=lambda i: (i.pinned, i.importance, i.used_at),
            reverse=True,
        )
        labels = {
            "goal": "目标",
            "constraint": "硬约束",
            "decision": "已定决策",
            "open_question": "待解决问题",
            "glossary": "实体说明",
            "finding": "已确认结论",
        }
        lines: list[str] = []
        used = 0
        for item in ordered:
            line = f"- [{labels.get(item.kind, item.kind)}] {item.content}"
            if used + len(line) > budget:
                continue
            lines.append(line)
            used += len(line)
            item.touch()

        if not lines:
            return ""
        return "【工作记忆】\n" + "\n".join(lines)

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump()

    def summary_line(self) -> str:
        return (
            f"记忆 {len(self.items)} 条（约束 {len(self.constraints)} / "
            f"决策 {len(self.decisions)} / 待解决 {len(self.open_questions)}）"
        )


def memory_from_constraints(constraints: list[str]) -> Memory:
    mem = Memory()
    for c in constraints:
        mem.add("constraint", c)
    return mem
