"""RunManager（§10 单进程假设）。

职责：
- 持有 ``{run_id: asyncio.Task}`` 与 ``{run_id: EventBus 通道}``
- run 状态机流转（每次变更都发事件）
- 澄清挂起 / 恢复（复用 LangGraph ``interrupt``，不另造挂起机制）
- 插话队列、硬中断（task.cancel）、从 checkpoint 恢复
- 触发研究图并把 hooks 接到事件总线

状态机（§10）：
    queued → clarifying（可选）→ planning → researching → verifying → writing → completed
    旁路：paused（中断/等待反问，可 resume）、failed、cancelled
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.agent.clarify import (
    Clarification,
    answers_to_constraints,
    build_default_clarification,
    generate_clarification,
    summarize_answers,
)
from app.agent import persistence
from app.agent.events import Event, bus, new_run_id
from app.services import settings as model_settings
from app.agent.guard import Guard, GuardExceeded
from app.agent.memory import Memory
from app.agent.models import Evidence, Plan, ResearchTask, VerificationResult
from app.agent.research_graph import ResearchHooks, build_research_graph, initial_research_state
from app.agent.steering import SteerQueue, detect_interrupt_command
from app.config import get_settings
from app.database import dao
from app.services.llm import LLMClient, LLMConfig

logger = logging.getLogger(__name__)

RunStatus = Literal[
    "queued",
    "clarifying",
    "planning",
    "researching",
    "verifying",
    "writing",
    "completed",
    "paused",
    "failed",
    "cancelled",
]

# 允许的状态流转（非法流转必须被拒绝，§8 L8 验收）
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"clarifying", "planning", "paused", "failed", "cancelled"},
    "clarifying": {"planning", "paused", "failed", "cancelled"},
    "planning": {"researching", "paused", "failed", "cancelled"},
    "researching": {"verifying", "paused", "failed", "cancelled"},
    "verifying": {"researching", "writing", "paused", "failed", "cancelled"},
    "writing": {"completed", "paused", "failed", "cancelled"},
    "paused": {"planning", "researching", "verifying", "writing", "completed", "cancelled", "failed"},
    "completed": set(),
    "failed": {"planning", "researching"},  # 允许重试
    "cancelled": set(),
}


class InvalidTransition(Exception):
    def __init__(self, src: str, dst: str) -> None:
        super().__init__(f"非法状态流转：{src} → {dst}")
        self.src = src
        self.dst = dst


@dataclass
class RunRecord:
    """一个 run 的进程内运行态（持久化部分在 L8 落 SQLite）。"""

    run_id: str
    question: str
    status: RunStatus = "queued"
    created_at: float = field(default_factory=time.monotonic)
    updated_at: float = field(default_factory=time.monotonic)

    model_snapshot: dict[str, Any] = field(default_factory=dict)
    guard: Guard = field(default_factory=Guard)
    memory: Memory = field(default_factory=Memory)
    steer: SteerQueue = field(default_factory=SteerQueue)

    clarification: Clarification | None = None
    answers: dict[str, list[str]] = field(default_factory=dict)
    answers_applied: bool = False
    settings: dict[str, Any] = field(default_factory=dict)

    plan: Plan | None = None
    evidence: list[Evidence] = field(default_factory=list)
    verification: VerificationResult | None = None
    report: Any = None
    report_markdown: str = ""

    task: asyncio.Task | None = None
    interrupt_reason: str | None = None
    error: str | None = None
    total_tokens: int = 0
    duration_ms: int = 0
    interrupted_at: str | None = None

    #: 本次 run 里「模型端点连不上 / 被限流 / 5xx」的次数。
    #: 用来区分「研究做得不好」和「根本没跑起来」——后者不该记成 completed。
    infra_errors: int = 0

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.created_at) * 1000)

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "question": self.question,
            "status": self.status,
            "created_at": self.created_at,
            "duration_ms": self.elapsed_ms(),
            "total_tokens": self.total_tokens,
            "evidence_count": len(self.evidence),
            "model": self.model_snapshot,
            "clarification": self.clarification.as_dict() if self.clarification else None,
            "plan": self.plan.model_dump() if self.plan else None,
            "verification": self.verification.as_dict() if self.verification else None,
            "error": self.error,
            "interrupt_reason": self.interrupt_reason,
        }


# --------------------------------------------------------------------------
# 事件 hooks：把图内动作翻译成事件
# --------------------------------------------------------------------------


def infra_failure_message(record: RunRecord) -> str | None:
    """判定「这次 run 是不是压根没跑起来」。

    只有同时满足两条才算：
    1) 一条证据都没有 —— 有证据就说明模型确实工作过，属于「研究质量问题」；
    2) 期间出现过端点层失败 —— 否则是「真的什么也没搜到」，不该甩锅给网络。
    """
    if record.evidence or not record.infra_errors:
        return None
    return (
        f"模型服务连接失败（{record.infra_errors} 次），本次研究没有获得任何证据。"
        "请检查网络 / 代理 / 模型配置后重试。"
    )


class EventHooks(ResearchHooks):
    def __init__(self, record: RunRecord, manager: "RunManager") -> None:
        self.record = record
        self.run_id = record.run_id
        self._manager = manager

    def _emit(self, type_: str, payload: dict[str, Any] | None = None, **kw: Any) -> None:
        bus.emit(self.run_id, type_, payload, **kw)

    async def on_plan(self, plan: Plan) -> None:
        self.record.plan = plan
        self._emit(
            "plan_created",
            {"plan": plan.model_dump()},
            node="planner",
            status="done",
        )
        self._emit("artifact_updated", {"kind": "plan"}, node="planner", status="done")
        persistence.sync_plan(self.record, plan)

    async def on_phase(self, phase: str, **kwargs: Any) -> None:
        """把图内阶段翻译成状态机状态。

        **这是唯一推进 status 的地方** —— 之前是在 _run_pipeline 里手工
        transition，漏掉了 researching → verifying → writing 的中间态，
        导致 researching → writing 被判定为非法流转、整个 run 失败。
        """
        mapping = {
            "planning": "planning",
            "researching": "researching",
            "verifying": "verifying",
            "writing": "writing",
        }
        target = mapping.get(phase)
        if target and self._manager.can_transition(self.record.status, target):
            self._manager._transition(
                self.record, target, node="runtime", note=f"进入 {phase} 阶段"  # type: ignore[arg-type]
            )
        self._emit(
            "artifact_updated",
            {"phase": phase, **kwargs},
            node="runtime",
            status=self.record.status,
        )

    async def on_task_started(self, task: ResearchTask, **kwargs: Any) -> None:
        self._emit(
            "task_started",
            {
                "task_id": task.id,
                "question": task.question,
                "index": kwargs.get("index"),
                "total": kwargs.get("total"),
            },
            node="researcher",
            status="running",
        )
        # 计划状态变了 → 同步 plan artifact（右栏能看到 pending/running/done）
        if self.record.plan is not None:
            persistence.sync_plan(self.record, self.record.plan)

    async def on_task_finished(self, task: ResearchTask, **kwargs: Any) -> None:
        self._emit(
            "task_finished",
            {
                "task_id": task.id,
                "status": task.status,
                "evidence_count": kwargs.get("evidence_count", 0),
                "error": task.error,
            },
            node="researcher",
            status="done" if task.status == "done" else "error",
        )
        if self.record.plan is not None:
            persistence.sync_plan(self.record, self.record.plan)

    async def on_evidence(self, evidence: Evidence) -> None:
        self.record.evidence.append(evidence)
        self._emit(
            "evidence_added",
            {"evidence": evidence.as_source_dict()},
            node="researcher",
            status="done",
        )
        persistence.sync_evidence(self.record, evidence)

    async def on_tool_call(self, payload: dict[str, Any]) -> None:
        self._emit(
            "tool_call",
            {
                "tool": payload["name"],
                "args": payload["args"],
                "ok": payload["ok"],
                "error": payload.get("error"),
                "error_code": payload.get("error_code"),
            },
            node="researcher",
            status="done" if payload["ok"] else "error",
            duration_ms=payload.get("latency_ms"),
        )

    async def on_verification(self, result: VerificationResult, **kwargs: Any) -> None:
        self.record.verification = result
        self._emit(
            "verification",
            {
                "sufficient": result.sufficient,
                "confidence": result.confidence,
                "missing": result.missing,
                "conflicts": result.conflicts,
                "follow_up_questions": result.follow_up_questions,
                "reason": result.reason,
                "round": kwargs.get("round_index"),
                "max_rounds": kwargs.get("max_rounds"),
            },
            node="verifier",
            status="done",
        )

    async def on_report(self, report: Any) -> None:
        self.record.report = report
        self.record.report_markdown = report.to_markdown()
        self._emit(
            "artifact_updated",
            {"kind": "report", "version": getattr(report, "version", 1)},
            node="reporter",
            status="done",
        )
        persistence.sync_report(self.record)

    async def on_infra_error(self, message: str) -> None:
        """模型端点层失败（连不上 / 限流 / 5xx）。

        只计数 + 记一条事件，不中断流程：单次失败可能被重试吃掉，
        真正决定 run 状态的是「跑完时有没有拿到任何证据」。
        """
        self.record.infra_errors += 1
        self._emit(
            "infra_error",
            {"message": message[:400], "count": self.record.infra_errors},
            node="runtime",
            status="warning",
        )

    async def on_report_delta(self, text: str) -> None:
        """报告摘要草稿的流式增量（前端边收边渲染）。

        只是「预览」：正式报告仍然是结构化一次生成，草稿在报告到达后被替换。
        """
        if not text:
            return
        self._emit("report_delta", {"text": text}, node="reporter", status="running")

    async def on_error(self, node: str, message: str) -> None:
        self._emit("error", {"message": message, "node": node}, node=node, status="error")

    async def on_trace(
        self,
        *,
        node: str,
        input_digest: str = "",
        output_digest: str = "",
        latency_ms: int = 0,
        tokens: int = 0,
    ) -> None:
        """节点级执行记录（右栏 Trace 视图 + L10 评测的定位依据）。"""
        persistence.sync_trace(
            run_id=self.run_id,
            node=node,
            input_digest=input_digest,
            output_digest=output_digest,
            latency_ms=latency_ms,
            tokens=tokens,
        )
        if tokens:
            self.record.total_tokens += tokens
        self._emit(
            "artifact_updated",
            {"kind": "trace", "node": node, "latency_ms": latency_ms},
            node=node,
            status="done",
            duration_ms=latency_ms,
        )


# --------------------------------------------------------------------------
# RunManager
# --------------------------------------------------------------------------


class RunManager:
    def __init__(self) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._lock = asyncio.Lock()

    # -- 生命周期 ---------------------------------------------------------

    def create(
        self,
        question: str,
        *,
        client: LLMClient | None = None,
        run_id: str | None = None,
        parent_run_id: str | None = None,
    ) -> RunRecord:
        run_id = run_id or new_run_id()
        client = client or LLMClient(LLMConfig.from_env())
        record = RunRecord(
            run_id=run_id,
            question=question,
            model_snapshot=client.config.snapshot(),
        )
        settings = get_settings()
        record.guard = Guard(
            max_steps=settings.max_steps,
            max_tool_calls=settings.max_tool_calls,
            max_duration_seconds=settings.run_timeout_seconds,
        )
        record.memory.add("goal", question, pinned=True, importance=1.0)
        self._runs[run_id] = record
        bus.ensure(run_id)

        # L8：落库（失败不影响运行，只记日志）
        try:
            dao.create_run(
                run_id=run_id,
                question=question,
                status=record.status,
                model_snapshot=record.model_snapshot,
                parent_run_id=parent_run_id,
            )
            dao.add_message(run_id=run_id, role="user", content=question)
            persistence.sync_memory(record)
        except Exception:  # noqa: BLE001
            logger.exception("run %s 初始落库失败", run_id)

        return record

    def get(self, run_id: str) -> RunRecord | None:
        return self._runs.get(run_id)

    def list_runs(self) -> list[RunRecord]:
        return sorted(self._runs.values(), key=lambda r: r.created_at, reverse=True)

    async def start(
        self,
        run_id: str,
        *,
        client: LLMClient | None = None,
        skip_clarify: bool = False,
        force_clarify: bool = False,
    ) -> RunRecord:
        """启动 run：先澄清（可跳过），再跑研究流水线。"""
        record = self._require(run_id)
        client = client or LLMClient(LLMConfig.from_env())

        bus.emit(
            run_id,
            "run_started",
            {
                "question": record.question,
                "model": record.model_snapshot,
            },
            node="runtime",
            status="running",
        )
        record.task = asyncio.create_task(
            self._drive(record, client, skip_clarify=skip_clarify, force_clarify=force_clarify)
        )
        return record

    async def _drive(
        self,
        record: RunRecord,
        client: LLMClient,
        *,
        skip_clarify: bool,
        force_clarify: bool,
    ) -> None:
        try:
            # --- 1. 澄清 ---
            if not skip_clarify:
                await self._run_clarification(record, client, force=force_clarify)
            else:
                self._transition(record, "planning", node="clarify", note="用户跳过澄清")

            if record.status == "cancelled":
                return

            # --- 2. 研究流水线 ---
            await self._run_pipeline(record, client)

        except asyncio.CancelledError:
            record.status = "paused"
            record.interrupt_reason = "用户中断"
            record.interrupted_at = datetime.now(timezone.utc).isoformat()
            bus.emit(
                record.run_id,
                "interrupt_received",
                {"reason": "用户主动中断", "evidence_count": len(record.evidence)},
                node="runtime",
                status="paused",
            )
            # 中断也必须落库：否则刷新/重启后证据与状态全丢，
            # 「保留已完成证据」这句承诺就是空的。
            try:
                for ev in record.evidence:
                    persistence.sync_evidence(record, ev)
                persistence.sync_memory(record)
                if record.plan is not None:
                    persistence.sync_plan(record, record.plan)
                persistence.sync_evidence_artifact(record.run_id)
                dao.update_run(
                    record.run_id,
                    status="paused",
                    interrupted_at=record.interrupted_at,
                    total_tokens=record.total_tokens,
                    duration_ms=record.elapsed_ms(),
                )
            except Exception:  # noqa: BLE001
                logger.exception("中断落库失败 run=%s", record.run_id)

            bus.emit(
                record.run_id,
                "run_finished",
                {
                    "status": "paused",
                    "evidence_count": len(record.evidence),
                    "note": "已保留已完成证据与 checkpoint，可继续或改目标重规划。",
                },
                node="runtime",
                status="paused",
            )
            bus.close(record.run_id)
            raise
        except GuardExceeded as exc:
            record.status = "failed"
            record.error = exc.message
            bus.emit(record.run_id, "error", exc.as_dict(), node="runtime", status="error")
            self._finish(record, "failed")
        except Exception as exc:  # noqa: BLE001
            logger.exception("run %s 失败", record.run_id)
            record.status = "failed"
            record.error = f"{type(exc).__name__}: {exc}"
            bus.emit(
                record.run_id,
                "error",
                {"message": record.error, "node": "runtime"},
                node="runtime",
                status="error",
            )
            self._finish(record, "failed")

    async def _run_clarification(
        self, record: RunRecord, client: LLMClient, *, force: bool
    ) -> None:
        # 立刻切到 clarifying 并发一个阶段事件。
        #
        # 之前是「先生成再切状态」，结果生成那 1-2 分钟里前端一直显示
        # 「排队中 · 没有任何进度」，看起来就是卡死了（用户实测反馈）。
        # 状态必须反映「正在做什么」，而不是「还没开始做什么」。
        self._transition(record, "clarifying", node="clarify", note="正在理解你的问题")
        bus.emit(
            record.run_id,
            "artifact_updated",
            {"phase": "clarify", "note": "正在理解你的问题，判断是否需要澄清…"},
            node="clarify",
            status="running",
        )

        # 澄清只决定「问不问、问什么」，不需要最强的模型；
        # 配了辅助模型就走它（用户等待这个阶段 1-2 分钟，收益直接可感）
        clarify_client = (
            model_settings.build_fast_client() if model_settings.get_fast() else client
        )
        clarification = (
            build_default_clarification(record.run_id)
            if force
            else await generate_clarification(
                record.question, clarify_client, run_id=record.run_id
            )
        )
        record.clarification = clarification

        if not clarification.questions:
            # 0 问：直接进 Planner（clarifying → planning 是合法流转）
            bus.emit(
                record.run_id,
                "clarification_answered",
                {"skipped": True, "reason": "问题已足够明确，直接开始研究"},
                node="clarify",
                status="done",
            )
            self._transition(record, "planning", node="clarify", note="无需澄清")
            return

        # 有卡片：先落库，再发 clarification_asked，
        # 保证前端收到事件时数据库里已经有卡可读
        try:
            dao.save_clarification(run_id=record.run_id, payload=clarification.as_dict())
        except Exception:  # noqa: BLE001
            logger.exception("澄清卡落库失败")

        bus.emit(
            record.run_id,
            "clarification_asked",
            {"clarification": clarification.as_dict()},
            node="clarify",
            status="waiting",
        )

        # 等待作答（10 分钟超时后采用默认值，§4.2.5）
        timeout = get_settings().run_timeout_seconds
        deadline = time.monotonic() + min(timeout, 600)
        while not record.answers and record.status == "clarifying":
            if time.monotonic() > deadline:
                record.answers = clarification.defaults_as_answers()
                bus.emit(
                    record.run_id,
                    "clarification_timeout",
                    {
                        "message": "等待澄清超时，已自动采用默认值继续。",
                        "answers": record.answers,
                    },
                    node="clarify",
                    status="timeout",
                )
                break
            await asyncio.sleep(0.2)
            if record.task is not None and record.task.cancelled():
                raise asyncio.CancelledError()

        if record.status != "clarifying":
            return

        # 答案已在 submit_clarification 里同步应用过 → 不要重复应用
        if not record.answers_applied:
            await self._apply_answers(
                record,
                clarification,
                record.answers or clarification.defaults_as_answers(),
                source="default" if not record.answers else "user",
            )
        self._transition(record, "planning", node="clarify", note="澄清完成")

    async def _apply_answers(
        self,
        record: RunRecord,
        clarification: Clarification,
        answers: dict[str, list[str]],
        *,
        source: str = "user",
    ) -> None:
        constraints, settings = answers_to_constraints(clarification, answers)
        record.answers = answers
        record.answers_applied = True
        record.settings.update(settings)

        for c in constraints:
            record.memory.add("constraint", c, importance=0.9)
        for k, v in settings.items():
            record.memory.add("decision", f"{k}={v}", importance=0.8)

        bus.emit(
            record.run_id,
            "clarification_answered",
            {
                "answers": answers,
                "summary": summarize_answers(clarification, answers),
                "source": source,
            },
            node="clarify",
            status="done",
        )
        bus.emit(
            record.run_id,
            "memory_updated",
            {"memory": record.memory.as_dict(), "summary": record.memory.summary_line()},
            node="clarify",
            status="done",
        )

    async def submit_clarification(
        self,
        run_id: str,
        answers: dict[str, list[str]],
        *,
        client_msg_id: str | None = None,
    ) -> bool:
        """前端 ``POST /runs/{id}/clarifications`` 的落点。

        容错策略：
        - 只接受本题真实存在的 option id（防止前端传旧卡片的值）
        - 未作答的问题**自动采用默认值**（保证「0 打字」也能继续）
        - 自由文本原样接受（不在 options 里也算有效答案）

        关键：这里**同步**完成答案→记忆/设置的翻译，而不是丢给后台循环去做。
        否则接口返回时 settings 还是空的（前端拿到空设置，看起来像没生效）。
        """
        record = self._require(run_id)
        if record.status != "clarifying" or record.clarification is None:
            return False

        cleaned: dict[str, list[str]] = {}
        for q in record.clarification.questions:
            picked = answers.get(q.id) or answers.get(q.dimension) or []
            valid_ids = {o.id for o in q.options}
            kept = [str(p) for p in picked if str(p).strip()]
            # 过滤掉既不是合法 id、也不是自由文本的脏值
            kept = [
                p
                for p in kept
                if p in valid_ids or (len(p) > 0 and p not in {"", "undefined", "null"})
            ]
            if not kept:
                # 没答这题 → 用默认值，而不是留空
                kept = list(q.default) or [o.id for o in q.options if o.recommended][:1]
            cleaned[q.id] = kept

        record.answers = cleaned
        await self._apply_answers(record, record.clarification, cleaned, source="user")
        return True

    async def _run_pipeline(self, record: RunRecord, client: LLMClient) -> None:
        hooks = EventHooks(record, self)
        graph = build_research_graph(
            client,
            max_rounds=get_settings().max_rounds,
            hooks=hooks,
            task_concurrency=get_settings().research_task_concurrency,
            # 没配辅助模型时传 None（而不是 build 出来的主模型实例），
            # 否则注入的 client 会被悄悄换掉 —— 测试里尤其致命。
            fast_client=model_settings.build_fast_client()
            if model_settings.get_fast()
            else None,
        )

        state = initial_research_state(
            record.question,
            # 原话单独存一份：下面注入工作记忆时只改 question，
            # 不能让「简单题判据 / 验证基准 / 报告语言」跟着变成带记忆的长文本
            question_core=record.question,
            constraints=record.memory.constraints,
            output_form=record.settings.get("output_form", "table"),
            depth=record.settings.get("depth", "standard"),
            compare_axes=record.settings.get("compare_axes", []),
            max_rounds=get_settings().max_rounds,
        )

        # 注入工作记忆（节点边界生效）
        memory_text = record.memory.inject_text()
        if memory_text:
            state["question"] = f"{record.question}\n\n{memory_text}"

        # 状态由 hooks.on_phase 在节点入口推进（planning → researching →
        # verifying → writing），这里不再手工 transition。
        final = await graph.ainvoke(state)

        record.plan = final.get("plan") or record.plan
        record.evidence = final.get("evidence") or record.evidence
        record.verification = final.get("verification") or record.verification
        record.report = final.get("report") or record.report
        if record.report is not None:
            record.report_markdown = record.report.to_markdown()

        # 收尾前检查是否有插话未消费
        pending = record.steer.drain()
        if pending:
            bus.emit(
                record.run_id,
                "steer_applied",
                {"messages": [m.as_dict() for m in pending], "note": "运行已结束，未生效"},
                node="runtime",
                status="skipped",
            )

        # 0 证据 + 端点失败 → 这不是「完成」，是「根本没跑起来」。
        #
        # 实测（10 题端到端）：端点数秒内连不上时，3 道题在 150.8s 内跑完、
        # 0 条来源，run 仍记成 completed —— 用户看到的是「研究完成 + 空报告」，
        # 而真实原因是网络/配置。这类结果必须显式失败，并给出可行动的原因。
        infra_msg = infra_failure_message(record)
        if infra_msg:
            record.error = infra_msg
            bus.emit(
                record.run_id,
                "error",
                {"message": infra_msg, "node": "runtime", "kind": "infra"},
                node="runtime",
                status="error",
            )
            self._finish(record, "failed")
            return

        self._finish(record, "completed")

    def _finish(self, record: RunRecord, status: RunStatus) -> None:
        record.status = status  # type: ignore[assignment]
        record.duration_ms = record.elapsed_ms()
        bus.emit(
            record.run_id,
            "token_usage",
            {
                "total_tokens": record.total_tokens,
                "guard": record.guard.snapshot(),
            },
            node="runtime",
            status="done",
        )
        bus.emit(
            record.run_id,
            "run_finished",
            {
                "status": status,
                "duration_ms": record.duration_ms,
                "evidence_count": len(record.evidence),
                "report_version": getattr(record.report, "version", None),
                "error": record.error,
            },
            node="runtime",
            status=status,
            duration_ms=record.duration_ms,
        )
        bus.close(record.run_id)

        # L8：收尾落库（顺序重要：先写产物，再写 run 终态）
        try:
            persistence.sync_memory(record)
            persistence.sync_report(record)
            persistence.sync_evidence_artifact(record.run_id)
            dao.update_run(
                record.run_id,
                status=status,
                total_tokens=record.total_tokens,
                duration_ms=record.duration_ms,
                error=record.error,
            )
            dao.add_message(
                run_id=record.run_id,
                role="assistant",
                content=record.report_markdown
                or ("（run 已结束，未产出报告）" if status != "completed" else ""),
            )
        except Exception:  # noqa: BLE001
            logger.exception("run %s 收尾落库失败", record.run_id)

    def _transition(
        self, record: RunRecord, dst: RunStatus, *, node: str = "runtime", note: str = ""
    ) -> None:
        src = record.status
        if src == dst:
            return
        if dst not in ALLOWED_TRANSITIONS.get(src, set()):
            raise InvalidTransition(src, dst)
        record.status = dst
        record.updated_at = time.monotonic()
        if dst == "paused":
            record.interrupted_at = datetime.now(timezone.utc).isoformat()
        bus.emit(
            record.run_id,
            "artifact_updated",
            {"status": dst, "from": src, "note": note},
            node=node,
            status=dst,
        )
        # L8：状态变更必须落库（§10）
        try:
            dao.update_run(
                record.run_id,
                status=dst,
                interrupted_at=record.interrupted_at,
                total_tokens=record.total_tokens,
                duration_ms=record.elapsed_ms(),
            )
        except Exception:  # noqa: BLE001
            logger.exception("状态落库失败 run=%s dst=%s", record.run_id, dst)

    # -- 插话 / 中断 / 恢复 ------------------------------------------------

    async def steer(self, run_id: str, content: str, *, client_msg_id: str = "") -> dict[str, Any]:
        """软插话：入队，下一个节点边界生效。"""
        record = self._require(run_id)
        msg = record.steer.push(content, client_msg_id)
        if msg is None:
            return {"accepted": False, "reason": "duplicate", "applied": False}

        bus.emit(
            run_id,
            "steer_applied",
            {
                "message": msg.as_dict(),
                "note": "已收到，将在下一步生效",
                "queue_depth": len(record.steer),
            },
            node="runtime",
            status="queued",
        )
        # 记入工作记忆，确保它真的影响后续（§4.5）
        record.memory.add("constraint", content, importance=0.85)
        return {"accepted": True, "applied": False, "message": msg.as_dict()}

    async def forget(self, run_id: str) -> bool:
        """把 run 从内存里彻底移除（删除会话时用）。

        为什么必须单独有这一步：``interrupt()`` 只取消 asyncio Task，
        **不会**把 record 从 ``self._runs`` 里删掉。删除接口若只做
        interrupt + dao.delete_run，残留的 record 仍会被后台任务的收尾逻辑
        （``_finish`` / ``sync_*``）重新写回数据库 ——
        表现为「删掉了，刷新一下又回来了」（实测踩过：一个 researching
        状态的 run 删完后被写回，卡在 researching 永不结束）。

        先 cancel 再移除，顺序不能反：反了的话 cancel 后的收尾仍会写库。
        """
        record = self._runs.get(run_id)
        if record is None:
            return False
        if record.task is not None and not record.task.done():
            record.interrupt_reason = "会话已删除"
            record.task.cancel()
            try:
                await record.task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._runs.pop(run_id, None)
        return True

    async def interrupt(self, run_id: str, *, reason: str = "用户中断") -> dict[str, Any]:
        """硬中断：取消 asyncio Task，保留证据与 checkpoint。

        「中断」是尽力而为的操作：run 不在内存里（进程重启后、或外部写入的数据）
        不是错误，返回 interrupted=False 即可。抛异常只会让调用方 500。
        """
        record = self._runs.get(run_id)
        if record is None:
            return {
                "interrupted": False,
                "status": "unknown",
                "evidence_count": 0,
                "completed_tasks": [],
            }
        if record.task is not None and not record.task.done():
            record.interrupt_reason = reason
            record.task.cancel()
            try:
                await record.task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            return {
                "interrupted": True,
                "status": record.status,
                "evidence_count": len(record.evidence),
                "completed_tasks": [
                    t.id for t in (record.plan.tasks if record.plan else []) if t.status == "done"
                ],
            }
        return {"interrupted": False, "status": record.status}

    def can_transition(self, src: str, dst: str) -> bool:
        return dst in ALLOWED_TRANSITIONS.get(src, set())

    def _require(self, run_id: str) -> RunRecord:
        record = self._runs.get(run_id)
        if record is None:
            raise KeyError(f"run 不存在：{run_id}")
        return record


# 全局单例
manager = RunManager()
