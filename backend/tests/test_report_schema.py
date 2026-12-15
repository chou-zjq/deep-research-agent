"""L5 测试：报告块 schema 的硬性规则 + Markdown 降级导出 + 领域模型。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agent.models import (
    Evidence,
    Plan,
    ResearchTask,
    VerificationResult,
    domain_of,
    make_evidence_id,
    url_fingerprint,
)
from app.agent.report_schema import (
    SECTION_ORDER,
    Chart,
    Report,
    Table,
    block_schema_for_prompt,
)


def _full_report(**overrides) -> dict:
    """一份满足全部硬性规则的最小报告。"""
    blocks = [
        {"type": "heading", "level": 2, "text": "Executive Summary"},
        {"type": "paragraph", "text": "结论摘要。", "source_refs": ["S1"]},
        {"type": "heading", "level": 2, "text": "Research Method"},
        {"type": "paragraph", "text": "检索了 3 个来源。"},
        {"type": "heading", "level": 2, "text": "Main Findings"},
        {"type": "bullet_list", "items": ["要点一 [S1]", "要点二 [S2]"], "source_refs": ["S1", "S2"]},
        {"type": "heading", "level": 2, "text": "Comparison"},
        {
            "type": "table",
            "caption": "对比",
            "columns": ["方案", "优势"],
            "rows": [["A", "快"], ["B", "稳"]],
            "source_refs": ["S1"],
        },
        {"type": "heading", "level": 2, "text": "Conclusion"},
        {"type": "paragraph", "text": "综上。"},
        {"type": "heading", "level": 2, "text": "Sources"},
        {"type": "citation_group", "title": "参考来源", "source_ids": ["S1", "S2"]},
    ]
    data = {"title": "测试报告", "blocks": blocks, "version": 1}
    data.update(overrides)
    return data


class TestReportValidation:
    def test_minimal_valid_report(self) -> None:
        r = Report.model_validate(_full_report())
        assert r.missing_sections() == []
        assert len(r.tables()) == 1

    def test_all_six_sections_present(self) -> None:
        r = Report.model_validate(_full_report())
        headings = " ".join(r.headings()).lower()
        for section in SECTION_ORDER:
            assert section.lower() in headings

    def test_missing_section_detected(self) -> None:
        data = _full_report()
        data["blocks"] = [
            b
            for b in data["blocks"]
            if not (b.get("type") == "heading" and b.get("text") == "Comparison")
        ]
        r = Report.model_validate(data)
        assert "Comparison" in r.missing_sections()

    def test_dangling_citation_detected(self) -> None:
        r = Report.model_validate(_full_report())
        assert r.validate_citations({"S1"}) == ["S2"]
        assert r.validate_citations({"S1", "S2"}) == []

    def test_table_row_width_mismatch_rejected(self) -> None:
        with pytest.raises(ValidationError, match="列"):
            Table.model_validate(
                {"columns": ["a", "b"], "rows": [["1", "2", "3"]]}
            )


class TestChartRules:
    def _chart(self, **overrides) -> dict:
        data = {
            "chart_type": "bar",
            "title": "Star 数对比",
            "series": [{"name": "stars", "data": [{"label": "A", "value": 10}]}],
            "source_refs": ["S1"],
        }
        data.update(overrides)
        return data

    def test_valid_chart(self) -> None:
        c = Chart.model_validate(self._chart())
        assert c.chart_type == "bar"

    def test_source_refs_required_non_empty(self) -> None:
        with pytest.raises(ValidationError):
            Chart.model_validate(self._chart(source_refs=[]))

    def test_more_than_12_points_rejected(self) -> None:
        points = [{"label": f"L{i}", "value": i} for i in range(13)]
        with pytest.raises(ValidationError):
            Chart.model_validate(
                self._chart(series=[{"name": "s", "data": points}])
            )

    def test_label_over_16_chars_rejected(self) -> None:
        with pytest.raises(ValidationError, match="16"):
            Chart.model_validate(
                self._chart(
                    series=[{"name": "s", "data": [{"label": "x" * 17, "value": 1}]}]
                )
            )

    def test_non_numeric_value_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Chart.model_validate(
                self._chart(
                    series=[{"name": "s", "data": [{"label": "A", "value": "十"}]}]
                )
            )

    def test_only_three_chart_types(self) -> None:
        for kind in ("bar", "pie", "line"):
            assert Chart.model_validate(self._chart(chart_type=kind)).chart_type == kind
        with pytest.raises(ValidationError):
            Chart.model_validate(self._chart(chart_type="radar"))


class TestMarkdownExport:
    def test_table_becomes_gfm(self) -> None:
        md = Report.model_validate(_full_report()).to_markdown()
        assert "| 方案 | 优势 |" in md
        assert "| --- | --- |" in md
        assert "| A | 快 |" in md

    def test_chart_becomes_data_table_with_caption(self) -> None:
        data = _full_report()
        data["blocks"].insert(
            -2,
            {
                "type": "chart",
                "chart_type": "pie",
                "title": "生态占比",
                "unit": "%",
                "series": [
                    {"name": "占比", "data": [{"label": "A", "value": 60}, {"label": "B", "value": 40}]}
                ],
                "note": "按 star 数估算",
                "source_refs": ["S1"],
            },
        )
        md = Report.model_validate(data).to_markdown()
        assert "生态占比" in md
        assert "饼图" in md
        assert "| 标签 | 占比（%）|" in md.replace("（%） |", "（%）|")
        assert "图注：按 star 数估算" in md
        assert "| A | 60 |" in md

    def test_citations_rendered(self) -> None:
        md = Report.model_validate(_full_report()).to_markdown()
        assert "[S1]" in md

    def test_callout_rendered(self) -> None:
        data = _full_report()
        data["blocks"].insert(
            -2,
            {"type": "callout", "variant": "conflict", "title": "冲突", "text": "两个来源说法不同"},
        )
        md = Report.model_validate(data).to_markdown()
        assert "冲突" in md and "⚡" in md

    def test_table_cell_escapes_pipe(self) -> None:
        data = _full_report()
        data["blocks"] = [
            b
            if b.get("type") != "table"
            else {**b, "rows": [["a|b", "c"]]}
            for b in data["blocks"]
        ]
        md = Report.model_validate(data).to_markdown()
        assert "a\\|b" in md


class TestSectionBackfill:
    """回归：模型只输出段落、一个 heading 都没有，报告结构全缺（实测发生）。"""

    def _report_without_headings(self, n: int = 5) -> Report:
        return Report.model_validate(
            {
                "title": "MCP协议研究",
                "blocks": [
                    {"type": "paragraph", "text": f"段落内容 {i}"} for i in range(n)
                ],
            }
        )

    def test_all_sections_restored(self) -> None:
        from app.agent.models import Evidence
        from app.agent.reporter import _ensure_sections

        rep = self._report_without_headings()
        assert len(rep.missing_sections()) == 6

        ev = [Evidence(id="S1", title="t", url="https://e.com", content="c")]
        out = _ensure_sections(rep, question="MCP 是什么", evidence=ev)
        assert out.missing_sections() == []
        assert len(out.headings()) == 6

    def test_original_paragraphs_preserved(self) -> None:
        from app.agent.models import Evidence
        from app.agent.reporter import _ensure_sections

        rep = self._report_without_headings(5)
        ev = [Evidence(id="S1", title="t", url="https://e.com", content="c")]
        out = _ensure_sections(rep, question="q", evidence=ev)
        texts = [b.text for b in out.blocks if b.type == "paragraph"]
        assert any("段落内容 0" in t for t in texts), "原有内容不能被丢掉"

    def test_partial_sections_only_fills_missing(self) -> None:
        from app.agent.models import Evidence
        from app.agent.reporter import _ensure_sections

        rep = Report.model_validate(
            {
                "title": "t",
                "blocks": [
                    {"type": "heading", "level": 2, "text": "Executive Summary"},
                    {"type": "paragraph", "text": "摘要"},
                    {"type": "heading", "level": 2, "text": "Main Findings"},
                    {"type": "paragraph", "text": "发现"},
                ],
            }
        )
        ev = [Evidence(id="S1", title="t", url="https://e.com", content="c")]
        out = _ensure_sections(rep, question="q", evidence=ev)
        assert out.missing_sections() == []
        assert "Main Findings" in out.headings()

    def test_already_complete_report_untouched(self) -> None:
        from app.agent.models import Evidence
        from app.agent.reporter import _ensure_sections

        rep = Report.model_validate(_full_report())
        before = len(rep.blocks)
        ev = [Evidence(id="S1", title="t", url="https://e.com", content="c")]
        out = _ensure_sections(rep, question="q", evidence=ev)
        assert len(out.blocks) == before


class TestRequiredBlockGuarantee:
    """回归：output_form=table 却整篇无表格（实测交付过 37 段文字、0 张表）。"""

    def _evidence(self, n: int = 5):
        from app.agent.models import Evidence

        return [
            Evidence(
                id=f"S{i}",
                title=f"来源{i}",
                url=f"https://d{i}.com/x",
                content="内容" * 20,
                snippet=f"要点{i}",
                domain=f"d{i}.com",
                source_type="webpage",
            )
            for i in range(1, n + 1)
        ]

    def _report_no_table(self) -> Report:
        return Report.model_validate(
            {
                "title": "T",
                "blocks": [
                    {"type": "heading", "level": 2, "text": "Comparison"},
                    {"type": "paragraph", "text": "对比叙述 [S1]", "source_refs": ["S1"]},
                    {"type": "heading", "level": 2, "text": "Conclusion"},
                    {"type": "paragraph", "text": "结论"},
                ],
            }
        )

    def test_table_synthesized_for_table_form(self) -> None:
        from app.agent.reporter import _ensure_required_blocks

        rep = self._report_no_table()
        assert len(rep.tables()) == 0
        out = _ensure_required_blocks(rep, evidence=self._evidence(), output_form="table")
        assert len(out.tables()) == 1
        assert out.tables()[0].columns == ["来源", "标题", "域名", "要点"]

    def test_table_inserted_inside_comparison_section(self) -> None:
        from app.agent.reporter import _ensure_required_blocks

        out = _ensure_required_blocks(
            self._report_no_table(), evidence=self._evidence(), output_form="table"
        )
        cmp_idx = next(
            i for i, b in enumerate(out.blocks) if getattr(b, "text", "") == "Comparison"
        )
        table_idx = next(i for i, b in enumerate(out.blocks) if b.type == "table")
        concl_idx = next(
            i for i, b in enumerate(out.blocks) if getattr(b, "text", "") == "Conclusion"
        )
        assert cmp_idx < table_idx < concl_idx

    def test_chart_synthesized_for_chart_form(self) -> None:
        from app.agent.reporter import _ensure_required_blocks

        rep = Report.model_validate(
            {"title": "T", "blocks": [{"type": "paragraph", "text": "x"}]}
        )
        out = _ensure_required_blocks(rep, evidence=self._evidence(), output_form="chart")
        assert len(out.charts()) == 1
        assert out.charts()[0].chart_type == "bar"

    def test_existing_table_not_duplicated(self) -> None:
        from app.agent.reporter import _ensure_required_blocks

        rep = Report.model_validate(
            {
                "title": "T",
                "blocks": [
                    {
                        "type": "table",
                        "columns": ["a", "b"],
                        "rows": [["1", "2"]],
                        "source_refs": ["S1"],
                    }
                ],
            }
        )
        out = _ensure_required_blocks(rep, evidence=self._evidence(), output_form="table")
        assert len(out.tables()) == 1

    def test_no_evidence_no_crash(self) -> None:
        from app.agent.reporter import _ensure_required_blocks

        out = _ensure_required_blocks(
            self._report_no_table(), evidence=[], output_form="table"
        )
        assert out is not None


class TestHeadingMarkdownCleanup:
    """标题里混入 Markdown 标记时必须剥掉。

    实测：模型把 ``## Executive Summary`` 整个塞进 heading.text，
    前端把 heading 渲染成 <h2>，页面上就出现字面的「## Executive Summary」。
    """

    def test_strips_leading_hashes(self) -> None:
        from app.agent.report_normalizer import _clean_heading_text

        assert _clean_heading_text("## Executive Summary") == "Executive Summary"
        assert _clean_heading_text("### Main Findings") == "Main Findings"
        assert _clean_heading_text("# 结论") == "结论"

    def test_strips_bold_wrapper(self) -> None:
        from app.agent.report_normalizer import _clean_heading_text

        assert _clean_heading_text("**重要**") == "重要"

    def test_strips_trailing_hashes(self) -> None:
        from app.agent.report_normalizer import _clean_heading_text

        assert _clean_heading_text("## Research Method ##") == "Research Method"

    def test_plain_text_untouched(self) -> None:
        from app.agent.report_normalizer import _clean_heading_text

        assert _clean_heading_text("Executive Summary") == "Executive Summary"
        assert _clean_heading_text("  ## 带空格  ") == "带空格"

    def test_normalize_pipeline_cleans_headings(self) -> None:
        """端到端：normalize_report_payload 输出的 heading 不带 ##。"""
        from app.agent.report_normalizer import normalize_report_payload

        out = normalize_report_payload(
            {
                "title": "t",
                "blocks": [
                    {"type": "heading", "level": 2, "text": "## Executive Summary"},
                    {"type": "paragraph", "text": "内容", "source_refs": ["S1"]},
                ],
            }
        )
        headings = [b for b in out["blocks"] if b["type"] == "heading"]
        assert headings[0]["text"] == "Executive Summary"


class TestDomainModels:
    def test_evidence_id_generation_skips_taken(self) -> None:
        assert make_evidence_id(set()) == "S1"
        assert make_evidence_id({"S1", "S2"}) == "S3"

    def test_url_fingerprint_ignores_scheme_and_trailing_slash(self) -> None:
        a = url_fingerprint("https://www.Example.com/a/")
        b = url_fingerprint("http://example.com/a")
        assert a == b

    def test_url_fingerprint_distinguishes_paths(self) -> None:
        assert url_fingerprint("https://a.com/x") != url_fingerprint("https://a.com/y")

    def test_domain_of(self) -> None:
        assert domain_of("https://www.langchain.com/x") == "langchain.com"
        assert domain_of("not a url") == ""

    def test_evidence_citation_format(self) -> None:
        e = Evidence(id="S1", title="标题", url="https://x.com", content="正文" * 500)
        c = e.to_citation(max_chars=100)
        assert c.startswith("[S1] 标题")
        assert "https://x.com" in c
        assert len(c) < 300

    def test_plan_task_map(self) -> None:
        plan = Plan(
            objective="o",
            tasks=[
                ResearchTask(id="T1", question="问题一是什么"),
                ResearchTask(id="T2", question="问题二是什么"),
            ],
        )
        assert set(plan.task_map()) == {"T1", "T2"}
        assert len(plan.pending_tasks()) == 2
        assert not plan.all_done()

    def test_task_rejects_unknown_tool(self) -> None:
        t = ResearchTask(id="T1", question="问题是什么", suggested_tools=["search_web", "hack_tool"])
        assert t.suggested_tools == ["search_web"]

    def test_verification_result_defaults(self) -> None:
        v = VerificationResult(sufficient=True)
        assert v.conflicts == []
        assert v.follow_up_questions == []

    def test_block_schema_is_json_serializable(self) -> None:
        import json

        schema = block_schema_for_prompt()
        json.dumps(schema)
        assert "blocks" in schema["properties"]
