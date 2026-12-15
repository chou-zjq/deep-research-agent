"""持久化桥接（L8）：把 RunManager 的内存态与 SQLite 对齐。

职责边界：
- RunManager 负责「跑」，本模块负责「记」
- 事件：EventBus 注入 persister，逐条落 events 表
- 记忆 / 证据 / 产物：在关键节点批量同步（不是每个 token 都写）
- 进程重启：把残留 running 标为 paused，并可从 DB 重建只读视图
"""

from __future__ import annotations

import logging
from typing import Any

from app.agent.events import Event, bus
from app.agent.memory import Memory
from app.agent.models import Evidence, Plan
from app.database import dao

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# 事件落库
# --------------------------------------------------------------------------


def persist_event(event: Event) -> None:
    dao.append_event(
        run_id=event.run_id,
        seq=event.seq,
        type_=event.type,
        node=event.node,
        status=event.status,
        payload=event.payload,
        ts=event.ts,
        duration_ms=event.duration_ms,
    )


def install_persister() -> None:
    bus.set_persister(persist_event)
    logger.info("事件持久化已启用（SQLite events 表）")


# --------------------------------------------------------------------------
# 状态同步
# --------------------------------------------------------------------------


def sync_run_status(record: Any) -> None:
    """把内存 record 的状态写回 runs 表。"""
    dao.update_run(
        record.run_id,
        status=record.status,
        total_tokens=record.total_tokens,
        duration_ms=record.elapsed_ms(),
        error=record.error,
        interrupted_at=record.interrupted_at,
    )


def sync_memory(record: Any) -> None:
    memory: Memory = record.memory
    dao.replace_memory(record.run_id, [item.model_dump() for item in memory.items])


def sync_evidence(record: Any, evidence: Evidence) -> None:
    dao.upsert_source(record.run_id, evidence.as_source_dict() | {"content": evidence.content})


def sync_plan(record: Any, plan: Plan) -> None:
    dao.save_artifact(
        run_id=record.run_id,
        kind="plan",
        content=plan.model_dump(),
        version=1,
    )


def sync_report(record: Any) -> None:
    report = getattr(record, "report", None)
    if report is None:
        return
    version = int(getattr(report, "version", 1) or 1)
    evidence = list(getattr(record, "evidence", []) or [])
    verification = getattr(record, "verification", None)

    # 置信度与证据构成要随报告一起落库：
    # 前端要能一眼看到「这份结论过没过验证、有多少一手证据」，
    # 而不是只在一堆事件流里自己拼。
    stats = {
        "evidence_count": len(evidence),
        "substantive_count": sum(
            1 for e in evidence if getattr(e, "source_type", "") in {"webpage", "github"}
        ),
        "verification_rounds": max(1, len(getattr(record, "verification_history", []) or [])),
        "duration_ms": int(getattr(record, "duration_ms", 0) or 0),
        "tokens": int(getattr(record, "total_tokens", 0) or 0),
    }

    content: dict[str, Any] = {
        "title": report.title,
        "blocks": [b.model_dump() for b in report.blocks],
        "version": version,
        "markdown": report.to_markdown(),
        "stats": stats,
    }
    if verification is not None:
        content["verification"] = {
            "sufficient": bool(verification.sufficient),
            "confidence": float(verification.confidence),
            "missing": list(verification.missing or []),
            "conflicts": list(verification.conflicts or []),
        }

    dao.save_artifact(
        run_id=record.run_id,
        kind="report",
        content=content,
        version=version,
    )


def sync_trace(
    *,
    run_id: str,
    node: str,
    input_digest: str = "",
    output_digest: str = "",
    latency_ms: int = 0,
    tokens: int = 0,
) -> None:
    dao.add_trace(
        run_id=run_id,
        node=node,
        input_digest=input_digest,
        output_digest=output_digest,
        latency_ms=latency_ms,
        tokens=tokens,
    )


def sync_evidence_artifact(run_id: str) -> None:
    """把 sources 汇总成一个 evidence artifact，供右栏一键取用。"""
    sources = dao.list_sources(run_id)
    dao.save_artifact(
        run_id=run_id,
        kind="evidence",
        content={"sources": sources, "count": len(sources)},
        version=1,
    )


# --------------------------------------------------------------------------
# 重启恢复
# --------------------------------------------------------------------------


def recover_on_startup() -> int:
    """进程重启：残留的进行中 run 标为 paused（§10）。"""
    count = dao.mark_stale_running_as_paused()
    if count:
        logger.warning("启动恢复：%d 个未完成的 run 已标记为 paused", count)
    return count


def hydrate_record_from_db(run_id: str) -> dict[str, Any] | None:
    """从 DB 重建一个只读视图（进程重启后前端仍能看历史）。"""
    run = dao.get_run(run_id)
    if run is None:
        return None
    return {
        **run,
        "messages": dao.list_messages(run_id),
        "memory": dao.list_memory(run_id),
        "sources": dao.list_sources(run_id),
        "artifacts": dao.list_artifacts(run_id),
        "traces": dao.list_traces(run_id),
        "clarification": dao.get_clarification(run_id),
    }
