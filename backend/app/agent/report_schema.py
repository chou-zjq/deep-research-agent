"""报告块 Schema（§4.7）。

Reporter **不得**直接吐 Markdown 大字符串，必须输出经 Pydantic 校验的块数组，
前端按块渲染、按块降级导出。

硬性规则（在此处用 validator 强制，不靠 prompt 自觉）：
- Chart 数据点 <= 12，标签 <= 16 字
- Chart 必须有非空 source_refs，且引用必须真实存在（由 Reporter 校验）
- 报告结构固定包含 6 个章节
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, field_validator, model_validator

MAX_CHART_POINTS = 12
MAX_LABEL_CHARS = 16
SECTION_ORDER = [
    "Executive Summary",
    "Research Method",
    "Main Findings",
    "Comparison",
    "Conclusion",
    "Sources",
]


class Heading(BaseModel):
    type: Literal["heading"] = "heading"
    level: int = Field(2, ge=1, le=4)
    text: str = Field(..., min_length=1, max_length=120)


class Paragraph(BaseModel):
    type: Literal["paragraph"] = "paragraph"
    text: str = Field(..., min_length=1)
    source_refs: list[str] = Field(default_factory=list)


class BulletList(BaseModel):
    type: Literal["bullet_list"] = "bullet_list"
    items: list[str] = Field(..., min_length=1, max_length=12)
    source_refs: list[str] = Field(default_factory=list)


class Table(BaseModel):
    type: Literal["table"] = "table"
    caption: str = Field("", max_length=120)
    columns: list[str] = Field(..., min_length=1, max_length=8)
    rows: list[list[str]] = Field(..., min_length=1, max_length=30)
    source_refs: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _rows_match_columns(self) -> "Table":
        width = len(self.columns)
        for i, row in enumerate(self.rows):
            if len(row) != width:
                raise ValueError(
                    f"表格第 {i + 1} 行有 {len(row)} 列，但表头有 {width} 列"
                )
        return self


class Series(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    data: list[dict[str, Any]] = Field(..., min_length=1, max_length=MAX_CHART_POINTS)

    @field_validator("data")
    @classmethod
    def _check_points(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for point in v:
            if "label" not in point or "value" not in point:
                raise ValueError("每个数据点必须是 {label, value}")
            if len(str(point["label"])) > MAX_LABEL_CHARS:
                raise ValueError(
                    f"图表标签 '{point['label']}' 超过 {MAX_LABEL_CHARS} 字"
                )
            if not isinstance(point["value"], (int, float)):
                raise ValueError(f"图表数值必须是数字，收到 {type(point['value']).__name__}")
        return v


class Chart(BaseModel):
    type: Literal["chart"] = "chart"
    chart_type: Literal["bar", "pie", "line"]
    title: str = Field(..., min_length=1, max_length=80)
    unit: str | None = Field(None, max_length=20)
    series: list[Series] = Field(..., min_length=1, max_length=4)
    note: str | None = Field(None, max_length=200)
    source_refs: list[str] = Field(..., min_length=1)

    @field_validator("source_refs")
    @classmethod
    def _must_bind_evidence(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("图表必须绑定至少一个 source_refs（证据优先）")
        return v


class Callout(BaseModel):
    type: Literal["callout"] = "callout"
    variant: Literal["info", "warning", "success", "conflict"] = "info"
    title: str = Field("", max_length=80)
    text: str = Field(..., min_length=1)
    source_refs: list[str] = Field(default_factory=list)


class CitationGroup(BaseModel):
    type: Literal["citation_group"] = "citation_group"
    title: str = Field("参考来源", max_length=80)
    source_ids: list[str] = Field(..., min_length=1)


Block = Annotated[
    Union[Heading, Paragraph, BulletList, Table, Chart, Callout, CitationGroup],
    Field(discriminator="type"),
]


class Report(BaseModel):
    """结构化报告。version 由后端维护，模型不负责。"""

    title: str = Field(..., min_length=1, max_length=120)
    blocks: list[Block] = Field(..., min_length=1)
    version: int = 1

    # -- 校验 ----------------------------------------------------------

    def referenced_source_ids(self) -> set[str]:
        out: set[str] = set()
        for b in self.blocks:
            for ref in getattr(b, "source_refs", []) or []:
                out.add(ref)
            if isinstance(b, CitationGroup):
                out.update(b.source_ids)
        return out

    def validate_citations(self, known_source_ids: set[str]) -> list[str]:
        """返回悬空引用列表（空列表 = 通过）。"""
        return sorted(self.referenced_source_ids() - known_source_ids)

    def has_block(self, block_type: str) -> bool:
        return any(b.type == block_type for b in self.blocks)

    def charts(self) -> list[Chart]:
        return [b for b in self.blocks if isinstance(b, Chart)]

    def tables(self) -> list[Table]:
        return [b for b in self.blocks if isinstance(b, Table)]

    def headings(self) -> list[str]:
        return [b.text for b in self.blocks if isinstance(b, Heading)]

    def missing_sections(self) -> list[str]:
        """检查固定章节是否齐全（大小写不敏感，允许带编号前缀）。"""
        present = [h.lower() for h in self.headings()]
        missing = []
        for want in SECTION_ORDER:
            key = want.lower()
            if not any(key in h for h in present):
                missing.append(want)
        return missing

    # -- 降级导出 ------------------------------------------------------

    def to_markdown(self) -> str:
        """一键导出 Markdown：表格转 GFM，图表转「数据表 + 图注」（§4.7 降级路径）。"""
        lines: list[str] = [f"# {self.title}", ""]
        for b in self.blocks:
            if isinstance(b, Heading):
                # 报告标题占 #，章节 heading level=2 → ##，以此类推
                lines.append(f"{'#' * max(1, min(6, b.level))} {b.text}")
                lines.append("")
            elif isinstance(b, Paragraph):
                lines.append(_with_refs(b.text, b.source_refs))
                lines.append("")
            elif isinstance(b, BulletList):
                for item in b.items:
                    lines.append(f"- {_with_refs(item, b.source_refs)}")
                lines.append("")
            elif isinstance(b, Table):
                if b.caption:
                    lines.append(f"**{b.caption}**")
                    lines.append("")
                lines.append("| " + " | ".join(b.columns) + " |")
                lines.append("| " + " | ".join("---" for _ in b.columns) + " |")
                for row in b.rows:
                    lines.append("| " + " | ".join(_cell(c) for c in row) + " |")
                lines.append("")
                if b.source_refs:
                    lines.append(f"*来源：{', '.join(b.source_refs)}*")
                    lines.append("")
            elif isinstance(b, Chart):
                lines.append(f"**{b.title}**（{_chart_label(b.chart_type)}）")
                lines.append("")
                for s in b.series:
                    header = ["标签", s.name + (f"（{b.unit}）" if b.unit else "")]
                    lines.append("| " + " | ".join(header) + " |")
                    lines.append("| --- | --- |")
                    for point in s.data:
                        lines.append(f"| {point['label']} | {point['value']} |")
                    lines.append("")
                if b.note:
                    lines.append(f"*图注：{b.note}*")
                    lines.append("")
                lines.append(f"*来源：{', '.join(b.source_refs)}*")
                lines.append("")
            elif isinstance(b, Callout):
                prefix = {"info": "ℹ️", "warning": "⚠️", "success": "✅", "conflict": "⚡"}[
                    b.variant
                ]
                title = f" **{b.title}**" if b.title else ""
                lines.append(f"> {prefix}{title} {b.text}")
                lines.append("")
            elif isinstance(b, CitationGroup):
                lines.append(f"### {b.title}")
                for sid in b.source_ids:
                    lines.append(f"- [{sid}]")
                lines.append("")
        return "\n".join(lines).strip() + "\n"


def _with_refs(text: str, refs: list[str]) -> str:
    if not refs:
        return text
    return f"{text} " + " ".join(f"[{r}]" for r in refs)


def _cell(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _chart_label(kind: str) -> str:
    return {"bar": "柱状图", "pie": "饼图", "line": "折线图"}[kind]


def block_schema_for_prompt() -> dict[str, Any]:
    """给 LLM 的 JSON Schema（用于 response_format 或 prompt 约束）。"""
    return Report.model_json_schema()
