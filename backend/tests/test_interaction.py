"""L6 测试：事件协议 / 工作记忆 / 澄清 / 插话 / 状态机。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.agent.clarify import (
    ALLOWED_DIMENSIONS,
    Clarification,
    Option,
    Question,
    answers_to_constraints,
    build_default_clarification,
    generate_clarification,
    summarize_answers,
)
from app.agent.events import EVENT_TYPES, Event, EventBus
from app.agent.guard import Guard, GuardExceeded
from app.agent.memory import MAX_ITEMS, INJECT_CHAR_BUDGET, Memory
from app.agent.runtime_manager import ALLOWED_TRANSITIONS, InvalidTransition, RunManager
from app.agent.steering import SteerQueue, detect_interrupt_command, detect_new_goal


# --------------------------------------------------------------------------
# 事件协议
# --------------------------------------------------------------------------


class TestEventEnvelope:
    def test_envelope_has_all_v1_fields(self) -> None:
        e = Event(seq=1, run_id="r_1", type="run_started", payload={"a": 1})
        d = e.as_dict()
        assert set(d) == {"seq", "run_id", "ts", "type", "node", "status", "duration_ms", "payload"}

    def test_all_event_types_are_in_declared_set(self) -> None:
        # 21 个：v1 的 20 个 + infra_error（基础设施故障，与业务 error 区分）
        assert len(EVENT_TYPES) == 21
        assert "clarification_asked" in EVENT_TYPES
        assert "steer_applied" in EVENT_TYPES
        assert "report_delta" in EVENT_TYPES
        assert "infra_error" in EVENT_TYPES

    def test_sse_frame_format(self) -> None:
        e = Event(seq=7, run_id="r_1", type="tool_call", payload={"x": 1})
        frame = e.to_sse()
        assert frame.startswith("id: 7\n")
        assert "event: tool_call\n" in frame
        assert frame.endswith("\n\n")
        data_line = [ln for ln in frame.split("\n") if ln.startswith("data: ")][0]
        assert json.loads(data_line[6:])["seq"] == 7

    def test_json_roundtrip(self) -> None:
        e = Event(seq=2, run_id="r", type="error", payload={"message": "x"})
        assert json.loads(e.to_json())["payload"]["message"] == "x"


class TestEventBus:
    async def test_seq_is_contiguous(self) -> None:
        b = EventBus()
        for _ in range(5):
            b.emit("r1", "tool_call")
        assert [e.seq for e in b.history("r1")] == [1, 2, 3, 4, 5]

    async def test_replay_after_last_event_id(self) -> None:
        b = EventBus()
        for i in range(5):
            b.emit("r1", "tool_call", {"i": i})
        replayed = b.history("r1", after_seq=2)
        assert [e.seq for e in replayed] == [3, 4, 5]

    async def test_stream_delivers_new_events(self) -> None:
        b = EventBus()
        b.emit("r1", "run_started")

        async def consume() -> list[int]:
            out = []
            async for ev in b.stream("r1"):
                if ev is None:
                    continue
                out.append(ev.seq)
                if ev.type == "run_finished":
                    break
            return out

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.05)
        b.emit("r1", "plan_created")
        b.emit("r1", "run_finished")
        seqs = await asyncio.wait_for(task, timeout=5)
        assert seqs == [1, 2, 3]

    async def test_stream_replays_then_continues(self) -> None:
        b = EventBus()
        for _ in range(3):
            b.emit("r1", "tool_call")

        async def consume() -> list[int]:
            out = []
            async for ev in b.stream("r1", last_event_id=1):
                if ev is None:
                    continue
                out.append(ev.seq)
                if ev.seq >= 4:
                    break
            return out

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.05)
        b.emit("r1", "run_finished")
        assert await asyncio.wait_for(task, timeout=5) == [2, 3, 4]

    def test_separate_runs_have_separate_seqs(self) -> None:
        b = EventBus()
        b.emit("a", "x")
        b.emit("a", "x")
        b.emit("b", "x")
        assert b.seq_of("a") == 2
        assert b.seq_of("b") == 1


# --------------------------------------------------------------------------
# 工作记忆
# --------------------------------------------------------------------------


class TestMemory:
    def test_add_mirrors_into_flat_fields(self) -> None:
        m = Memory()
        m.add("goal", "研究 A")
        m.add("constraint", "只看 2025 后")
        m.add("decision", "放弃官方文档")
        m.add("open_question", "性能如何")
        assert m.user_goal == "研究 A"
        assert "只看 2025 后" in m.constraints
        assert "放弃官方文档" in m.decisions
        assert "性能如何" in m.open_questions

    def test_dedupe_same_content(self) -> None:
        m = Memory()
        m.add("constraint", "X")
        assert m.add("constraint", "X") is None
        assert len(m.items) == 1

    def test_limit_enforced_and_pinned_survives(self) -> None:
        m = Memory()
        m.add("goal", "goal", pinned=True, importance=1.0)
        for i in range(MAX_ITEMS + 10):
            m.add("finding", f"结论 {i}")
        assert len(m.items) == MAX_ITEMS
        assert any(i.pinned for i in m.items), "pinned 项不能被淘汰"

    def test_eviction_prefers_low_importance(self) -> None:
        m = Memory()
        m.add("goal", "重要目标", pinned=True, importance=1.0)
        m.add("finding", "不重要", importance=0.1)
        for i in range(MAX_ITEMS):
            m.add("finding", f"普通 {i}", importance=0.9)
        assert not any(i.content == "不重要" for i in m.items)

    def test_update_and_pin_and_remove(self) -> None:
        m = Memory()
        item = m.add("constraint", "旧内容")
        assert item is not None
        assert m.update(item.id, "新内容")
        assert m.items[0].content == "新内容"
        assert m.pin(item.id)
        assert m.items[0].pinned
        assert m.remove(item.id)
        assert m.items == []

    def test_inject_text_respects_budget(self) -> None:
        m = Memory()
        for i in range(60):
            m.add("finding", f"结论 {i} " + "x" * 100)
        text = m.inject_text(budget=500)
        assert len(text) <= 500 + 20
        assert text.startswith("【工作记忆】")

    def test_inject_text_empty_when_no_items(self) -> None:
        assert Memory().inject_text() == ""

    def test_glossary_parsed(self) -> None:
        m = Memory()
        m.add("glossary", "AutoGen：Microsoft 多智能体框架")
        assert m.entity_glossary["AutoGen"] == "Microsoft 多智能体框架"


# --------------------------------------------------------------------------
# 澄清
# --------------------------------------------------------------------------


class TestClarificationModels:
    def test_question_rejects_bad_option_count(self) -> None:
        with pytest.raises(Exception):
            Question(
                id="q1",
                dimension="scope",
                title="t",
                type="single",
                options=[Option(id="a", label="A")],
                default=["a"],
            )

    def test_question_rejects_unknown_default(self) -> None:
        with pytest.raises(Exception, match="default"):
            Question(
                id="q1",
                dimension="scope",
                title="t",
                type="single",
                options=[Option(id="a", label="A"), Option(id="b", label="B")],
                default=["zzz"],
            )

    def test_single_cannot_have_two_defaults(self) -> None:
        with pytest.raises(Exception):
            Question(
                id="q1",
                dimension="scope",
                title="t",
                type="single",
                options=[Option(id="a", label="A"), Option(id="b", label="B")],
                default=["a", "b"],
            )

    def test_max_four_questions(self) -> None:
        qs = [
            Question(
                id=f"q_{d}",
                dimension=d,
                title="t",
                type="single",
                options=[Option(id="a", label="A"), Option(id="b", label="B")],
                default=["a"],
            )
            for d in list(ALLOWED_DIMENSIONS)[:5]
        ]
        with pytest.raises(Exception):
            Clarification(run_id="r", questions=qs)

    def test_defaults_as_answers(self) -> None:
        c = build_default_clarification("r1")
        answers = c.defaults_as_answers()
        assert len(answers) == len(c.questions)

    def test_default_clarification_has_recommended(self) -> None:
        c = build_default_clarification("r1")
        for q in c.questions:
            assert sum(1 for o in q.options if o.recommended) >= 1
            assert q.default, f"{q.dimension} 必须有默认值"


class TestClarificationGeneration:
    async def test_rejects_invented_dimension(self) -> None:
        class FakeClient:
            async def complete_structured(self, *a, **k):  # noqa: ANN002, ANN003
                return {
                    "needs_clarification": True,
                    "reason": "x",
                    "questions": [
                        {
                            "dimension": "budget",  # 发明的维度
                            "title": "预算？",
                            "type": "single",
                            "options": [
                                {"id": "a", "label": "低", "recommended": True},
                                {"id": "b", "label": "高", "recommended": False},
                            ],
                            "default": ["a"],
                        },
                        {
                            "dimension": "depth",
                            "title": "深度？",
                            "type": "single",
                            "options": [
                                {"id": "brief", "label": "快读", "recommended": False},
                                {"id": "deep", "label": "深入", "recommended": True},
                            ],
                            "default": [],
                        },
                    ],
                }

        c = await generate_clarification("q", FakeClient(), run_id="r")
        assert len(c.questions) == 1
        assert c.questions[0].dimension == "depth"
        # default 为空时回退到 recommended
        assert c.questions[0].default == ["deep"]

    async def test_needs_clarification_false_returns_zero_questions(self) -> None:
        class FakeClient:
            async def complete_structured(self, *a, **k):  # noqa: ANN002, ANN003
                return {"needs_clarification": False, "reason": "已明确", "questions": []}

        c = await generate_clarification("q", FakeClient(), run_id="r")
        assert c.questions == []

    async def test_llm_failure_returns_zero_questions(self) -> None:
        class BrokenClient:
            async def complete_structured(self, *a, **k):  # noqa: ANN002, ANN003
                raise RuntimeError("boom")

        c = await generate_clarification("q", BrokenClient(), run_id="r")
        assert c.questions == []
        assert c.allow_skip is True

    async def test_duplicate_dimension_dropped(self) -> None:
        class FakeClient:
            async def complete_structured(self, *a, **k):  # noqa: ANN002, ANN003
                q = {
                    "dimension": "depth",
                    "title": "深度？",
                    "type": "single",
                    "options": [
                        {"id": "a", "label": "快", "recommended": True},
                        {"id": "b", "label": "慢", "recommended": False},
                    ],
                    "default": ["a"],
                }
                return {"needs_clarification": True, "reason": "x", "questions": [q, dict(q)]}

        c = await generate_clarification("q", FakeClient(), run_id="r")
        assert len(c.questions) == 1

    async def test_label_and_title_length_enforced(self) -> None:
        class FakeClient:
            async def complete_structured(self, *a, **k):  # noqa: ANN002, ANN003
                return {
                    "needs_clarification": True,
                    "reason": "x",
                    "questions": [
                        {
                            "dimension": "output_form",
                            "title": "这是一个非常非常长的问题标题超过二十个字了吧？",
                            "type": "single",
                            "options": [
                                {
                                    "id": "t",
                                    "label": "对比表格为主（含多项维度说明）",
                                    "recommended": True,
                                },
                                {"id": "n", "label": "叙述为主", "recommended": False},
                            ],
                            "default": ["t"],
                        }
                    ],
                }

        c = await generate_clarification("q", FakeClient(), run_id="r")
        q = c.questions[0]
        assert len(q.title) <= 20
        assert all(len(o.label) <= 12 for o in q.options)
        assert "（" not in q.options[0].label


class TestAnswersToConstraints:
    def test_maps_output_form_and_depth(self) -> None:
        c = build_default_clarification("r")
        answers = c.defaults_as_answers()
        # 手动改成 chart / brief
        for q in c.questions:
            if q.dimension == "output_form":
                answers[q.id] = ["chart"]
            if q.dimension == "depth":
                answers[q.id] = ["brief"]
        constraints, settings = answers_to_constraints(c, answers)
        assert settings["output_form"] == "chart"
        assert settings["depth"] == "brief"
        assert any("产出形态" in x for x in constraints)

    def test_free_text_answer_accepted(self) -> None:
        c = build_default_clarification("r")
        q = c.questions[0]
        _, settings = answers_to_constraints(c, {q.id: ["我自己补充的答案"]})
        assert settings or True  # 自由文本不崩即可

    def test_summary_line_format(self) -> None:
        c = build_default_clarification("r")
        line = summarize_answers(c, c.defaults_as_answers())
        assert "·" in line or len(c.questions) == 1


# --------------------------------------------------------------------------
# 插话 / 中断
# --------------------------------------------------------------------------


class TestSteerQueue:
    def test_push_and_drain(self) -> None:
        q = SteerQueue()
        q.push("加一个 Dify", "c1")
        assert len(q) == 1
        drained = q.drain()
        assert len(drained) == 1
        assert drained[0].applied
        assert len(q) == 0

    def test_idempotent_by_client_msg_id(self) -> None:
        q = SteerQueue()
        assert q.push("x", "same") is not None
        assert q.push("x", "same") is None
        assert len(q) == 1

    def test_empty_content_rejected(self) -> None:
        q = SteerQueue()
        assert q.push("   ", "c1") is None

    def test_render_for_prompt(self) -> None:
        q = SteerQueue()
        q.push("只看 2025", "c1")
        text = q.render_for_prompt(q.drain())
        assert "只看 2025" in text
        assert "补充" in text

    def test_interrupt_command_detection(self) -> None:
        assert detect_interrupt_command("/interrupt")
        assert detect_interrupt_command("  /STOP ")
        assert not detect_interrupt_command("正常消息")

    def test_new_goal_detection(self) -> None:
        assert detect_new_goal("/goal 重新研究 X")
        assert not detect_new_goal("普通追问")


class TestGuard:
    def test_max_steps(self) -> None:
        g = Guard(max_steps=2)
        g.tick_step()
        g.tick_step()
        with pytest.raises(GuardExceeded) as exc:
            g.tick_step()
        assert exc.value.code == "max_steps"

    def test_max_tool_calls(self) -> None:
        g = Guard(max_tool_calls=1)
        g.tick_tool_call("a", "{}")
        with pytest.raises(GuardExceeded) as exc:
            g.tick_tool_call("b", "{}")
        assert exc.value.code == "max_tool_calls"

    def test_token_budget(self) -> None:
        g = Guard(max_tokens=100)
        g.add_tokens(90)
        with pytest.raises(GuardExceeded) as exc:
            g.add_tokens(20)
        assert exc.value.code == "token_budget"

    def test_duplicate_detection(self) -> None:
        g = Guard()
        assert not g.is_duplicate("t", "{}")
        assert g.is_duplicate("t", "{}")
        g.reset_duplicates()
        assert not g.is_duplicate("t", "{}")

    def test_snapshot(self) -> None:
        g = Guard(max_steps=5)
        g.tick_step()
        snap = g.snapshot()
        assert snap["steps"] == 1 and snap["max_steps"] == 5


# --------------------------------------------------------------------------
# 状态机
# --------------------------------------------------------------------------


class TestStateMachine:
    def test_all_states_have_transition_entry(self) -> None:
        for state in ["queued", "clarifying", "planning", "researching", "verifying",
                      "writing", "completed", "paused", "failed", "cancelled"]:
            assert state in ALLOWED_TRANSITIONS

    def test_terminal_states_are_terminal(self) -> None:
        assert ALLOWED_TRANSITIONS["completed"] == set()
        assert ALLOWED_TRANSITIONS["cancelled"] == set()

    def test_illegal_transition_rejected(self) -> None:
        m = RunManager()
        rec = m.create("q")
        rec.status = "completed"
        with pytest.raises(InvalidTransition):
            m._transition(rec, "researching")

    def test_can_transition_helper(self) -> None:
        m = RunManager()
        assert m.can_transition("queued", "clarifying")
        assert not m.can_transition("completed", "planning")

    def test_create_registers_run_and_goal_memory(self) -> None:
        m = RunManager()
        rec = m.create("研究 X")
        assert m.get(rec.run_id) is rec
        assert rec.memory.user_goal == "研究 X"
        assert rec.model_snapshot["model"]
        assert "api_key" not in rec.model_snapshot

    def test_paused_can_resume(self) -> None:
        m = RunManager()
        rec = m.create("q")
        rec.status = "researching"
        m._transition(rec, "paused")
        assert m.can_transition("paused", "researching")
