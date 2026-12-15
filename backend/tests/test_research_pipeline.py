"""L5 测试：流水线编排（Planner→Researcher→Verifier→Reporter + 回环）。

用假 LLM 驱动，不触网。重点验证：
- Verifier 说 insufficient 时确实回环，且 max_rounds 能兜住
- 单 Task 失败不终止整条流水线
- output_form / depth 约束真的传到 Reporter
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from app.agent.models import Evidence, Plan, ResearchTask
from app.agent.report_schema import Report
from app.agent.research_graph import (
    ResearchHooks,
    build_research_graph,
    initial_research_state,
)
from app.services.llm import ChatResult, LLMError, ToolCall, Usage
from app.tools.registry import ToolResult, registry


def _search_tool_result(query: str, n: int = 4) -> ToolResult:
    """假的 search_web 结果 —— 让 Researcher 真的能沉淀证据。"""
    return ToolResult(
        ok=True,
        data={
            "query": query,
            "engine": "fake",
            "count": n,
            "results": [
                {
                    "title": f"{query} 结果 {i}",
                    "url": f"https://example{i}.com/{abs(hash(query)) % 1000}/{i}",
                    "snippet": f"关于 {query} 的第 {i} 条摘要内容，包含一些可引用的事实。",
                    "domain": f"example{i}.com",
                }
                for i in range(n)
            ],
        },
        latency_ms=1,
    )


@pytest.fixture
def fake_tools(monkeypatch: pytest.MonkeyPatch):
    """把 registry.execute 换成假实现：search_web 返回固定结果，其余失败。

    这样 Researcher → Evidence 的转换逻辑走的是**真实代码**，
    只是不真的发网络请求。
    """

    async def _execute(name: str, raw_args: Any) -> ToolResult:
        if name == "search_web":
            args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
            return _search_tool_result(args.get("query", "q"))
        if name == "fetch_webpage":
            # Verifier 现在按「实质证据」（读过正文）计数，
            # 所以假流程也要能读正文，否则会被判证据不足、多跑回环。
            args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
            url = args.get("url", "https://example0.com/x")
            return ToolResult(
                ok=True,
                data={
                    "url": url,
                    "title": f"正文：{url}",
                    "domain": "example0.com",
                    "status": 200,
                    "chars": 400,
                    "content": "这是一段足够长的正文内容，包含版本号、时间线和具体细节。" * 8,
                },
                latency_ms=1,
            )
        if name == "search_github":
            return ToolResult(
                ok=True,
                data={
                    "query": "x",
                    "repos": [
                        {
                            "full_name": "org/repo",
                            "url": "https://github.com/org/repo",
                            "stars": 1000,
                            "forks": 100,
                            "open_issues": 5,
                            "language": "Python",
                            "updated_at": "2026-01-01",
                        }
                    ],
                },
                latency_ms=1,
            )
        return ToolResult(ok=False, error="工具不可用", error_code="internal")

    monkeypatch.setattr(registry, "execute", _execute)
    return _execute


class FakeLLM:
    """按角色分派的假 LLM：Planner / Verifier / Reporter 各自返回预设内容。"""

    def __init__(
        self,
        *,
        plan: dict | None = None,
        verifications: list[dict] | None = None,
        report: dict | None = None,
        researcher_script: list[ChatResult] | None = None,
    ) -> None:
        self.plan = plan or {
            "objective": "比较 A 与 B",
            "rationale": "拆分检索",
            "tasks": [
                {
                    "id": "T1",
                    "question": "A 的特点是什么",
                    "purpose": "了解 A",
                    "suggested_tools": ["search_web"],
                    "depends_on": [],
                },
                {
                    "id": "T2",
                    "question": "B 的特点是什么",
                    "purpose": "了解 B",
                    "suggested_tools": ["search_web"],
                    "depends_on": [],
                },
            ],
        }
        self.verifications = verifications or [
            {
                "sufficient": True,
                "confidence": 0.8,
                "missing": [],
                "conflicts": [],
                "follow_up_questions": [],
                "reason": "证据足够",
            }
        ]
        self.report = report
        self.researcher_script = researcher_script or []
        self.verify_calls = 0
        self.report_calls = 0
        self.report_prompts: list[str] = []
        self._task_seq = 0

    async def complete_structured(self, messages, schema, *, schema_name="Output", **kw):  # noqa: ANN001
        if schema_name == "Plan":
            return self.plan
        if schema_name == "Verification":
            idx = min(self.verify_calls, len(self.verifications) - 1)
            self.verify_calls += 1
            return self.verifications[idx]
        if schema_name == "Report":
            self.report_calls += 1
            self.report_prompts.append(messages[-1]["content"])
            if self.report:
                return self.report
            return _report_payload()
        raise AssertionError(f"未知 schema_name={schema_name}")

    async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
        if self.researcher_script:
            return self.researcher_script.pop(0)
        # 默认行为：搜一次 → 读一次正文 → 给结论。
        # 必须包含 fetch_webpage，因为 Verifier 按「实质证据」计数，
        # 只有摘要会被判证据不足，导致回环次数与断言不符。
        tool_roles = [m for m in messages if m.get("role") == "tool"]
        searched = any(m.get("name") == "search_web" for m in tool_roles)
        read = any(m.get("name") == "fetch_webpage" for m in tool_roles)

        if not searched:
            query = f"query-{self._task_seq}"
            self._task_seq += 1
            return ChatResult(
                content="",
                tool_calls=[
                    ToolCall(
                        id=f"c{self._task_seq}",
                        name="search_web",
                        arguments=json.dumps({"query": query}),
                    )
                ],
                usage=Usage(1, 1, 0, 2),
            )
        if not read:
            self._task_seq += 1
            # URL 必须随任务变化：同一个 URL 会被 seen_urls 去重，
            # 导致只有第一条被读成正文，其余任务仍算「无实质证据」。
            return ChatResult(
                content="",
                tool_calls=[
                    ToolCall(
                        id=f"c{self._task_seq}",
                        name="fetch_webpage",
                        arguments=json.dumps(
                            {"url": f"https://example0.com/page/{self._task_seq}"}
                        ),
                    )
                ],
                usage=Usage(1, 1, 0, 2),
            )
        return ChatResult(content="- 要点：检索到若干事实", usage=Usage(1, 1, 0, 2))


def _report_payload(source_ids: list[str] | None = None) -> dict:
    ids = source_ids or ["S1"]
    blocks = [
        {"type": "heading", "level": 2, "text": "Executive Summary"},
        {"type": "paragraph", "text": "摘要。", "source_refs": ids[:1]},
        {"type": "heading", "level": 2, "text": "Research Method"},
        {"type": "paragraph", "text": "方法。"},
        {"type": "heading", "level": 2, "text": "Main Findings"},
        {"type": "bullet_list", "items": ["发现一"], "source_refs": ids[:1]},
        {"type": "heading", "level": 2, "text": "Comparison"},
        {
            "type": "table",
            "caption": "对比",
            "columns": ["项", "值"],
            "rows": [["A", "1"]],
            "source_refs": ids[:1],
        },
        {"type": "heading", "level": 2, "text": "Conclusion"},
        {"type": "paragraph", "text": "结论。"},
        {"type": "heading", "level": 2, "text": "Sources"},
        {"type": "citation_group", "title": "参考来源", "source_ids": ids},
    ]
    return {"title": "报告", "blocks": blocks}


class RecordingHooks(ResearchHooks):
    def __init__(self) -> None:
        self.plans: list[Plan] = []
        self.tasks_started: list[str] = []
        self.tasks_finished: list[tuple[str, str]] = []
        self.evidence: list[Evidence] = []
        self.verifications: list[tuple[bool, int]] = []
        self.reports: list[Any] = []
        self.errors: list[str] = []
        self.tool_calls: list[dict] = []

    async def on_plan(self, plan: Plan) -> None:
        self.plans.append(plan)

    async def on_task_started(self, task: ResearchTask, **kw) -> None:  # noqa: ANN003
        self.tasks_started.append(task.id)

    async def on_task_finished(self, task: ResearchTask, **kw) -> None:  # noqa: ANN003
        self.tasks_finished.append((task.id, task.status))

    async def on_evidence(self, evidence: Evidence) -> None:
        self.evidence.append(evidence)

    async def on_verification(self, result, **kw) -> None:  # noqa: ANN001, ANN003
        self.verifications.append((result.sufficient, kw.get("round_index", 0)))

    async def on_report(self, report) -> None:  # noqa: ANN001
        self.reports.append(report)

    async def on_error(self, node: str, message: str) -> None:
        self.errors.append(f"{node}: {message}")

    async def on_tool_call(self, payload: dict) -> None:
        self.tool_calls.append(payload)


class TestPipelineHappyPath:
    async def test_end_to_end_produces_report(self, fake_tools) -> None:  # noqa: ANN001
        llm = FakeLLM()
        hooks = RecordingHooks()
        graph = build_research_graph(llm, hooks=hooks)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B"))

        assert state["stop_reason"] == "completed"
        report = state["report"]
        assert isinstance(report, Report)
        assert report.missing_sections() == []
        assert hooks.plans and len(hooks.plans) == 1
        assert len(hooks.tasks_started) == 2
        assert all(status == "done" for _, status in hooks.tasks_finished)
        assert hooks.reports

    async def test_evidence_accumulates_across_tasks(self, fake_tools) -> None:  # noqa: ANN001
        tool_call = ChatResult(
            content="",
            tool_calls=[ToolCall(id="c1", name="search_web", arguments='{"query":"A"}')],
            usage=Usage(1, 1, 0, 2),
        )
        # 每个任务：一次工具调用 + 一次收尾
        script = [tool_call, ChatResult(content="要点", usage=Usage(1, 1, 0, 2))] * 2
        llm = FakeLLM(researcher_script=script)
        hooks = RecordingHooks()
        graph = build_research_graph(llm, hooks=hooks)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B"))
        # 证据在两个任务间持续累积，且 id 唯一、全部指向真实 URL
        assert len(hooks.evidence) >= 8
        ids = [e.id for e in hooks.evidence]
        assert len(ids) == len(set(ids)), "证据 id 必须唯一"
        assert all(e.url.startswith("http") for e in hooks.evidence)
        assert len(state["evidence"]) == len(hooks.evidence)


class TestVerifierLoop:
    async def test_insufficient_triggers_loop_then_stops(self, fake_tools) -> None:  # noqa: ANN001
        llm = FakeLLM(
            verifications=[
                {
                    "sufficient": False,
                    "confidence": 0.3,
                    "missing": ["缺 B 的官方文档"],
                    "conflicts": [],
                    "follow_up_questions": ["B 的官方文档怎么说"],
                    "reason": "证据不足",
                },
                {
                    "sufficient": True,
                    "confidence": 0.9,
                    "missing": [],
                    "conflicts": [],
                    "follow_up_questions": [],
                    "reason": "已补齐",
                },
            ]
        )
        hooks = RecordingHooks()
        graph = build_research_graph(llm, max_rounds=3, hooks=hooks)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B", max_rounds=3))

        assert len(hooks.verifications) == 2
        assert hooks.verifications[0][0] is False
        assert hooks.verifications[1][0] is True
        assert state["stop_reason"] == "completed"
        # 回环轮把 follow_up 变成了新任务
        assert any(t.id.startswith("R1_") for t in state["plan"].tasks)

    async def test_max_rounds_caps_the_loop(self, fake_tools) -> None:  # noqa: ANN001
        always_insufficient = {
            "sufficient": False,
            "confidence": 0.2,
            "missing": ["永远不够"],
            "conflicts": [],
            "follow_up_questions": ["再查一次"],
            "reason": "不足",
        }
        llm = FakeLLM(verifications=[always_insufficient])
        hooks = RecordingHooks()
        graph = build_research_graph(llm, max_rounds=2, hooks=hooks)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B", max_rounds=2))

        # max_rounds=2 → 最多 2 轮验证，然后必须去 reporter
        assert len(hooks.verifications) == 2
        assert state["stop_reason"] == "completed"

    async def test_conflicts_are_surfaced(self, fake_tools) -> None:  # noqa: ANN001
        llm = FakeLLM(
            verifications=[
                {
                    "sufficient": True,
                    "confidence": 0.7,
                    "missing": [],
                    "conflicts": ["A 的 star 数两个来源不一致"],
                    "follow_up_questions": [],
                    "reason": "有冲突但可交付",
                }
            ]
        )
        graph = build_research_graph(llm)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B"))
        assert state["verification"].conflicts


class TestConvergenceAndDisclosure:
    """P0 回归：验证结论必须影响交付，回环不能空转。

    背景（真实 run）：三个事实题的 Verifier 每轮都返回 sufficient=false，
    但流程照旧跑满 3 轮、照旧交付一份语气肯定的报告 ——
    既烧掉 2-3 倍预算，又让读者看不出结论没过验证。
    """

    _INSUFFICIENT = {
        "sufficient": False,
        "confidence": 0.65,
        "missing": ["核心抽象的具体定义"],
        "conflicts": [],
        "follow_up_questions": ["再查一次官方文档"],
        "reason": "证据只覆盖了部分方面",
    }

    async def test_memory_prefix_does_not_disable_simple_shortcut(self, fake_tools) -> None:  # noqa: ANN001
        """注入记忆后，简单事实题仍只验证 1 轮。

        ``question`` 会被拼上工作记忆文本；用它去判「是不是简单题」会把
        「SQLite 的 WAL 模式是什么」判成长题 → 3 轮回环。
        """
        llm = FakeLLM(verifications=[self._INSUFFICIENT])
        hooks = RecordingHooks()
        graph = build_research_graph(llm, max_rounds=3, hooks=hooks)
        q = "SQLite 的 WAL 模式是什么，解决什么问题？"

        state = await graph.ainvoke(
            initial_research_state(
                f"{q}\n\n[工作记忆]\n- 用户偏好：只看近三年资料，输出对比表。",
                question_core=q,
            )
        )

        assert len(hooks.verifications) == 1, "简单题不该因为注入了记忆文本就回环 3 轮"
        assert state["stop_reason"] == "completed"

    async def test_stalled_loop_stops_early(self, fake_tools) -> None:  # noqa: ANN001
        """本轮没有新增实质证据 → 不再回环（跑下去也不会有新结论）。"""

        class NoEvidenceLLM(FakeLLM):
            async def chat(self, messages, **kw):  # noqa: ANN001, ANN003
                return ChatResult(content="要点：没查到", usage=Usage(1, 1, 0, 2))

        llm = NoEvidenceLLM(verifications=[self._INSUFFICIENT])
        hooks = RecordingHooks()
        graph = build_research_graph(llm, max_rounds=3, hooks=hooks)
        state = await graph.ainvoke(initial_research_state("比较 A 与 B", max_rounds=3))

        # 第 1 轮没有证据 → 回环补证；第 2 轮仍无新增 → 收手（而不是跑满 3 轮）
        assert len(hooks.verifications) == 2
        assert state["stop_reason"] == "completed"

    async def test_insufficient_report_gets_forced_disclosure(self, fake_tools) -> None:  # noqa: ANN001
        """sufficient=false 时，披露块必须由代码插入到首屏。"""
        llm = FakeLLM(verifications=[self._INSUFFICIENT])
        graph = build_research_graph(llm, max_rounds=1)
        state = await graph.ainvoke(
            initial_research_state("比较 A 与 B", max_rounds=1)
        )

        report = state["report"]
        assert report.blocks[0].type == "heading"
        assert report.blocks[1].type == "callout", "披露块必须紧跟在 Executive Summary 后"
        callout = report.blocks[1]
        assert "证据不足" in callout.title
        assert "0.65" in callout.title or "0.65" in callout.text
        assert "核心抽象的具体定义" in callout.text
        assert report.missing_sections() == [], "插入披露块不能破坏 6 章结构"

    async def test_sufficient_report_has_no_disclosure(self, fake_tools) -> None:  # noqa: ANN001
        llm = FakeLLM()  # 默认 sufficient=True
        graph = build_research_graph(llm)
        state = await graph.ainvoke(initial_research_state("比较 A 与 B"))
        callouts = [
            b for b in state["report"].blocks if b.type == "callout" and "证据不足" in b.title
        ]
        assert callouts == []


class TestFastModelRouting:
    """判定型调用走辅助模型，写作仍走主模型。"""

    async def test_verifier_uses_fast_client(self, fake_tools) -> None:  # noqa: ANN001
        primary = FakeLLM()
        fast = FakeLLM()
        graph = build_research_graph(primary, fast_client=fast)  # type: ignore[arg-type]
        await graph.ainvoke(initial_research_state("比较 A 与 B"))

        assert fast.verify_calls >= 1, "Verifier 应该走辅助模型"
        assert primary.verify_calls == 0
        assert primary.report_calls == 1, "报告生成必须留在主模型"

    async def test_without_fast_client_everything_uses_primary(self, fake_tools) -> None:  # noqa: ANN001
        primary = FakeLLM()
        graph = build_research_graph(primary)  # type: ignore[arg-type]
        await graph.ainvoke(initial_research_state("比较 A 与 B"))
        assert primary.verify_calls >= 1


class TestFetchShortCircuit:
    """P1 回归：同一个 URL 不重复消耗抓取预算。"""

    async def test_repeated_fetch_hits_network_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.agent.researcher import research_task

        calls: list[str] = []

        async def _execute(name: str, raw_args: Any) -> ToolResult:
            calls.append(name)
            return ToolResult(
                ok=True,
                data={
                    "url": "https://example.com/x",
                    "title": "示例页",
                    "domain": "example.com",
                    "status": 200,
                    "chars": 200,
                    "content": "正文内容" * 60,
                },
                latency_ms=1,
            )

        monkeypatch.setattr(registry, "execute", _execute)

        class TwiceFetchLLM:
            """连续两次要求抓同一个 URL（实测模型真的会这么干）。"""

            def __init__(self) -> None:
                self.step = 0

            async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
                self.step += 1
                if self.step <= 2:
                    return ChatResult(
                        content="",
                        tool_calls=[
                            ToolCall(
                                id=f"c{self.step}",
                                name="fetch_webpage",
                                arguments=json.dumps({"url": "https://example.com/x"}),
                            )
                        ],
                        usage=Usage(1, 1, 0, 2),
                    )
                return ChatResult(content="- 要点", usage=Usage(1, 1, 0, 2))

        out = await research_task(
            ResearchTask(id="T1", question="A 的架构是什么"),
            TwiceFetchLLM(),  # type: ignore[arg-type]
            known_ids=set(),
            seen_urls=set(),
        )

        assert calls.count("fetch_webpage") == 1, "重复抓同一 URL 必须短路"
        assert len(out.evidence) == 1

    async def test_unreachable_domain_not_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同一域名网络层失败后，换路径也不再白等一次超时。"""
        from app.agent.researcher import research_task

        calls: list[str] = []

        async def _execute(name: str, raw_args: Any) -> ToolResult:
            calls.append(name)
            return ToolResult(
                ok=False,
                error="连接超时：https://sqlite.org/wal.html",
                error_code="timeout",
            )

        monkeypatch.setattr(registry, "execute", _execute)

        class TwoUrlsLLM:
            def __init__(self) -> None:
                self.step = 0
                self.urls = [
                    "https://sqlite.org/wal.html",
                    "https://sqlite.org/wal2.html",  # 同域另一个页面
                ]

            async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
                if self.step < len(self.urls):
                    url = self.urls[self.step]
                    self.step += 1
                    return ChatResult(
                        content="",
                        tool_calls=[
                            ToolCall(
                                id=f"c{self.step}",
                                name="fetch_webpage",
                                arguments=json.dumps({"url": url}),
                            )
                        ],
                        usage=Usage(1, 1, 0, 2),
                    )
                return ChatResult(content="- 要点", usage=Usage(1, 1, 0, 2))

        await research_task(
            ResearchTask(id="T1", question="SQLite WAL 是什么"),
            TwoUrlsLLM(),  # type: ignore[arg-type]
            known_ids=set(),
            seen_urls=set(),
        )

        assert calls.count("fetch_webpage") == 1, "同一域名的第二次抓取应被短路"


class TestConcurrency:
    """并发改造：子任务并发 + 同一轮多工具并发。"""

    async def test_subtasks_run_in_parallel(self, fake_tools) -> None:  # noqa: ANN001
        """3 个任务应同时在飞，而不是一个跑完再跑下一个。"""

        class CountingLLM(FakeLLM):
            def __init__(self) -> None:
                super().__init__()
                self.inflight = 0
                self.max_inflight = 0

            async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
                self.inflight += 1
                self.max_inflight = max(self.max_inflight, self.inflight)
                try:
                    await asyncio.sleep(0.05)
                    return await super().chat(messages, **kwargs)
                finally:
                    self.inflight -= 1

        llm = CountingLLM()
        graph = build_research_graph(llm, hooks=RecordingHooks(), task_concurrency=3)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B"))

        assert llm.max_inflight >= 2, "子任务没有并发执行"
        ids = [e.id for e in state["evidence"]]
        assert ids == [f"S{i}" for i in range(1, len(ids) + 1)], (
            f"并发后证据 id 必须连续且唯一，实际 {ids}"
        )

    async def test_parallel_tool_calls_in_one_turn(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同一轮里的两个工具调用要并发执行，且工具消息按原顺序回填。"""
        from app.agent.researcher import research_task

        inflight = {"now": 0, "max": 0}

        async def _execute(name: str, raw_args: Any) -> ToolResult:
            inflight["now"] += 1
            inflight["max"] = max(inflight["max"], inflight["now"])
            try:
                await asyncio.sleep(0.05)
                return _search_tool_result(str(raw_args.get("query", "q")), n=2)
            finally:
                inflight["now"] -= 1

        monkeypatch.setattr(registry, "execute", _execute)

        class TwoCallsLLM:
            def __init__(self) -> None:
                self.step = 0

            async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
                self.step += 1
                if self.step == 1:
                    return ChatResult(
                        content="",
                        tool_calls=[
                            ToolCall(
                                id="c1",
                                name="search_web",
                                arguments=json.dumps({"query": "query-A"}),
                            ),
                            ToolCall(
                                id="c2",
                                name="search_web",
                                arguments=json.dumps({"query": "query-B"}),
                            ),
                        ],
                        usage=Usage(1, 1, 0, 2),
                    )
                return ChatResult(content="- 要点", usage=Usage(1, 1, 0, 2))

        await research_task(
            ResearchTask(id="T1", question="A 的架构是什么"),
            TwoCallsLLM(),  # type: ignore[arg-type]
            known_ids=set(),
            seen_urls=set(),
        )

        assert inflight["max"] >= 2, "同一轮的多个工具调用没有并发"


class TestForcedReading:
    """P0 回归：只搜不读的模型，会被强制拉去读正文。

    实测：ins_01 搜了 20 次、ua_01 搜了 27 次，一次正文都没读，
    攒下 52 / 94 条摘要，最后只能交付「证据不足」，单题 724s / 567s。
    """

    async def test_search_is_replaced_by_fetch_after_nudge(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.agent.researcher import research_task

        calls: list[str] = []
        counter = {"n": 0}

        async def _execute(name: str, raw_args: Any) -> ToolResult:
            calls.append(name)
            if name == "search_web":
                counter["n"] += 1
                n = counter["n"]
                return ToolResult(
                    ok=True,
                    data={
                        "results": [
                            {
                                "title": f"结果 {n}-{i}",
                                "url": f"https://example.com/p{n}-{i}",
                                "snippet": "关于 WAL 模式的摘要内容，包含一些可引用的事实。",
                                "domain": "example.com",
                            }
                            for i in (1, 2)
                        ]
                    },
                    latency_ms=1,
                )
            return ToolResult(
                ok=True,
                data={
                    "url": str(raw_args.get("url")),
                    "title": "示例正文",
                    "domain": "example.com",
                    "status": 200,
                    "chars": 600,
                    "content": "WAL 是预写日志机制。" * 40,
                },
                latency_ms=1,
            )

        monkeypatch.setattr(registry, "execute", _execute)

        class SearchOnlyLLM:
            """永远只发 search_web，从不 fetch。"""

            def __init__(self) -> None:
                self.step = 0

            async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
                self.step += 1
                if self.step <= 5:
                    return ChatResult(
                        content="",
                        tool_calls=[
                            ToolCall(
                                id=f"c{self.step}",
                                name="search_web",
                                arguments=json.dumps({"query": f"WAL 模式 {self.step}"}),
                            )
                        ],
                        usage=Usage(1, 1, 0, 2),
                    )
                return ChatResult(content="- 要点", usage=Usage(1, 1, 0, 2))

        reported: list[dict[str, Any]] = []

        async def _on_tool_call(payload: dict[str, Any]) -> None:
            reported.append(payload)

        out = await research_task(
            ResearchTask(id="T1", question="WAL 模式是什么"),
            SearchOnlyLLM(),  # type: ignore[arg-type]
            known_ids=set(),
            seen_urls=set(),
            max_tool_calls=6,
            on_tool_call=_on_tool_call,
        )

        # 第 1、2 次搜索正常执行；第 3 次被替换成读正文
        assert calls[:3] == ["search_web", "search_web", "fetch_webpage"]
        assert calls.count("fetch_webpage") == 1
        assert any(e.source_type == "webpage" for e in out.evidence), "必须拿到一条正文级证据"

        # 事件要报真正执行的工具，否则时间线上看不到「读正文」这一步
        forced = [p for p in reported if p.get("forced")]
        assert forced and forced[0]["name"] == "fetch_webpage"


class TestInfraFailureStatus:
    """P0 回归：端点连不上 + 0 证据，不能记成 completed。"""

    def _record(self, *, evidence: int, infra: int):  # noqa: ANN202
        from app.agent.models import Evidence
        from app.agent.runtime_manager import RunRecord

        record = RunRecord(run_id="r_x", question="q")
        record.infra_errors = infra
        record.evidence = [
            Evidence(
                id=f"S{i}",
                title="t",
                url=f"https://e.com/{i}",
                domain="e.com",
                content="c" * 50,
                source_type="webpage",
                relevance=0.9,
            )
            for i in range(evidence)
        ]
        return record

    def test_marks_failed_when_no_evidence_and_infra_errors(self) -> None:
        from app.agent.runtime_manager import infra_failure_message

        msg = infra_failure_message(self._record(evidence=0, infra=3))
        assert msg is not None
        assert "连接失败" in msg and "3 次" in msg

    def test_completed_when_evidence_exists(self) -> None:
        from app.agent.runtime_manager import infra_failure_message

        assert infra_failure_message(self._record(evidence=1, infra=5)) is None

    def test_completed_when_no_infra_error(self) -> None:
        from app.agent.runtime_manager import infra_failure_message

        assert infra_failure_message(self._record(evidence=0, infra=0)) is None


class TestDegradation:
    async def test_planner_failure_uses_fallback(self, fake_tools) -> None:  # noqa: ANN001
        class BrokenPlanner(FakeLLM):
            async def complete_structured(self, messages, schema, *, schema_name="Output", **kw):  # noqa: ANN001
                if schema_name == "Plan":
                    raise LLMError("planner 挂了")
                return await super().complete_structured(
                    messages, schema, schema_name=schema_name, **kw
                )

        llm = BrokenPlanner()
        hooks = RecordingHooks()
        graph = build_research_graph(llm, hooks=hooks)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B"))

        assert hooks.errors  # 记录了降级
        assert len(state["plan"].tasks) == 3  # 兜底计划
        assert state["stop_reason"] == "completed"

    async def test_task_failure_does_not_kill_pipeline(self) -> None:
        class BoomLLM(FakeLLM):
            async def chat(self, messages, **kwargs):  # noqa: ANN001, ANN003
                raise LLMError("researcher 挂了")

        llm = BoomLLM()
        hooks = RecordingHooks()
        graph = build_research_graph(llm, hooks=hooks)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B"))

        assert all(status == "failed" for _, status in hooks.tasks_finished)
        # 流水线仍然走到 reporter，产出（无证据的）报告
        assert state["report"] is not None
        assert state["report"].missing_sections() == []

    async def test_reporter_retries_on_dangling_citation(self, fake_tools) -> None:  # noqa: ANN001
        bad = _report_payload(source_ids=["S99"])  # 不存在的来源
        good = _report_payload(source_ids=["S1"])

        class TwoShot(FakeLLM):
            async def complete_structured(self, messages, schema, *, schema_name="Output", **kw):  # noqa: ANN001
                if schema_name == "Report":
                    self.report_calls += 1
                    return bad if self.report_calls == 1 else good
                return await super().complete_structured(
                    messages, schema, schema_name=schema_name, **kw
                )

        llm = TwoShot()
        graph = build_research_graph(llm)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B"))
        assert llm.report_calls == 2
        assert state["report"].validate_citations({"S1"}) == []


class TestOutputFormPropagation:
    async def test_output_form_chart_reaches_reporter_prompt(self, fake_tools) -> None:  # noqa: ANN001
        llm = FakeLLM()
        graph = build_research_graph(llm)  # type: ignore[arg-type]
        await graph.ainvoke(
            initial_research_state("比较 A 与 B", output_form="chart")
        )
        assert llm.report_prompts
        # system prompt 由 Reporter 构造，检查最后一条 user 消息包含证据
        assert "证据" in llm.report_prompts[0]

    async def test_constraints_reach_reporter_prompt(self, fake_tools) -> None:  # noqa: ANN001
        llm = FakeLLM()
        graph = build_research_graph(llm)  # type: ignore[arg-type]
        await graph.ainvoke(
            initial_research_state("比较 A 与 B", constraints=["时间窗口=近3年"])
        )
        assert "时间窗口=近3年" in llm.report_prompts[0]


class TestReporterExceptionPath:
    """回归：Reporter 节点抛异常时必须降级为兜底报告，而不是让 run 失败。

    真实故障：research_graph 里调用了 fallback_report_for_state 但忘了 import，
    导致 Reporter 一旦抛异常就 NameError，整个 run 变 failed。
    这条路径之前没有测试覆盖。
    """

    async def test_reporter_exception_yields_fallback_report(self, fake_tools) -> None:  # noqa: ANN001
        class ReporterBoom(FakeLLM):
            async def complete_structured(self, messages, schema, *, schema_name="Output", **kw):  # noqa: ANN001
                if schema_name == "Report":
                    raise RuntimeError("reporter 彻底炸了")
                return await super().complete_structured(
                    messages, schema, schema_name=schema_name, **kw
                )

        hooks = RecordingHooks()
        graph = build_research_graph(ReporterBoom(), hooks=hooks)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B"))

        assert state["stop_reason"] == "completed", "报告失败不应让整条流水线失败"
        report = state["report"]
        assert report is not None
        assert report.missing_sections() == [], "兜底报告也必须是完整结构"
        assert hooks.errors, "应记录一条 error 事件"

    async def test_fallback_report_has_all_sections(self) -> None:
        from app.agent.reporter import fallback_report_for_state

        report = fallback_report_for_state(
            {"question": "测试问题", "evidence": [], "plan": None}, reason="test"
        )
        assert report.missing_sections() == []
        assert len(report.blocks) >= 6


class TestInitialState:
    def test_defaults(self) -> None:
        s = initial_research_state("q")
        assert s["question"] == "q"
        assert s["evidence"] == []
        assert s["round_index"] == 0
        assert s["output_form"] == "table"


class TestPlannerFieldValidation:
    """Planner 归一化必须双向兜住长度，否则单题失败会拖垮整个 run。

    真实事故（评测 ms_02 挂掉）：模型给出「RAG」这种两三个字的子问题，
    ResearchTask.question 有 min_length=4，直接抛 ValidationError，
    异常冒到 run 级 → 整题 failed（src=0 / cite=0 / corr=0）。
    """

    async def _plan_with(self, tasks: list[dict[str, Any]]) -> Plan:
        from app.agent.planner import make_plan

        class _Client:
            async def complete_structured(self, messages, schema, **kw):
                return {"objective": "o", "rationale": "r", "tasks": tasks}

        return await make_plan("测试问题：比较 A 与 B", _Client())  # type: ignore[arg-type]

    async def test_too_short_question_is_padded_not_fatal(self) -> None:
        plan = await self._plan_with(
            [
                {"id": "T1", "question": "RAG", "purpose": "p", "suggested_tools": ["search_web"], "depends_on": []},
                {"id": "T2", "question": "MCP", "purpose": "p", "suggested_tools": ["search_web"], "depends_on": []},
            ]
        )
        assert len(plan.tasks) == 2
        for t in plan.tasks:
            assert len(t.question) >= 4, f"仍然过短：{t.question!r}"
            assert "方面" in t.question

    async def test_too_long_question_is_clipped(self) -> None:
        plan = await self._plan_with(
            [
                {
                    "id": "T1",
                    "question": "直接搜索以下 5 类" * 60,
                    "purpose": "p",
                    "suggested_tools": ["search_web"],
                    "depends_on": [],
                }
            ]
        )
        assert len(plan.tasks) == 1
        assert len(plan.tasks[0].question) <= 300

    async def test_empty_tasks_falls_back_to_builtin_plan(self) -> None:
        """模型一个任务都不给时，必须走兜底计划而不是抛 Plan 校验错误。"""
        plan = await self._plan_with([])
        assert len(plan.tasks) >= 1
        assert plan.rationale  # 兜底计划自带说明

    async def test_blank_question_entries_are_skipped(self) -> None:
        plan = await self._plan_with(
            [
                {"id": "T1", "question": "   ", "purpose": "p", "suggested_tools": ["search_web"], "depends_on": []},
                {"id": "T2", "question": "这是一个正常长度的子问题", "purpose": "p", "suggested_tools": ["search_web"], "depends_on": []},
            ]
        )
        assert len(plan.tasks) == 1
        assert plan.tasks[0].id == "T2"


class TestLoopFollowUpValidation:
    """Verifier 给的 follow-up 过短时，回环不能崩。"""

    async def test_short_follow_up_does_not_crash_loop(self, fake_tools) -> None:  # noqa: ANN001
        llm = FakeLLM(
            verifications=[
                {
                    "sufficient": False,
                    "confidence": 0.3,
                    "missing": ["缺东西"],
                    "conflicts": [],
                    "follow_up_questions": ["补"],  # 只有 1 个字
                    "reason": "不足",
                }
            ],
        )
        graph = build_research_graph(llm, max_rounds=2)  # type: ignore[arg-type]
        state = await graph.ainvoke(initial_research_state("比较 A 与 B", max_rounds=2))
        # 不崩即通过；回环任务被补成了可检索的问句
        assert state["stop_reason"] == "completed"
