"""Runs / messages / clarifications / interrupt / resume 路由。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query

from app.agent import persistence
from app.agent.runtime_manager import InvalidTransition, manager
from app.api.schemas import (
    CreateRunRequest,
    InterruptResponse,
    PostMessageRequest,
    PostMessageResponse,
    ResumeRequest,
    RunDetail,
    RunSummary,
    SubmitClarificationRequest,
    SubmitClarificationResponse,
)
from app.database import dao
from app.services import settings as model_settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/runs", tags=["runs"])


def _summary_from_db(run: dict) -> RunSummary:
    return RunSummary(**run)


@router.post("", response_model=RunSummary, status_code=201)
async def create_run(body: CreateRunRequest) -> RunSummary:
    """创建并启动一个研究 run。

    立即返回（不阻塞等待完成）；前端用 SSE 订阅事件流。
    """
    client = model_settings.build_primary_client()
    record = manager.create(
        body.question, client=client, parent_run_id=body.parent_run_id
    )

    # 若前端已经带了澄清答案，先记下来，避免再问一次
    if body.clarification_answers:
        record.answers = body.clarification_answers

    await manager.start(
        record.run_id,
        client=client,
        skip_clarify=body.skip_clarify or bool(body.clarification_answers),
        force_clarify=body.force_clarify,
    )

    run = dao.get_run(record.run_id)
    assert run is not None
    return _summary_from_db(run)


@router.get("", response_model=list[RunSummary])
async def list_runs(
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)
) -> list[RunSummary]:
    return [_summary_from_db(r) for r in dao.list_runs(limit=limit, offset=offset)]


@router.get("/{run_id}", response_model=RunDetail)
async def get_run(run_id: str) -> RunDetail:
    run = dao.get_run(run_id)
    if run is None:
        raise HTTPException(404, f"run 不存在：{run_id}")

    detail = RunDetail(**run)
    detail.evidence_count = len(dao.list_sources(run_id))
    detail.memory = dao.list_memory(run_id)

    clar = dao.get_clarification(run_id)
    if clar:
        detail.clarification = clar

    plan = dao.get_artifact(run_id, "plan")
    if plan:
        detail.plan = plan["content"]

    report = dao.get_artifact(run_id, "report")
    if report:
        detail.report_version = report["version"]

    # 内存里还活着就用内存态（更全：含 verification）
    record = manager.get(run_id)
    if record is not None:
        detail.verification = record.verification.as_dict() if record.verification else None
        detail.evidence_count = len(record.evidence) or detail.evidence_count

    return detail


@router.post("/{run_id}/messages", response_model=PostMessageResponse)
async def post_message(run_id: str, body: PostMessageRequest) -> PostMessageResponse:
    """软插话（§4.3）。运行中消息进 steer 队列，在下一个节点边界生效。"""
    record = manager.get(run_id)
    if record is None:
        raise HTTPException(404, f"run 不存在：{run_id}")

    from app.agent.steering import detect_interrupt_command

    if detect_interrupt_command(body.content):
        await manager.interrupt(run_id)
        dao.add_message(
            run_id=run_id, role="user", content=body.content, client_msg_id=body.client_msg_id
        )
        return PostMessageResponse(
            accepted=True, applied=True, kind="interrupt", note="已中断当前 run"
        )

    # 落库（幂等：同 client_msg_id 第二次返回 None）
    stored = dao.add_message(
        run_id=run_id,
        role="user",
        content=body.content,
        client_msg_id=body.client_msg_id,
    )

    result = await manager.steer(run_id, body.content, client_msg_id=body.client_msg_id)
    if not result.get("accepted"):
        return PostMessageResponse(
            accepted=False, applied=False, kind="duplicate", note="重复消息，已忽略"
        )

    if stored is None:
        # DB 判重命中（比如服务重启后内存队列空了，但消息已存在）
        return PostMessageResponse(
            accepted=False, applied=False, kind="duplicate", note="重复消息，已忽略"
        )

    record.memory.add("constraint", body.content, importance=0.85)
    try:
        persistence.sync_memory(record)
    except Exception:  # noqa: BLE001
        logger.exception("插话后记忆落库失败")

    return PostMessageResponse(
        accepted=True,
        applied=False,
        kind="steer",
        note="已收到，将在下一步生效",
        message_id=stored["id"],
    )


@router.post("/{run_id}/clarifications", response_model=SubmitClarificationResponse)
async def submit_clarification(
    run_id: str, body: SubmitClarificationRequest
) -> SubmitClarificationResponse:
    """提交澄清答案（§4.2.5）。以 Command(resume=answers) 语义续跑。"""
    record = manager.get(run_id)
    if record is None:
        raise HTTPException(404, f"run 不存在：{run_id}")

    if record.status != "clarifying":
        raise HTTPException(409, f"当前状态 {record.status} 不接受澄清答案")

    ok = await manager.submit_clarification(run_id, body.answers)
    if not ok:
        raise HTTPException(409, "澄清卡已失效或已作答")

    # 落库（幂等）
    dao.answer_clarification(run_id, body.answers, client_msg_id=body.client_msg_id)

    from app.agent.clarify import summarize_answers

    summary = ""
    if record.clarification is not None:
        summary = summarize_answers(record.clarification, body.answers)

    return SubmitClarificationResponse(
        accepted=True, summary=summary, settings=record.settings
    )


@router.post("/{run_id}/interrupt", response_model=InterruptResponse)
async def interrupt_run(run_id: str) -> InterruptResponse:
    """硬中断（§4.3）：取消 task，保留证据与 checkpoint，run 进入 paused。"""
    record = manager.get(run_id)
    if record is None:
        raise HTTPException(404, f"run 不存在：{run_id}")

    result = await manager.interrupt(run_id)
    if result.get("interrupted"):
        dao.update_run(
            run_id,
            status="paused",
            interrupted_at=record.interrupted_at,
            total_tokens=record.total_tokens,
        )
    return InterruptResponse(
        interrupted=bool(result.get("interrupted")),
        status=str(result.get("status") or record.status),
        evidence_count=int(result.get("evidence_count") or 0),
        completed_tasks=list(result.get("completed_tasks") or []),
    )


@router.post("/{run_id}/resume", response_model=RunSummary)
async def resume_run(run_id: str, body: ResumeRequest | None = None) -> RunSummary:
    """从 paused 恢复（§4.3）。

    - 不带 new_goal：从 checkpoint 继续
    - 带 new_goal：保留已收集证据，重跑 Planner
    """
    record = manager.get(run_id)
    if record is None:
        raise HTTPException(404, f"run 不存在：{run_id}")
    if record.status != "paused":
        raise HTTPException(409, f"只有 paused 状态可恢复，当前 {record.status}")

    new_goal = (body.new_goal if body else None) or None
    if new_goal:
        record.question = new_goal
        record.memory.add("goal", new_goal, pinned=True, importance=1.0)
        dao.update_run(run_id, question=new_goal)

    # 允许 paused → researching
    record.status = "paused"
    client = model_settings.build_primary_client()
    await manager.start(record.run_id, client=client, skip_clarify=True)

    run = dao.get_run(run_id)
    assert run is not None
    return _summary_from_db(run)


@router.delete("/{run_id}", status_code=204)
async def delete_run(run_id: str) -> None:
    if dao.get_run(run_id) is None:
        raise HTTPException(404, f"run 不存在：{run_id}")

    # 关键：必须用 forget()（cancel + 从内存移除），不能只用 interrupt()。
    # interrupt 只取消 Task，record 仍留在 manager._runs 里，
    # 后台任务的收尾逻辑会把它重新写回数据库 ——
    # 表现为「删掉了，刷新又回来」（实测：一个 researching 状态的 run
    # 删完后被写回，卡在 researching 永不结束）。
    try:
        await manager.forget(run_id)
    except Exception:  # noqa: BLE001 - 清理内存失败不该阻止删库
        logger.exception("删除前清理内存失败，继续删除 run=%s", run_id)

    dao.delete_run(run_id)
