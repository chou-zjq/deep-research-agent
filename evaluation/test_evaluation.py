"""L10 测试：评测指标 + Planner 预算控制。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from app.agent.models import Plan, ResearchTask  # noqa: E402
from app.agent.planner import apply_budget, looks_simple  # noqa: E402
from evaluation.metrics import (  # noqa: E402
    CaseResult,
    aggregate,
    compute_answer_correctness,
    compute_citation_accuracy,
    compute_tool_accuracy,
    diagnose,
    p95,
)


class TestCitationAccuracy:
    def test_all_valid(self) -> None:
        acc, total, valid = compute_citation_accuracy(["S1", "S2"], {"S1", "S2"})
        assert acc == 1.0 and total == 2 and valid == 2

    def test_partial(self) -> None:
        acc, total, valid = compute_citation_accuracy(["S1", "S99"], {"S1"})
        assert acc == 0.5 and total == 2 and valid == 1

    def test_no_citations_scores_zero_not_one(self) -> None:
        """没有引用不能算「引用全对」——这是容易写错的地方。"""
        acc, total, valid = compute_citation_accuracy([], {"S1"})
        assert acc == 0.0 and total == 0


class TestAnswerCorrectness:
    def test_all_hit(self) -> None:
        acc, hit, missed = compute_answer_correctness("LangGraph 用图模型", ["LangGraph", "图"])
        assert acc == 1.0 and not missed

    def test_partial(self) -> None:
        acc, hit, missed = compute_answer_correctness("LangGraph 是框架", ["LangGraph", "CrewAI"])
        assert acc == 0.5
        assert "CrewAI" in missed

    def test_case_insensitive(self) -> None:
        acc, _, _ = compute_answer_correctness("langgraph", ["LangGraph"])
        assert acc == 1.0

    def test_no_keywords_means_pass(self) -> None:
        acc, _, _ = compute_answer_correctness("任意内容", [])
        assert acc == 1.0

    def test_synonym_counts_as_hit(self) -> None:
        """同义表述不该判 miss（实测：「写前日志」vs 关键词「预写」）。"""
        acc, hit, missed = compute_answer_correctness(
            "WAL 即 Write-Ahead Logging，写前日志机制", ["预写"]
        )
        assert acc == 1.0 and hit == ["预写"] and missed == []

    def test_synonym_does_not_overreach(self) -> None:
        """同义词表必须显式：表里没有的词仍然按字面判 miss。"""
        acc, _, missed = compute_answer_correctness("WAL 即写前日志", ["两阶段提交"])
        assert acc == 0.0 and missed == ["两阶段提交"]


class TestToolAccuracy:
    def test_all_required_used(self) -> None:
        assert compute_tool_accuracy(["search_web", "calculate"], ["search_web", "calculate"]) == 1.0

    def test_missing_one(self) -> None:
        assert compute_tool_accuracy(["search_web"], ["search_web", "calculate"]) == 0.5

    def test_no_requirement_is_full_score(self) -> None:
        assert compute_tool_accuracy(["search_web"], []) == 1.0


class TestP95:
    def test_single_value(self) -> None:
        assert p95([42.0]) == 42.0

    def test_uses_nearest_rank(self) -> None:
        assert p95([1, 2, 3, 4, 5, 100]) == 100

    def test_empty(self) -> None:
        assert p95([]) == 0.0


class TestAggregate:
    def _r(self, cid: str, cat: str, *, ok: bool = True, **kw) -> CaseResult:
        r = CaseResult(case_id=cid, category=cat, question="q")
        r.status = "completed" if ok else "failed"
        r.task_success = ok
        r.citation_accuracy = kw.get("cite", 1.0)
        r.answer_correctness = kw.get("corr", 1.0)
        r.tool_selection_accuracy = 1.0
        r.duration_ms = kw.get("dur", 1000)
        r.tokens = kw.get("tok", 100)
        r.source_count = kw.get("src", 5)
        return r

    def test_overall_metrics(self) -> None:
        rows = [
            self._r("a", "simple_fact"),
            self._r("b", "simple_fact", ok=False),
            self._r("c", "comparison"),
        ]
        agg = aggregate(rows)
        assert agg["overall"]["count"] == 3
        assert agg["overall"]["task_success_rate"] == pytest.approx(2 / 3, abs=1e-4)
        assert "simple_fact" in agg["by_category"]
        assert "comparison" in agg["by_category"]

    def test_failed_ids_listed(self) -> None:
        rows = [self._r("x", "conflict", ok=False), self._r("y", "conflict")]
        agg = aggregate(rows)
        assert "x" in agg["by_category"]["conflict"]["failed_ids"]

    def test_success_rate_counts_task_success_not_completion(self) -> None:
        """回归：跑完 ≠ 合格。

        实测一轮 10 题里有 4 题不合格（0 证据 / 没报出冲突），
        旧口径按 ``status == completed`` 算成功率，汇总仍写「100%」。
        """
        ok = self._r("a", "comparison")
        bad = self._r("b", "comparison")
        bad.task_success = False  # 跑完了，但报告不合格

        agg = aggregate([ok, bad])

        assert agg["overall"]["task_success_rate"] == 0.5
        assert agg["overall"]["pass_count"] == 1
        assert agg["overall"]["completed"] == 2
        assert agg["by_category"]["comparison"]["task_success_rate"] == 0.5
        assert agg["by_category"]["comparison"]["failed_ids"] == ["b"]
        assert any("b" in h for h in diagnose(agg))

    def test_empty(self) -> None:
        assert aggregate([])["count"] == 0


class TestDiagnose:
    def test_flags_low_citation(self) -> None:
        rows = [CaseResult(case_id="a", category="cmp", question="q")]
        rows[0].status = "completed"
        rows[0].citation_accuracy = 0.3
        rows[0].answer_correctness = 1.0
        rows[0].source_count = 5
        agg = aggregate(rows)
        hints = diagnose(agg)
        assert any("引用准确率" in h for h in hints)

    def test_no_chart_hint_when_no_case_expects_chart(self) -> None:
        """评测走 skip_clarify → output_form=table，chart_rate=0 是正常的。

        回归：这一条以前会恒定输出「图表产出率极低」，
        每轮评测都在把人往错误方向带。
        """
        rows = [CaseResult(case_id="a", category="c", question="q")]
        rows[0].status = "completed"
        rows[0].citation_accuracy = 1.0
        rows[0].answer_correctness = 1.0
        rows[0].has_chart = False
        rows[0].expected_form = "table"
        agg = aggregate(rows)
        assert agg["overall"]["chart_expected"] == 0
        assert not any("图表" in h for h in diagnose(agg))

    def test_flags_missing_chart_when_expected(self) -> None:
        rows = [CaseResult(case_id="a", category="c", question="q")]
        rows[0].status = "completed"
        rows[0].citation_accuracy = 1.0
        rows[0].answer_correctness = 1.0
        rows[0].has_chart = False
        rows[0].expected_form = "chart"
        agg = aggregate(rows)
        assert agg["overall"]["chart_expected"] == 1
        assert any("图表" in h for h in diagnose(agg))


class TestDatasetIntegrity:
    def test_dataset_covers_all_eight_categories(self) -> None:
        data = json.loads(
            (ROOT / "evaluation" / "dataset.json").read_text(encoding="utf-8")
        )
        cases = data["cases"]
        declared = set(data["meta"]["categories"])
        actual = {c["category"] for c in cases}
        assert actual == declared
        assert len(cases) >= 30, "数据集至少 30 题"

    def test_no_duplicate_ids(self) -> None:
        data = json.loads(
            (ROOT / "evaluation" / "dataset.json").read_text(encoding="utf-8")
        )
        ids = [c["id"] for c in data["cases"]]
        assert len(ids) == len(set(ids))

    def test_every_case_has_required_fields(self) -> None:
        data = json.loads(
            (ROOT / "evaluation" / "dataset.json").read_text(encoding="utf-8")
        )
        for c in data["cases"]:
            assert c["question"]
            assert c["category"]
            assert isinstance(c.get("expected_keywords"), list)


class TestPlannerBudget:
    def _plan(self, n: int) -> Plan:
        return Plan(
            objective="o",
            tasks=[
                ResearchTask(id=f"T{i}", question=f"子问题{i}是什么") for i in range(1, n + 1)
            ],
        )

    def test_simple_question_capped_at_two(self) -> None:
        plan = apply_budget(self._plan(4), question="LangGraph 是哪个团队开发的？")
        assert len(plan.tasks) == 2

    def test_comparison_question_keeps_more(self) -> None:
        plan = apply_budget(self._plan(4), question="比较 LangGraph 与 CrewAI 的差异")
        assert len(plan.tasks) == 4

    def test_brief_depth_capped_at_three(self) -> None:
        plan = apply_budget(self._plan(4), question="分析 Agent 框架生态", depth="brief")
        assert len(plan.tasks) == 3

    def test_already_small_plan_untouched(self) -> None:
        plan = apply_budget(self._plan(2), question="比较 A 与 B")
        assert len(plan.tasks) == 2

    def test_objective_preserved(self) -> None:
        plan = apply_budget(self._plan(5), question="X 是什么")
        assert plan.objective == "o"

    def test_looks_simple_rejects_comparison(self) -> None:
        assert not looks_simple("比较 A 与 B 是什么差异")
        assert looks_simple("A 是什么")
        assert not looks_simple("为什么说 SSE 适合事件流")
