"""SSE 事件流（§4.6）—— 支持 Last-Event-ID 补发。

要点：
1. 断线重连不丢事件：``Last-Event-ID`` 头（或 ``?last_event_id=``）之后的事件
   全部按 ``seq`` 顺序补发，数据源是 SQLite ``events`` 表（进程重启也在）
2. 心跳：15s 一次注释行，防止代理掐断长连接
3. 事件同时写库（由 EventBus 的 persister 负责），SSE 只是读取端
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncIterator

from fastapi import APIRouter, Header, HTTPException, Query, Request
from sse_starlette.sse import EventSourceResponse

from app.agent.events import bus
from app.agent.runtime_manager import manager
from app.database import dao

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/runs", tags=["events"])

HEARTBEAT_SECONDS = 15.0


async def _event_generator(
    run_id: str,
    *,
    last_event_id: int,
    request: Request,
) -> AsyncIterator[dict]:
    """先补发历史，再实时推送。

    数据源选择：
    - 历史：优先 SQLite（重启后仍在），失败则回退内存 bus.history
    - 实时：内存 bus（进程内），因为写库是异步副作用，直接读队列更实时
    """
    sent_upto = last_event_id

    # --- 1. 补发 ---
    try:
        backlog = dao.list_events(run_id, after_seq=last_event_id)
    except Exception:  # noqa: BLE001
        logger.exception("读取事件历史失败，回退内存缓冲")
        backlog = [e.as_dict() for e in bus.history(run_id, after_seq=last_event_id)]

    for item in backlog:
        sent_upto = max(sent_upto, int(item["seq"]))
        yield {
            "id": str(item["seq"]),
            "event": item["type"],
            "data": json.dumps(item, ensure_ascii=False),
        }

    # --- 2. 实时 ---
    try:
        async for event in bus.stream(run_id, last_event_id=sent_upto):
            if await request.is_disconnected():
                logger.info("SSE 客户端断开 run=%s seq=%s", run_id, sent_upto)
                break
            if event is None:
                # 心跳
                yield {"event": "ping", "data": "{}"}
                continue
            sent_upto = event.seq
            yield {
                "id": str(event.seq),
                "event": event.type,
                "data": json.dumps(event.as_dict(), ensure_ascii=False),
            }
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.exception("SSE 推送异常 run=%s", run_id)


@router.get("/{run_id}/events")
async def stream_events(
    run_id: str,
    request: Request,
    last_event_id_header: str | None = Header(None, alias="Last-Event-ID"),
    last_event_id_query: int | None = Query(None, alias="last_event_id"),
):
    """事件流。前端重连时带 ``Last-Event-ID`` 头即可补齐缺口。"""
    if dao.get_run(run_id) is None:
        raise HTTPException(404, f"run 不存在：{run_id}")

    # 头优先于 query（浏览器 EventSource 自动带 Last-Event-ID 头）
    resume_from = 0
    if last_event_id_header:
        try:
            resume_from = int(last_event_id_header)
        except ValueError:
            resume_from = 0
    elif last_event_id_query is not None:
        resume_from = last_event_id_query

    return EventSourceResponse(
        _event_generator(run_id, last_event_id=resume_from, request=request),
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
        ping=HEARTBEAT_SECONDS,
    )


@router.get("/{run_id}/events/history")
async def event_history(
    run_id: str, after_seq: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=5000)
) -> dict:
    """一次性取历史事件（前端首屏恢复用，比 SSE 简单）。"""
    if dao.get_run(run_id) is None:
        raise HTTPException(404, f"run 不存在：{run_id}")
    events = dao.list_events(run_id, after_seq=after_seq, limit=limit)
    return {"count": len(events), "events": events}
