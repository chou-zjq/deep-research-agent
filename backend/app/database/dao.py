"""DAO 层：所有 SQL 只在这里出现，上层只碰对象。

设计要点：
- 每个写操作都幂等（``client_msg_id`` 唯一约束 + 先查后写）
- 事件写入保证 ``seq`` 连续：``append_event`` 用「取当前 max + 1」而不是
  依赖内存计数器，这样进程重启后也不会重号
- ``api_key`` 的读写分离：``get_model_settings`` 返回明文只给服务层用，
  对外序列化一律走 ``masked_settings``
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.database.database import session_scope
from app.database.models import (
    Artifact,
    ClarificationRow,
    EventRow,
    MemoryItemRow,
    Message,
    Run,
    Setting,
    Source,
    Trace,
)

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# --------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------


def create_run(
    *,
    run_id: str,
    question: str,
    status: str = "queued",
    model_snapshot: dict[str, Any] | None = None,
    parent_run_id: str | None = None,
) -> dict[str, Any]:
    with session_scope() as s:
        run = Run(
            id=run_id,
            question=question,
            status=status,
            model_snapshot_json=json.dumps(model_snapshot or {}, ensure_ascii=False),
            parent_run_id=parent_run_id,
        )
        s.add(run)
        s.flush()
        return run.as_dict()


def update_run(run_id: str, **fields: Any) -> dict[str, Any] | None:
    allowed = {
        "status",
        "total_tokens",
        "duration_ms",
        "error",
        "interrupted_at",
        "question",
    }
    with session_scope() as s:
        run = s.get(Run, run_id)
        if run is None:
            return None
        for key, value in fields.items():
            if key in allowed:
                setattr(run, key, value)
        run.updated_at = _now()
        s.flush()
        return run.as_dict()


def get_run(run_id: str) -> dict[str, Any] | None:
    with session_scope() as s:
        run = s.get(Run, run_id)
        return run.as_dict() if run else None


def list_runs(*, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(
            select(Run).order_by(Run.created_at.desc()).limit(limit).offset(offset)
        ).scalars()
        return [r.as_dict() for r in rows]


def mark_stale_running_as_paused() -> int:
    """进程重启：把残留的 running 状态标成 paused（§10 单进程假设）。"""
    with session_scope() as s:
        rows = s.execute(
            select(Run).where(Run.status.in_(["planning", "researching", "verifying", "writing", "clarifying", "queued"]))
        ).scalars()
        count = 0
        for run in rows:
            run.status = "paused"
            run.updated_at = _now()
            count += 1
        return count


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------


def add_message(
    *,
    run_id: str,
    role: str,
    content: str,
    client_msg_id: str | None = None,
) -> dict[str, Any] | None:
    """幂等：同 client_msg_id 直接返回 None（表示重复）。"""
    with session_scope() as s:
        if client_msg_id:
            exists = s.execute(
                select(Message).where(Message.client_msg_id == client_msg_id)
            ).scalar_one_or_none()
            if exists is not None:
                return None
        msg = Message(
            id=_uid("m"),
            run_id=run_id,
            role=role,
            content=content,
            client_msg_id=client_msg_id,
        )
        s.add(msg)
        s.flush()
        return msg.as_dict()


def list_messages(run_id: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(
            select(Message).where(Message.run_id == run_id).order_by(Message.created_at)
        ).scalars()
        return [m.as_dict() for m in rows]


# --------------------------------------------------------------------------
# Clarifications
# --------------------------------------------------------------------------


def save_clarification(
    *,
    run_id: str,
    payload: dict[str, Any],
    client_msg_id: str | None = None,
) -> str:
    with session_scope() as s:
        row = ClarificationRow(
            id=_uid("cl"),
            run_id=run_id,
            payload_json=json.dumps(payload, ensure_ascii=False),
            client_msg_id=client_msg_id,
        )
        s.add(row)
        s.flush()
        return row.id


def answer_clarification(
    run_id: str,
    answers: dict[str, list[str]],
    *,
    client_msg_id: str | None = None,
) -> bool:
    """幂等：同 client_msg_id 已答过则返回 False。"""
    with session_scope() as s:
        if client_msg_id:
            dup = s.execute(
                select(ClarificationRow).where(
                    ClarificationRow.client_msg_id == client_msg_id,
                    ClarificationRow.answered_at.is_not(None),
                )
            ).scalar_one_or_none()
            if dup is not None:
                return False

        row = s.execute(
            select(ClarificationRow)
            .where(ClarificationRow.run_id == run_id, ClarificationRow.answered_at.is_(None))
            .order_by(ClarificationRow.id.desc())
        ).scalars().first()
        if row is None:
            return False
        row.answer_json = json.dumps(answers, ensure_ascii=False)
        row.answered_at = _now()
        if client_msg_id:
            row.client_msg_id = client_msg_id
        return True


def get_clarification(run_id: str) -> dict[str, Any] | None:
    with session_scope() as s:
        row = s.execute(
            select(ClarificationRow)
            .where(ClarificationRow.run_id == run_id)
            .order_by(ClarificationRow.id.desc())
        ).scalars().first()
        if row is None:
            return None
        return {
            "id": row.id,
            "run_id": row.run_id,
            "payload": json.loads(row.payload_json or "{}"),
            "answers": json.loads(row.answer_json) if row.answer_json else None,
            "answered_at": row.answered_at,
        }


# --------------------------------------------------------------------------
# Events（SSE 补发的数据源）
# --------------------------------------------------------------------------


def append_event(
    *,
    run_id: str,
    seq: int,
    type_: str,
    node: str | None,
    status: str | None,
    payload: dict[str, Any],
    ts: str,
    duration_ms: int | None = None,
) -> None:
    """落库。``seq`` 由调用方（EventBus）保证唯一，这里只负责持久化。"""
    stored = dict(payload)
    if duration_ms is not None:
        stored["__duration_ms__"] = duration_ms
    with session_scope() as s:
        row = EventRow(
            run_id=run_id,
            seq=seq,
            type=type_,
            node=node,
            status=status,
            payload_json=json.dumps(stored, ensure_ascii=False),
            ts=ts,
        )
        s.add(row)


def list_events(run_id: str, *, after_seq: int = 0, limit: int = 5000) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(
            select(EventRow)
            .where(EventRow.run_id == run_id, EventRow.seq > after_seq)
            .order_by(EventRow.seq)
            .limit(limit)
        ).scalars()
        return [e.as_dict() for e in rows]


def max_event_seq(run_id: str) -> int:
    with session_scope() as s:
        value = s.execute(
            select(func.max(EventRow.seq)).where(EventRow.run_id == run_id)
        ).scalar()
        return int(value or 0)


# --------------------------------------------------------------------------
# Memory
# --------------------------------------------------------------------------


def replace_memory(run_id: str, items: Iterable[dict[str, Any]]) -> None:
    """整体替换一个 run 的记忆（记忆条数 <=30，全量写比增量简单且不易错）。

    注意：``MemoryItem.id`` 只在单个 run 内唯一（m1/m2…），而表的主键是全局的，
    因此落库时用 ``{run_id}:{item_id}`` 作为物理主键，避免跨 run 冲突。
    """
    with session_scope() as s:
        s.execute(delete(MemoryItemRow).where(MemoryItemRow.run_id == run_id))
        for item in items:
            s.add(
                MemoryItemRow(
                    id=f"{run_id}:{item['id']}",
                    run_id=run_id,
                    kind=str(item["kind"]),
                    content=str(item["content"]),
                    pinned=1 if item.get("pinned") else 0,
                    importance=float(item.get("importance", 0.5)),
                    updated_at=_now(),
                )
            )


def list_memory(run_id: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(
            select(MemoryItemRow)
            .where(MemoryItemRow.run_id == run_id)
            .order_by(MemoryItemRow.pinned.desc(), MemoryItemRow.updated_at.desc())
        ).scalars()
        out = []
        for r in rows:
            d = r.as_dict()
            # 对外暴露 run 内的短 id（前端用它做 update/pin/delete）
            d["id"] = d["id"].split(":", 1)[-1]
            out.append(d)
        return out


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------


def upsert_source(run_id: str, evidence: dict[str, Any]) -> None:
    """按 (run_id, url_fingerprint) 去重；同 URL 再来时用更长的正文覆盖。

    主键说明：``Evidence.id`` 只在单个 run 内唯一（S1/S2…），而表主键是全局的，
    因此物理主键用 ``{run_id}:{evidence_id}``，避免第二个 run 的 S1 撞车
    （这个坑在 sources 和 memory_items 上各踩过一次）。
    """
    from app.agent.models import url_fingerprint

    url = evidence.get("url") or ""
    fp = url_fingerprint(url)
    short_id = str(evidence.get("id") or _uid("s"))
    physical_id = f"{run_id}:{short_id}"

    with session_scope() as s:
        row = s.execute(
            select(Source).where(Source.run_id == run_id, Source.url_fingerprint == fp)
        ).scalar_one_or_none()

        if row is None:
            s.add(
                Source(
                    id=physical_id,
                    run_id=run_id,
                    task_id=evidence.get("task_id"),
                    url=url,
                    url_fingerprint=fp,
                    title=str(evidence.get("title") or ""),
                    domain=str(evidence.get("domain") or ""),
                    content=str(evidence.get("content") or ""),
                    snippet=str(evidence.get("snippet") or ""),
                    source_type=str(evidence.get("source_type") or "webpage"),
                    relevance=float(evidence.get("relevance") or 0.0),
                    retrieved_at=str(evidence.get("retrieved_at") or _now()),
                )
            )
        else:
            new_content = str(evidence.get("content") or "")
            if len(new_content) > len(row.content or ""):
                row.content = new_content
                row.snippet = str(evidence.get("snippet") or row.snippet)
                row.source_type = str(evidence.get("source_type") or row.source_type)
                row.relevance = max(row.relevance, float(evidence.get("relevance") or 0.0))


def list_sources(run_id: str, *, task_id: str | None = None) -> list[dict[str, Any]]:
    with session_scope() as s:
        stmt = select(Source).where(Source.run_id == run_id)
        if task_id:
            stmt = stmt.where(Source.task_id == task_id)
        # 按 run 内的短 id（S1, S2, S10）数值序排列，而不是字符串序
        rows = s.execute(stmt).scalars().all()
        def _sort_key(r: Source) -> tuple[int, str]:
            short = r.id.split(":", 1)[-1]
            num = "".join(ch for ch in short if ch.isdigit())
            return (int(num) if num else 10**6, short)
        return [r.as_dict() for r in sorted(rows, key=_sort_key)]


# --------------------------------------------------------------------------
# Artifacts
# --------------------------------------------------------------------------


def save_artifact(
    *,
    run_id: str,
    kind: str,
    content: dict[str, Any],
    version: int = 1,
) -> dict[str, Any]:
    """同 (run_id, kind, version) 覆盖写，其余插入。"""
    with session_scope() as s:
        row = s.execute(
            select(Artifact).where(
                Artifact.run_id == run_id,
                Artifact.kind == kind,
                Artifact.version == version,
            )
        ).scalar_one_or_none()
        payload = json.dumps(content, ensure_ascii=False)
        if row is None:
            row = Artifact(
                id=_uid("a"),
                run_id=run_id,
                kind=kind,
                version=version,
                content_json=payload,
            )
            s.add(row)
        else:
            row.content_json = payload
            row.created_at = _now()
        s.flush()
        return row.as_dict()


def list_artifacts(run_id: str, *, kind: str | None = None) -> list[dict[str, Any]]:
    with session_scope() as s:
        stmt = select(Artifact).where(Artifact.run_id == run_id)
        if kind:
            stmt = stmt.where(Artifact.kind == kind)
        rows = s.execute(stmt.order_by(Artifact.kind, Artifact.version)).scalars()
        return [r.as_dict() for r in rows]


def get_artifact(run_id: str, kind: str, version: int | None = None) -> dict[str, Any] | None:
    with session_scope() as s:
        stmt = select(Artifact).where(Artifact.run_id == run_id, Artifact.kind == kind)
        if version is not None:
            stmt = stmt.where(Artifact.version == version)
        row = s.execute(stmt.order_by(Artifact.version.desc())).scalars().first()
        return row.as_dict() if row else None


# --------------------------------------------------------------------------
# Traces
# --------------------------------------------------------------------------


def add_trace(
    *,
    run_id: str,
    node: str,
    input_digest: str = "",
    output_digest: str = "",
    latency_ms: int = 0,
    tokens: int = 0,
) -> dict[str, Any]:
    with session_scope() as s:
        row = Trace(
            id=_uid("t"),
            run_id=run_id,
            node=node,
            input_digest=input_digest[:2000],
            output_digest=output_digest[:2000],
            latency_ms=latency_ms,
            tokens=tokens,
        )
        s.add(row)
        s.flush()
        return row.as_dict()


def list_traces(run_id: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(
            select(Trace).where(Trace.run_id == run_id).order_by(Trace.ts)
        ).scalars()
        return [t.as_dict() for t in rows]


# --------------------------------------------------------------------------
# Settings（模型盒子）
# --------------------------------------------------------------------------

MODEL_SETTINGS_KEY = "models"


def get_settings_row(key: str) -> Any:
    with session_scope() as s:
        row = s.get(Setting, key)
        return row.value() if row else None


def put_settings_row(key: str, value: Any) -> None:
    with session_scope() as s:
        row = s.get(Setting, key)
        payload = json.dumps(value, ensure_ascii=False)
        if row is None:
            s.add(Setting(key=key, value_json=payload, updated_at=_now()))
        else:
            row.value_json = payload
            row.updated_at = _now()


def delete_run(run_id: str) -> bool:
    """删 run 及其所有关联数据（外键顺序敏感）。"""
    with session_scope() as s:
        for model in (EventRow, Trace, Artifact, Source, MemoryItemRow, Message, ClarificationRow):
            s.execute(delete(model).where(model.run_id == run_id))
        run = s.get(Run, run_id)
        if run is None:
            return False
        s.delete(run)
        return True
