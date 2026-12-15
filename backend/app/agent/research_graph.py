"""L5：Deep Research 流水线图。

    Planner → Researcher → Verifier ─┬─ sufficient → Reporter → END
                                     └─ insufficient → Researcher（回环）

与 L4 的差别：不再是「一个 Agent 自由调工具」，而是**多阶段固定流水线**，
每个阶段有明确输入输出契约。这正是「多阶段 Agent Workflow」这项能力的落点。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agent.models import (
    Evidence,
    Plan,
    ResearchTask,
    VerificationResult,
    make_evidence_id,
    url_fingerprint,
)
from app.agent.planner import apply_budget, fallback_plan, looks_simple, make_plan
from app.agent.report_schema import Report
from app.agent.reporter import (
    degraded_reason,
    fallback_report_for_state,
    is_degraded,
    write_report,
)
from app.agent.researcher import ResearchOutput, research_task
from app.agent.verifier import should_loop, verify
from app.services.llm import LLMClient, is_infra_error

logger = logging.getLogger(__name__)


class ResearchState(TypedDict, total=False):
    # 输入
    question: str
    #: 用户原始问题（不含工作记忆等附加文本）。
    #: 为什么要单独留着它：``question`` 会被注入工作记忆（见 runtime_manager），
    #: 而「这道题算不算简单题」「验证器该拿什么当判断基准」「报告该用哪种语言」
    #: 都必须只看用户原话。实测把带记忆的长文本喂给 ``looks_simple``，
    #: 「SQLite 的 WAL 模式是什么，解决什么问题？」被判成复杂题，
    #: 白跑满 3 轮回环（单题 330s / 14.7 万 token）。
    question_core: str
    constraints: list[str]
    output_form: str
    depth: str
    compare_axes: list[str]
    max_rounds: int

    # Planner
    plan: Plan
    plan_dict: dict[str, Any]

    # Researcher
    evidence: list[Evidence]
    task_summaries: dict[str, str]

    # Verifier
    verification: VerificationResult
    round_index: int
    verification_history: list[dict[str, Any]]

    # Reporter
    report: Report
    report_dict: dict[str, Any]

    # 收尾
    stop_reason: str
    error: str


def core_question(state: ResearchState) -> str:
    """取「用户原话」。旧状态没有该字段时退回 ``question``（向后兼容）。"""
    return str(state.get("question_core") or state.get("question") or "")


def substantive_count(evidence: list[Evidence]) -> int:
    """读过正文/一手数据（webpage / github）的证据条数。"""
    return sum(1 for e in evidence if e.source_type in {"webpage", "github"})


def effective_rounds(question: str, *, requested: int) -> int:
    """按题目复杂度收紧回环轮数。

    简单事实题最多 1 轮（不回环）；其余用调用方给的 max_rounds。
    这是「单机跑批成本」与「研究质量」之间的显式取舍，不是偷偷降级。
    """
    if looks_simple(question):
        return 1
    return max(1, requested)


def build_research_graph(
    client: LLMClient,
    *,
    max_rounds: int = 3,
    checkpointer: Any = None,
    hooks: "ResearchHooks | None" = None,
    task_concurrency: int = 1,
    fast_client: LLMClient | None = None,
):
    """构建研究流水线。

    ``hooks`` 是 L6 事件流的注入点。
    ``task_concurrency`` 是同一轮内并发执行的子任务数（1 = 串行）。
    API 侧由 ``RESEARCH_TASK_CONCURRENCY`` 配置，默认 3；
    图本身默认 1，方便用「按顺序弹脚本」的假 LLM 写确定性测试。
    ``fast_client`` 用于验证节点这类「判定型、低创造」的调用，
    没配置辅助模型时与 ``client`` 相同。
    """
    hooks = hooks or ResearchHooks()
    judge_client = fast_client or client

    async def _notify_infra(exc: object, where: str) -> None:
        """端点层失败单独上报一次：run 是否算「失败」由它决定。"""
        if not is_infra_error(exc):
            return
        try:
            await hooks.on_infra_error(f"{where}：{exc}")
        except Exception:  # noqa: BLE001 - 上报失败不能影响主流程
            logger.debug("on_infra_error 回调失败", exc_info=True)

    async def planner_node(state: ResearchState) -> dict[str, Any]:
        await hooks.on_phase("planning")
        question = state["question"]
        constraints = state.get("constraints") or []
        started = time.perf_counter()
        try:
            plan = await make_plan(question, client, constraints=constraints)
            # 按题目复杂度裁剪任务数（简单事实题不需要 4 个任务）
            plan = apply_budget(
                plan, question=question, depth=state.get("depth", "standard")
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Planner 失败，使用兜底计划：%s", exc)
            plan = fallback_plan(question)
            await hooks.on_error("planner", f"计划生成失败，已用兜底计划：{exc}")
            await _notify_infra(exc, "计划阶段")

        await hooks.on_plan(plan)
        await hooks.on_trace(
            node="planner",
            input_digest=question[:400],
            output_digest=f"{len(plan.tasks)} 个任务："
            + "; ".join(t.question[:40] for t in plan.tasks),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        return {"plan": plan, "plan_dict": plan.model_dump(), "round_index": 0}

    async def researcher_node(state: ResearchState) -> dict[str, Any]:
        plan = state["plan"]
        evidence = list(state.get("evidence") or [])
        summaries = dict(state.get("task_summaries") or {})
        known_ids = {e.id for e in evidence}
        seen_urls = {url_fingerprint(e.url) for e in evidence}

        round_index = state.get("round_index", 0)

        # 第一轮：跑计划里所有 pending 任务
        # 回环轮：把 Verifier 的 follow_up_questions 变成新任务追加
        if round_index > 0:
            verification = state.get("verification")
            follow_ups = list(verification.follow_up_questions) if verification else []
            for i, q in enumerate(follow_ups, start=1):
                q = (q or "").strip()
                # ResearchTask.question 有 min_length=4：
                # Verifier 偶尔给出「补一下」这种极短 follow-up，
                # 直接构造会抛 ValidationError 把整个 run 打成 failed。
                if len(q) < 4:
                    q = f"{state['question']} 的补充核实"
                plan.tasks.append(
                    ResearchTask(
                        id=f"R{round_index}_{i}",
                        question=q,
                        purpose="验证器指出的缺口（回环补充）",
                        # 补证任务必须带上一手来源工具。
                        # 反例：这里原来只给 search_web + fetch_webpage，
                        # 而缺口恰恰是「changelog 原文没读到」——
                        # 只给搜索工具，模型就只能再搜一遍二手转述，缺口永远补不上。
                        suggested_tools=[
                            "search_web",
                            "fetch_webpage",
                            "github_releases",
                            "github_file",
                        ],
                    )
                )

        pending = [t for t in plan.tasks if t.status == "pending"]
        await hooks.on_phase("researching", total=len(pending))

        memory_ctx = "\n".join(
            f"- [{e.id}] {e.title}: {(e.content or e.snippet or '')[:200]}"
            for e in evidence[:5]
        )

        # 子任务之间没有真实依赖（depends_on 只是排序提示），因此可以并发跑。
        # 实测 4 个任务串行 250-450s，并发 3 路后墙钟时间近似砍半。
        #
        # 并发引入两个必须处理的副作用：
        # 1) 证据 id 会撞车（make_evidence_id 依赖「已有 id 的数量」）——
        #    每个任务发一份独立的 id 空间，全部跑完后按任务顺序统一重编号；
        # 2) evidence_added 若在跑的过程中就发，前端会先看到一批马上被改掉的 id ——
        #    改为全部完成后补发，保证「事件里的 id == 最终 sources 里的 id」。
        base_ids = set(known_ids)
        base_seen = set(seen_urls)

        for idx, task in enumerate(pending):
            task.status = "running"
            task.attempts += 1
            await hooks.on_task_started(task, index=idx + 1, total=len(pending))

        sem = asyncio.Semaphore(max(1, task_concurrency))

        async def _run_one(task: ResearchTask) -> tuple[Any, float]:
            async with sem:
                started = time.perf_counter()
                out = await research_task(
                    task,
                    client,
                    known_ids=set(base_ids),
                    seen_urls=set(base_seen),
                    memory_context=memory_ctx,
                    # 证据事件延后到重编号之后统一发（见上）
                    on_evidence=None,
                    on_tool_call=hooks.on_tool_call,
                )
                return out, time.perf_counter() - started

        gathered = await asyncio.gather(
            *(_run_one(t) for t in pending), return_exceptions=True
        )

        used_ids = set(base_ids)
        for task, item in zip(pending, gathered):
            if isinstance(item, BaseException):
                logger.exception("任务 %s 并发执行异常", task.id, exc_info=item)
                output = ResearchOutput(
                    task_id=task.id,
                    summary="",
                    error=f"{type(item).__name__}: {item}",
                )
                elapsed = 0.0
            else:
                output, elapsed = item

            if output.error:
                task.status = "failed"
                task.error = output.error
                await _notify_infra(output.error, f"检索任务 {task.id}")
            else:
                task.status = "done"
                summaries[task.id] = output.summary

            kept: list[Evidence] = []
            for e in output.evidence:
                fp = url_fingerprint(e.url)
                dup = next((x for x in evidence if url_fingerprint(x.url) == fp), None)
                if dup is not None:
                    # 两个任务并发读到同一页：保留正文更长的那份，不重复占 id
                    if len(e.content or "") > len(dup.content or ""):
                        dup.content = e.content
                        dup.source_type = e.source_type
                    continue
                e.id = make_evidence_id(used_ids)
                used_ids.add(e.id)
                e.task_id = task.id
                evidence.append(e)
                kept.append(e)

            task.evidence_ids = [e.id for e in kept]
            for e in kept:
                await hooks.on_evidence(e)

            await hooks.on_task_finished(task, evidence_count=len(kept))
            await hooks.on_trace(
                node="researcher",
                input_digest=f"{task.id}: {task.question[:300]}",
                output_digest=f"{task.status} | {len(kept)} 条证据 | "
                f"{output.tool_calls} 次工具调用 | {output.summary[:200]}",
                latency_ms=int(elapsed * 1000),
                tokens=output.tokens,
            )

        return {
            "plan": plan,
            "plan_dict": plan.model_dump(),
            "evidence": evidence,
            "task_summaries": summaries,
        }

    async def verifier_node(state: ResearchState) -> dict[str, Any]:
        await hooks.on_phase("verifying")
        plan = state["plan"]
        evidence = state.get("evidence") or []
        round_index = state.get("round_index", 0)
        depth = state.get("depth", "standard")
        max_r = state.get("max_rounds") or max_rounds
        started = time.perf_counter()

        result = await verify(
            # 判断基准必须是用户原话，不能带上工作记忆里的附加文本
            question=core_question(state),
            plan=plan,
            evidence=evidence,
            # 判定型调用：用辅助模型（没配就是主模型），每轮省 20-40% 该步耗时
            client=judge_client,
            depth=depth,
            round_index=round_index,
        )
        history = list(state.get("verification_history") or [])
        history.append(
            {
                "round": round_index,
                "substantive": substantive_count(evidence),
                **result.as_dict(),
            }
        )
        await hooks.on_verification(result, round_index=round_index, max_rounds=max_r)
        await hooks.on_trace(
            node="verifier",
            input_digest=f"round={round_index} evidence={len(evidence)} depth={depth}",
            output_digest=f"sufficient={result.sufficient} conf={result.confidence:.2f} "
            f"missing={len(result.missing)} conflicts={len(result.conflicts)} | {result.reason[:200]}",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

        # 有效轮数上限：简单事实题只验证 1 轮。
        # 实测每轮验证约 13s，简单题跑满 3 轮等于白烧 26s，
        # 而回环补出来的任务对「XX 是什么」这类问题几乎没有增益。
        effective_max = effective_rounds(core_question(state), requested=max_r)
        loop = should_loop(
            result, round_index=round_index, max_rounds=effective_max
        )

        # 停滞检测：本轮补证没有新增任何「实质证据」，再跑一轮也不会有新结论。
        #
        # 实测反例：SQLite WAL 一题 3 轮验证全是 sufficient=false，证据数
        # 23 → 24 → 24，实质证据始终 3 条（webpage 抓取连续超时）。
        # 后两轮纯属烧预算：多 15 次工具调用、8 万 token、200 秒。
        # 判据只用「实质证据有没有变多」——新增摘要不算进展，它改变不了 Verifier 的判断。
        if loop and round_index > 0 and len(history) >= 2:
            prev_substantive = int(history[-2].get("substantive") or 0)
            if substantive_count(evidence) <= prev_substantive:
                logger.info(
                    "Verifier 回环停滞（实质证据未增加：%d → %d），提前进入报告阶段",
                    prev_substantive,
                    substantive_count(evidence),
                )
                loop = False

        return {
            "verification": result,
            "verification_history": history,
            "round_index": round_index + (1 if loop else 0),
            "stop_reason": "" if loop else "verified",
        }

    async def reporter_node(state: ResearchState) -> dict[str, Any]:
        await hooks.on_phase("writing")
        started = time.perf_counter()

        # 摘要草稿的流式回调：老 hooks 没有这个方法时退化为「不流式」
        delta_hook = getattr(hooks, "on_report_delta", None)

        async def _delta(text: str) -> None:
            if delta_hook is not None:
                await delta_hook(text)

        try:
            report = await write_report(
                # 报告写的是用户问的那件事，工作记忆只用于检索阶段
                question=core_question(state),
                plan=state["plan"],
                evidence=state.get("evidence") or [],
                verification=state.get("verification") or VerificationResult(
                    sufficient=True, confidence=0.5
                ),
                client=client,
                output_form=state.get("output_form", "table"),
                depth=state.get("depth", "standard"),
                compare_axes=state.get("compare_axes") or [],
                constraints=state.get("constraints") or [],
                rounds=len(state.get("verification_history") or []),
                on_delta=_delta if delta_hook is not None else None,
            )
        except Exception as exc:  # noqa: BLE001
            # 最后一道闸：报告阶段失败也不能让整个 run 变 failed
            logger.exception("Reporter 节点异常，降级为兜底报告")
            await hooks.on_error("reporter", f"报告生成异常：{type(exc).__name__}: {exc}")
            await _notify_infra(exc, "报告阶段")
            report = fallback_report_for_state(state, reason=str(exc))

        # write_report 内部已经兜过一层（不抛异常直接返回兜底报告），
        # 那种情况下节点感知不到失败 —— 用 _degraded 标记补发 error 事件，
        # 否则用户只会看到一份「奇怪但正常」的报告，不知道生成降级了。
        if is_degraded(report):
            await hooks.on_error(
                "reporter",
                f"报告生成降级为兜底版本：{degraded_reason(report)}",
            )

        await hooks.on_report(report)
        await hooks.on_trace(
            node="reporter",
            input_digest=f"evidence={len(state.get('evidence') or [])} "
            f"form={state.get('output_form')} depth={state.get('depth')}",
            output_digest=f"{len(report.blocks)} 块 / {len(report.tables())} 表 / "
            f"{len(report.charts())} 图 | {report.title[:100]}",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        return {"report": report, "report_dict": report.model_dump(), "stop_reason": "completed"}

    def route_after_verifier(state: ResearchState) -> Literal["researcher", "reporter"]:
        if state.get("stop_reason") == "verified":
            return "reporter"
        return "researcher"

    graph = StateGraph(ResearchState)
    graph.add_node("planner", planner_node)
    graph.add_node("researcher", researcher_node)
    graph.add_node("verifier", verifier_node)
    graph.add_node("reporter", reporter_node)

    graph.add_edge(START, "planner")
    graph.add_edge("planner", "researcher")
    graph.add_edge("researcher", "verifier")
    graph.add_conditional_edges(
        "verifier",
        route_after_verifier,
        {"researcher": "researcher", "reporter": "reporter"},
    )
    graph.add_edge("reporter", END)

    return graph.compile(checkpointer=checkpointer)


class ResearchHooks:
    """事件钩子。L5 阶段全是空实现；L6 会用真实事件流覆盖它们。

    设计成「对象 + 可 await 的方法」而不是回调列表，是因为后续要携带
    run_id / seq 等上下文，对象更适合持有状态。
    """

    async def on_plan(self, plan: Plan) -> None: ...
    async def on_phase(self, phase: str, **kwargs: Any) -> None: ...
    async def on_task_started(self, task: ResearchTask, **kwargs: Any) -> None: ...
    async def on_task_finished(self, task: ResearchTask, **kwargs: Any) -> None: ...
    async def on_evidence(self, evidence: Evidence) -> None: ...
    async def on_tool_call(self, payload: dict[str, Any]) -> None: ...
    async def on_verification(self, result: VerificationResult, **kwargs: Any) -> None: ...
    async def on_report(self, report: Any) -> None: ...

    async def on_report_delta(self, text: str) -> None: ...
    async def on_error(self, node: str, message: str) -> None: ...

    async def on_infra_error(self, message: str) -> None:
        """模型端点层失败（连不上/限流/5xx）。默认空实现，由 runtime 覆盖。"""
    async def on_trace(
        self,
        *,
        node: str,
        input_digest: str = "",
        output_digest: str = "",
        latency_ms: int = 0,
        tokens: int = 0,
    ) -> None: ...


def initial_research_state(
    question: str,
    *,
    question_core: str | None = None,
    constraints: list[str] | None = None,
    output_form: str = "table",
    depth: str = "standard",
    compare_axes: list[str] | None = None,
    max_rounds: int = 3,
) -> ResearchState:
    return {
        "question": question,
        "question_core": question_core or question,
        "constraints": constraints or [],
        "output_form": output_form,
        "depth": depth,
        "compare_axes": compare_axes or [],
        "max_rounds": max_rounds,
        "evidence": [],
        "task_summaries": {},
        "round_index": 0,
        "verification_history": [],
        "stop_reason": "",
    }


def research_mermaid() -> str:
    from app.services.llm import LLMConfig

    g = build_research_graph(LLMClient(LLMConfig.from_env()))
    return g.get_graph().draw_mermaid()
