"""L8 回归：澄清答案 → 下游设置的语义映射。

真实故障：模型给出的 option id 是 overview/report/table_chart 这类自造值，
按 id 直接查表会落空，output_form / depth 静默失效 —— 用户的选择变成装饰。
本文件锁死「按 id → label → description 三级关键词匹配」这条修复。
"""

from __future__ import annotations

import pytest

from app.agent.clarify import (
    Clarification,
    Option,
    Question,
    _clean_description,
    answers_to_constraints,
)


def _clar(**questions: tuple[list[Option], list[str]]) -> Clarification:
    qs = []
    for dim, (options, default) in questions.items():
        qs.append(
            Question(
                id=f"q_{dim}",
                dimension=dim,
                title=f"{dim}？",
                type="single" if len(default) == 1 else "multi",
                options=options,
                default=default,
            )
        )
    return Clarification(run_id="r", questions=qs)


class TestOutputFormMapping:
    @pytest.mark.parametrize(
        ("opt_id", "label", "expected"),
        [
            ("table", "对比表格", "table"),
            ("chart", "图表展示", "chart"),
            ("narrative", "叙述分析", "narrative"),
            ("table_chart", "图表为主", "chart"),
            ("viz", "可视化呈现", "chart"),
            ("text", "文字叙述", "narrative"),
            ("compare", "对比表为主", "table"),
        ],
    )
    def test_maps_invented_ids(self, opt_id: str, label: str, expected: str) -> None:
        c = _clar(
            output_form=(
                [
                    Option(id=opt_id, label=label, recommended=True),
                    Option(id="other1", label="甲"),
                    Option(id="other2", label="乙"),
                ],
                [opt_id],
            )
        )
        _, settings = answers_to_constraints(c, {f"q_output_form": [opt_id]})
        assert settings["output_form"] == expected


class TestDepthMapping:
    @pytest.mark.parametrize(
        ("opt_id", "label", "expected"),
        [
            ("brief", "快读版", "brief"),
            ("overview", "概览级", "brief"),
            ("quick", "快速了解", "brief"),
            ("deep", "深入级", "deep"),
            ("report", "完整报告", "deep"),
            ("detailed", "深度长文", "deep"),
            ("standard", "标准报告", "standard"),
            ("normal", "常规篇幅", "standard"),
        ],
    )
    def test_maps_invented_ids(self, opt_id: str, label: str, expected: str) -> None:
        c = _clar(
            depth=(
                [
                    Option(id=opt_id, label=label, recommended=True),
                    Option(id="zzz1", label="甲"),
                    Option(id="zzz2", label="乙"),
                ],
                [opt_id],
            )
        )
        _, settings = answers_to_constraints(c, {f"q_depth": [opt_id]})
        assert settings["depth"] == expected


class TestCompareAxesMapping:
    def test_maps_axes_by_keyword(self) -> None:
        c = _clar(
            compare_axes=(
                [
                    Option(id="arch", label="技术架构", recommended=True),
                    Option(id="eco", label="生态与社区"),
                    Option(id="usability", label="易用性"),
                    Option(id="scenario", label="使用场景"),
                ],
                ["arch", "eco", "usability", "scenario"],
            )
        )
        _, settings = answers_to_constraints(
            c, {"q_compare_axes": ["arch", "eco", "usability", "scenario"]}
        )
        axes = settings["compare_axes"]
        assert "功能" in axes  # arch → 功能
        assert "生态与社区" in axes
        assert "学习成本" in axes  # usability → 学习成本
        assert "适用场景" in axes

    def test_free_text_axis_kept(self) -> None:
        c = _clar(
            compare_axes=(
                [
                    Option(id="a", label="功能", recommended=True),
                    Option(id="b", label="生态"),
                ],
                ["a"],
            )
        )
        _, settings = answers_to_constraints(c, {"q_compare_axes": ["我自己关心的维度"]})
        assert "我自己关心的维度" in settings["compare_axes"]

    def test_single_option_covering_multiple_axes(self) -> None:
        """一个选项可能同时覆盖多个维度（「架构+适用场景」），不能只取第一个。"""
        c = _clar(
            compare_axes=(
                [
                    Option(id="axes_both", label="架构+适用场景", recommended=True),
                    Option(id="axes_arch", label="仅架构对比"),
                    Option(id="axes_scene", label="仅适用场景"),
                ],
                ["axes_both"],
            )
        )
        _, settings = answers_to_constraints(c, {"q_compare_axes": ["axes_both"]})
        axes = settings["compare_axes"]
        assert "功能" in axes and "适用场景" in axes
        assert len(axes) >= 2

    def test_empty_falls_back_to_default_axes(self) -> None:
        c = _clar(
            compare_axes=(
                [Option(id="a", label="功能", recommended=True), Option(id="b", label="生态")],
                ["a"],
            )
        )
        _, settings = answers_to_constraints(c, {"q_compare_axes": ["完全无关的标签xyz"]})
        assert settings["compare_axes"], "至少要有默认维度，不能空"


class TestDescriptionTrimming:
    def test_breaks_at_punctuation(self) -> None:
        raw = "架构图、Agent设计、状态管理等底层机制"
        out = _clean_description(raw, limit=20)
        assert out is not None
        assert len(out) <= 20
        # 不应在词中间硬切出「底层机」这种半截
        assert not out.endswith("底层机")

    def test_short_description_untouched(self) -> None:
        assert _clean_description("很短", limit=20) == "很短"

    def test_none_returns_none(self) -> None:
        assert _clean_description(None) is None


class TestConstraintsText:
    def test_human_readable_constraints(self) -> None:
        c = _clar(
            output_form=(
                [Option(id="chart", label="图表为主", recommended=True), Option(id="t", label="表格")],
                ["chart"],
            )
        )
        constraints, _ = answers_to_constraints(c, {"q_output_form": ["chart"]})
        assert any("产出形态" in x and "图表为主" in x for x in constraints)
