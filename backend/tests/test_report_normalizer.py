"""L5 测试：报告块归一化（针对实测失败模式的回归）。

真实故障：模型输出 15 个 block 但**没有一个带 type 字段**，
导致 discriminated union 全部报 union_tag_not_found，整份报告作废。
本文件锁死「按形状反推类型」这条修复。
"""

from __future__ import annotations

import pytest

from app.agent.report_normalizer import infer_block_type, normalize_report_payload
from app.agent.report_schema import Report


class TestInferBlockType:
    @pytest.mark.parametrize(
        ("block", "expected"),
        [
            ({"level": 2, "text": "Executive Summary"}, "heading"),
            ({"text": "一段正文"}, "paragraph"),
            ({"items": ["a", "b"]}, "bullet_list"),
            ({"columns": ["a", "b"], "rows": [["1", "2"]]}, "table"),
            ({"chart_type": "bar", "title": "t", "series": []}, "chart"),
            ({"variant": "warning", "text": "注意"}, "callout"),
            ({"source_ids": ["S1"]}, "citation_group"),
        ],
    )
    def test_infers_from_shape(self, block: dict, expected: str) -> None:
        assert infer_block_type(block) == expected

    def test_explicit_type_wins(self) -> None:
        assert infer_block_type({"type": "table", "columns": ["a"], "rows": []}) == "table"

    def test_type_alias_mapped(self) -> None:
        assert infer_block_type({"type": "bullets", "items": ["x"]}) == "bullet_list"
        assert infer_block_type({"type": "h2", "text": "t"}) == "heading"

    def test_unknown_returns_none(self) -> None:
        assert infer_block_type({"weird": 1}) is None


class TestNormalizeMissingType:
    def test_the_actual_failure_case(self) -> None:
        """复刻线上真实输出：全部 block 缺 type。"""
        payload = {
            "title": "研究报告：比较 A 与 B",
            "blocks": [
                {"level": 2, "text": "Executive Summary"},
                {"text": "LangGraph 是低层编排框架 [S1]。"},
                {"level": 2, "text": "Research Method"},
                {"text": "本研究通过检索完成。"},
                {"level": 2, "text": "Main Findings"},
                {"text": "在架构设计上三者不同 [S2]。"},
                {"level": 2, "text": "Comparison"},
                {"text": "以下对比表："},
                {
                    "columns": ["维度", "LangGraph", "CrewAI"],
                    "rows": [["定位", "低层", "高层"], ["学习曲线", "陡", "平缓"]],
                },
                {"level": 2, "text": "Conclusion"},
                {"text": "按需选择。"},
                {"level": 2, "text": "Sources"},
                {"items": ["S1", "S2"]},
            ],
        }
        normalized = normalize_report_payload(payload)
        report = Report.model_validate(normalized)

        assert report.title == "研究报告：比较 A 与 B"
        assert report.missing_sections() == []
        assert len(report.tables()) == 1
        table = report.tables()[0]
        assert table.columns == ["维度", "LangGraph", "CrewAI"]
        assert table.rows[0] == ["定位", "低层", "高层"]
        # items 被识别成 citation_group
        assert any(b.type == "citation_group" for b in report.blocks)

    def test_paragraph_with_title_field_not_misread(self) -> None:
        normalized = normalize_report_payload(
            {"blocks": [{"title": "这是一个段落的内容", "content": "正文"}]}
        )
        assert normalized["blocks"][0]["type"] in {"paragraph", "heading"}


class TestNormalizeShapes:
    def test_table_rows_from_dicts(self) -> None:
        normalized = normalize_report_payload(
            {
                "blocks": [
                    {
                        "columns": ["名称", "值"],
                        "rows": [{"名称": "A", "值": "1"}, {"名称": "B", "值": "2"}],
                    }
                ]
            }
        )
        assert normalized["blocks"][0]["rows"] == [["A", "1"], ["B", "2"]]

    def test_table_rows_from_column_dict(self) -> None:
        normalized = normalize_report_payload(
            {"blocks": [{"columns": ["a", "b"], "rows": {"a": [1, 2], "b": [3, 4]}}]}
        )
        assert normalized["blocks"][0]["rows"] == [["1", "3"], ["2", "4"]]

    def test_table_ragged_rows_padded(self) -> None:
        normalized = normalize_report_payload(
            {"blocks": [{"columns": ["a", "b", "c"], "rows": [["1"], ["1", "2"]]}]}
        )
        assert normalized["blocks"][0]["rows"] == [["1", "", ""], ["1", "2", ""]]

    def test_chart_points_from_label_value_dict(self) -> None:
        normalized = normalize_report_payload(
            {
                "blocks": [
                    {
                        "chart_type": "pie",
                        "title": "占比",
                        "series": [{"name": "占比", "data": {"A": 60, "B": 40}}],
                        "source_refs": ["S1"],
                    }
                ]
            }
        )
        chart = normalized["blocks"][0]
        assert chart["series"][0]["data"] == [
            {"label": "A", "value": 60},
            {"label": "B", "value": 40},
        ]

    def test_chart_flat_points_wrapped_into_series(self) -> None:
        normalized = normalize_report_payload(
            {
                "blocks": [
                    {
                        "chart_type": "bar",
                        "title": "t",
                        "series": [{"label": "A", "value": 1}, {"label": "B", "value": 2}],
                        "source_refs": ["S1"],
                    }
                ]
            }
        )
        series = normalized["blocks"][0]["series"]
        assert len(series) == 1
        assert len(series[0]["data"]) == 2

    def test_invalid_chart_type_falls_back_to_bar(self) -> None:
        normalized = normalize_report_payload(
            {
                "blocks": [
                    {
                        "chart_type": "radar",
                        "title": "t",
                        "series": [{"name": "s", "data": [{"label": "A", "value": 1}]}],
                        "source_refs": ["S1"],
                    }
                ]
            }
        )
        assert normalized["blocks"][0]["chart_type"] == "bar"

    def test_heading_level_string_coerced(self) -> None:
        normalized = normalize_report_payload({"blocks": [{"level": "h3", "text": "标题"}]})
        assert normalized["blocks"][0]["level"] == 3

    def test_heading_level_clamped(self) -> None:
        normalized = normalize_report_payload(
            {"blocks": [{"level": 9, "text": "标题"}, {"level": 0, "text": "标题2"}]}
        )
        assert normalized["blocks"][0]["level"] == 4
        assert normalized["blocks"][1]["level"] == 1

    def test_bullet_list_string_becomes_list(self) -> None:
        normalized = normalize_report_payload({"blocks": [{"items": "只有一条"}]})
        assert normalized["blocks"][0]["items"] == ["只有一条"]

    def test_source_refs_string_becomes_list(self) -> None:
        normalized = normalize_report_payload(
            {"blocks": [{"text": "正文", "source_refs": "S1"}]}
        )
        assert normalized["blocks"][0]["source_refs"] == ["S1"]

    def test_callout_invalid_variant_defaults_info(self) -> None:
        normalized = normalize_report_payload(
            {"blocks": [{"variant": "danger", "text": "注意"}]}
        )
        assert normalized["blocks"][0]["variant"] == "info"

    def test_nested_report_key_unwrapped(self) -> None:
        normalized = normalize_report_payload(
            {"report": {"title": "内层", "blocks": [{"text": "正文"}]}}
        )
        assert normalized["title"] == "内层"
        assert len(normalized["blocks"]) == 1


class TestInlineCitationHarvest:
    """回归：模型把 [S8] 写进正文但 source_refs 留空（实测发生）。"""

    def test_paragraph_refs_extracted(self) -> None:
        n = normalize_report_payload(
            {"blocks": [{"text": "LangGraph 用图模型 [S8][S13]，CrewAI 用角色协作 [S21]。"}]}
        )
        assert n["blocks"][0]["source_refs"] == ["S8", "S13", "S21"]

    def test_bullet_items_refs_extracted(self) -> None:
        n = normalize_report_payload({"blocks": [{"items": ["要点一 [S1]", "要点二 [S2]"]}]})
        assert n["blocks"][0]["source_refs"] == ["S1", "S2"]

    def test_table_cells_refs_extracted(self) -> None:
        n = normalize_report_payload(
            {
                "blocks": [
                    {
                        "columns": ["维度", "A"],
                        "rows": [["定位", "低层 [S8]"], ["生态", "强 [S19]"]],
                    }
                ]
            }
        )
        assert n["blocks"][0]["source_refs"] == ["S8", "S19"]

    def test_existing_refs_merged_not_replaced(self) -> None:
        n = normalize_report_payload(
            {"blocks": [{"text": "正文 [S5]", "source_refs": ["S1"]}]}
        )
        assert n["blocks"][0]["source_refs"] == ["S1", "S5"]

    def test_no_refs_stays_empty(self) -> None:
        n = normalize_report_payload({"blocks": [{"text": "没有任何角标的正文"}]})
        assert n["blocks"][0].get("source_refs", []) == []

    def test_dedupes_repeated_refs(self) -> None:
        n = normalize_report_payload(
            {"blocks": [{"text": "[S8] 和 [S8] 还有 [S8]"}]}
        )
        assert n["blocks"][0]["source_refs"] == ["S8"]


class TestTitleCleaning:
    """回归：模型把约束说明拼进 title，超 120 字后整份报告校验失败、run 变 failed。"""

    def test_long_title_truncated_to_limit(self) -> None:
        long = "研究报告：" + "x" * 300
        n = normalize_report_payload({"title": long, "blocks": [{"text": "正文"}]})
        assert len(n["title"]) <= 120

    def test_meta_suffix_stripped(self) -> None:
        n = normalize_report_payload(
            {
                "title": "研究报告：比较 A 与 B [constraints: output_form=table]",
                "blocks": [{"text": "正文"}],
            }
        )
        assert "output_form" not in n["title"]
        assert n["title"].startswith("研究报告：比较 A 与 B")

    def test_chinese_meta_suffix_stripped(self) -> None:
        n = normalize_report_payload(
            {"title": "研究报告：比较 A 与 B，约束：只看近三年，output_form=table"}
        )
        assert "约束" not in n["title"]
        assert "output_form" not in n["title"]

    def test_empty_title_falls_back(self) -> None:
        n = normalize_report_payload({"title": "", "blocks": [{"text": "正文"}]})
        assert n["title"] == "研究报告"

    def test_reasonable_title_unchanged(self) -> None:
        n = normalize_report_payload({"title": "LangGraph 与 CrewAI 架构对比"})
        assert n["title"] == "LangGraph 与 CrewAI 架构对比"

    def test_normalized_title_passes_schema(self) -> None:
        """归一化后的 title 必须能通过 Report 的 120 字校验。"""
        n = normalize_report_payload(
            {"title": "研究报告：" + "很长的标题" * 50, "blocks": [{"text": "正文"}]}
        )
        Report.model_validate(n)


class TestNormalizeRobustness:
    def test_drops_unrecognizable_blocks(self) -> None:
        normalized = normalize_report_payload(
            {"blocks": [{"weird": 1}, {"text": "正常"}]}
        )
        assert len(normalized["blocks"]) == 1

    def test_empty_blocks_ok(self) -> None:
        assert normalize_report_payload({"title": "t", "blocks": []})["blocks"] == []

    def test_non_dict_payload(self) -> None:
        assert normalize_report_payload("垃圾")["blocks"] == []

    def test_none_payload(self) -> None:
        assert normalize_report_payload(None)["blocks"] == []

    def test_blocks_as_single_dict(self) -> None:
        normalized = normalize_report_payload({"blocks": {"text": "单块"}})
        assert len(normalized["blocks"]) == 1
