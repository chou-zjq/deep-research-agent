"""报告块归一化（Reporter 的容错层）。

问题背景（实测）：
Pydantic 的 ``discriminated union`` 生成的 JSON Schema 是 ``oneOf + discriminator``，
很多模型（含 agnes-2.5-flash）不会为每个 block 输出 ``type`` 字段，
于是 15 个 block 全部报 ``union_tag_not_found``，整份报告作废。

对策：**从字段形状反推块类型**。这比反复要求模型「记得写 type」可靠得多 ——
模型的输出意图是对的（有 level/text 就是标题，有 columns/rows 就是表格），
只是漏了一个标签，不该因此丢掉整篇报告。

归一化只做「补标签 + 别名映射」，不编造内容；无法识别的块直接丢弃并记录。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

# 字段别名 → 规范字段名（模型常见的自由发挥）
_FIELD_ALIASES: dict[str, str] = {
    "heading": "text",
    "title": "text",
    "content": "text",
    "body": "text",
    "bullets": "items",
    "list": "items",
    "points": "items",
    "headers": "columns",
    "header": "columns",
    "data": "rows",
    "records": "rows",
    "caption": "caption",
    "refs": "source_refs",
    "sources": "source_refs",
    "source_ids": "source_ids",
    "citations": "source_ids",
    "chartType": "chart_type",
    "kind": "chart_type",
    "series_data": "series",
}

_TYPE_ALIASES: dict[str, str] = {
    "h": "heading",
    "header": "heading",
    "title": "heading",
    "h2": "heading",
    "h3": "heading",
    "para": "paragraph",
    "text": "paragraph",
    "p": "paragraph",
    "list": "bullet_list",
    "bullets": "bullet_list",
    "ul": "bullet_list",
    "bulletlist": "bullet_list",
    "chart": "chart",
    "table": "table",
    "callout": "callout",
    "note": "callout",
    "warning": "callout",
    "citation": "citation_group",
    "citations": "citation_group",
    "sources": "citation_group",
    "references": "citation_group",
}


def _clean_heading_text(text: str) -> str:
    """去掉标题里混进来的 Markdown 标记。

    实测：模型有时把 ``## Executive Summary`` 整个塞进 heading.text，
    而前端会把 heading 渲染成 ``<h2>``，结果页面上出现字面的
    「## Executive Summary」。规范化层必须把它剥掉 ——
    报告块的 ``level`` 字段才是标题层级的唯一来源。
    """
    import re

    t = (text or "").strip()
    # 去掉行首的 1-6 个 #（可带空格）
    t = re.sub(r"^#{1,6}\s*", "", t)
    # 去掉包裹式标记（**粗体** / __粗体__ / *斜体*）
    t = re.sub(r"^(\*\*|__|\*|_)(.+?)(\*\*|__|\*|_)$", r"\2", t.strip())
    # 去掉行尾残留的 #（ATX 闭合写法）
    t = re.sub(r"\s*#+\s*$", "", t)
    return t.strip()


def _looks_like_source_id(value: Any) -> bool:
    """S1 / S12 这种来源 id。用于区分「引用列表」与「普通要点列表」。"""
    import re

    return bool(re.fullmatch(r"[Ss]\d{1,3}", str(value).strip()))


def infer_block_type(block: dict[str, Any]) -> str | None:
    """从字段形状推断块类型。顺序重要：先判特征最强的字段。"""
    keys = set(block)

    # 显式 type（或别名）优先
    raw_type = block.get("type") or block.get("block_type") or block.get("kind")
    if isinstance(raw_type, str):
        normalized = _TYPE_ALIASES.get(raw_type.strip().lower(), raw_type.strip().lower())
        if normalized in {
            "heading",
            "paragraph",
            "bullet_list",
            "table",
            "chart",
            "callout",
            "citation_group",
        }:
            return normalized

    if "chart_type" in keys or ("series" in keys and "title" in keys):
        return "chart"
    if "columns" in keys and "rows" in keys:
        return "table"
    # {"items": [...]} 有歧义：既可能是 bullet_list，也可能是 citation_group。
    # 用内容特征消歧：全是 S\d+ 形式的短 id → 引用列表。
    if "items" in keys or "bullets" in keys:
        items = block.get("items") or block.get("bullets") or []
        if isinstance(items, list) and items and all(_looks_like_source_id(i) for i in items):
            return "citation_group"
        return "bullet_list"
    if "source_ids" in keys or "citations" in keys:
        return "citation_group"
    if "variant" in keys:
        return "callout"
    if "level" in keys:
        return "heading"
    if "text" in keys or "content" in keys or "body" in keys:
        # 有 title 无 level 且只有一句短文本 → 仍按段落处理，避免误判为标题
        return "paragraph"
    return None


def _normalize_series(series: Any) -> list[dict[str, Any]]:
    """series 可能是 [{name, data}]，也可能是 {name: [...], ...} 或 [{label, value}]。"""
    if isinstance(series, dict):
        out = []
        for name, data in series.items():
            if isinstance(data, list):
                out.append({"name": str(name), "data": _normalize_points(data)})
        return out
    if not isinstance(series, list):
        return []

    out = []
    for item in series:
        if not isinstance(item, dict):
            continue
        if "name" in item and "data" in item:
            out.append(
                {"name": str(item["name"]), "data": _normalize_points(item["data"])}
            )
        elif "label" in item and "value" in item:
            # 模型直接给了扁平数据点，没有 series 包装
            out.append({"name": "数值", "data": _normalize_points(series)})
            break
    return out


def _normalize_points(points: Any) -> list[dict[str, Any]]:
    if isinstance(points, dict):
        # {label: value} 形式
        return [{"label": str(k), "value": v} for k, v in points.items()]
    if not isinstance(points, list):
        return []
    out: list[dict[str, Any]] = []
    for p in points:
        if isinstance(p, dict):
            label = p.get("label") or p.get("name") or p.get("x") or ""
            value = p.get("value") if "value" in p else p.get("y")
            out.append({"label": str(label), "value": value})
        elif isinstance(p, (list, tuple)) and len(p) == 2:
            out.append({"label": str(p[0]), "value": p[1]})
    return out


def _coerce_rows(rows: Any, columns: list[str]) -> list[list[str]]:
    """rows 可能是 list[list] / list[dict] / dict 列式存储。"""
    if isinstance(rows, dict):
        # {"列名": [值...]} 列式 → 行式
        cols = list(rows.keys())
        length = max((len(v) for v in rows.values() if isinstance(v, list)), default=0)
        return [
            [str(rows[c][i]) if i < len(rows[c]) else "" for c in cols] for i in range(length)
        ]
    if not isinstance(rows, list):
        return []

    out: list[list[str]] = []
    for row in rows:
        if isinstance(row, dict):
            if columns:
                out.append([str(row.get(c, "")) for c in columns])
            else:
                out.append([str(v) for v in row.values()])
        elif isinstance(row, list):
            out.append([str(c) for c in row])
        else:
            out.append([str(row)])
    return out


def _extract_inline_refs(text: str) -> list[str]:
    """从正文里抓 [S1] / [S8][S13] 形式的来源 id。

    实测问题：模型习惯把角标写进正文，却把 ``source_refs`` 留空
    （甚至整个字段缺失）。后果是引用无法结构化 —— 前端点不回来源，
    导出 JSON 也没有可追溯的引用关系。这里兜底补齐。
    """
    import re

    return list(dict.fromkeys(re.findall(r"\[(S\d{1,3})\]", text or "")))


def _harvest_refs(block: dict[str, Any]) -> None:
    """把正文/单元格里的角标汇总进 ``source_refs``（就地修改）。

    只增不减：模型自己填的 source_refs 优先级更高，但两边会合并。
    """
    collected: list[str] = []
    for v in (block.get("source_refs") or []):
        if isinstance(v, str):
            collected.append(v)

    for field_name in ("text", "caption", "note", "title"):
        value = block.get(field_name)
        if isinstance(value, str):
            collected.extend(_extract_inline_refs(value))

    items = block.get("items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, str):
                collected.extend(_extract_inline_refs(item))

    rows = block.get("rows")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, list):
                for cell in row:
                    if isinstance(cell, str):
                        collected.extend(_extract_inline_refs(cell))

    # 统一成 list[str]，去重保序
    if collected:
        block["source_refs"] = list(dict.fromkeys(collected))


def normalize_report_payload(payload: Any) -> dict[str, Any]:
    """把模型输出归一成 ``Report`` 可校验的 dict。"""
    if not isinstance(payload, dict):
        return {"title": "研究报告", "blocks": []}

    blocks_raw = payload.get("blocks") or payload.get("sections") or payload.get("content")
    if isinstance(blocks_raw, dict):
        blocks_raw = [blocks_raw]
    if not isinstance(blocks_raw, list):
        blocks_raw = []

    # 有些模型会把整份报告包在 {"report": {...}} 里
    if not blocks_raw and isinstance(payload.get("report"), dict):
        return normalize_report_payload(payload["report"])

    blocks: list[dict[str, Any]] = []
    dropped: list[str] = []

    for raw in blocks_raw:
        if not isinstance(raw, dict):
            dropped.append(f"非 dict: {type(raw).__name__}")
            continue

        # 字段别名归一
        block = {}
        for k, v in raw.items():
            block[_FIELD_ALIASES.get(k, k)] = v

        btype = infer_block_type({**block, **({"type": raw.get("type")} if "type" in raw else {})})
        if btype is None:
            dropped.append(f"无法识别类型: {sorted(raw)[:5]}")
            continue

        block["type"] = btype

        if btype == "heading":
            block.setdefault("level", 2)
            if not isinstance(block.get("level"), int):
                try:
                    block["level"] = int(str(block["level"]).replace("h", ""))
                except (TypeError, ValueError):
                    block["level"] = 2
            block["level"] = max(1, min(4, block["level"]))
            block["text"] = _clean_heading_text(str(block.get("text") or ""))
            if not block["text"]:
                dropped.append(f"{btype}: 缺关键字段")
                continue

        elif btype == "paragraph":
            block["text"] = str(block.get("text") or "").strip()
            if not block["text"]:
                dropped.append(f"{btype}: 缺关键字段")
                continue

        elif btype == "bullet_list":
            items = block.get("items")
            if isinstance(items, str):
                items = [items]
            block["items"] = [str(i) for i in (items or []) if str(i).strip()][:12]
            if not block["items"]:
                dropped.append(f"{btype}: 缺关键字段")
                continue

        elif btype == "table":
            columns = block.get("columns") or []
            if isinstance(columns, str):
                columns = [columns]
            columns = [str(c) for c in columns]
            rows = _coerce_rows(block.get("rows"), columns)
            if not columns and rows:
                columns = [f"列{i + 1}" for i in range(len(rows[0]))]
            # 行长不一致时补齐/截断（模型常犯）
            rows = [
                (r + [""] * len(columns))[: len(columns)] for r in rows
            ]
            block["columns"] = columns
            block["rows"] = rows
            block["caption"] = str(block.get("caption") or "")
            if not columns or not rows:
                dropped.append(f"table: columns={len(columns)} rows={len(rows)}")
                continue

        elif btype == "chart":
            series = _normalize_series(block.get("series"))
            chart_type = str(block.get("chart_type") or "bar").lower()
            if chart_type not in {"bar", "pie", "line"}:
                chart_type = "bar"
            block["chart_type"] = chart_type
            block["series"] = series
            block["title"] = str(block.get("title") or "数据图表")
            block["unit"] = block.get("unit")
            block["note"] = block.get("note")
            if not series:
                dropped.append(f"{btype}: 缺关键字段")
                continue

        elif btype == "callout":
            block["text"] = str(block.get("text") or "").strip()
            variant = str(block.get("variant") or "info").lower()
            block["variant"] = (
                variant if variant in {"info", "warning", "success", "conflict"} else "info"
            )
            block["title"] = str(block.get("title") or "")
            if not block["text"]:
                dropped.append(f"{btype}: 缺关键字段")
                continue

        elif btype == "citation_group":
            ids = block.get("source_ids") or block.get("items") or []
            if isinstance(ids, str):
                ids = [ids]
            block["source_ids"] = [str(i) for i in ids if str(i).strip()]
            block["title"] = str(block.get("title") or "参考来源")
            if not block["source_ids"]:
                dropped.append(f"{btype}: 缺关键字段")
                continue

        # source_refs 统一成 list[str]
        if "source_refs" in block:
            refs = block["source_refs"]
            if isinstance(refs, str):
                refs = [refs]
            block["source_refs"] = [str(r) for r in (refs or []) if str(r).strip()]

        # 从正文里的 [S1] 角标反推 source_refs（模型常漏填）
        if btype in {"paragraph", "bullet_list", "table", "callout", "chart"}:
            _harvest_refs(block)

        blocks.append(block)

    if dropped:
        logger.warning("报告归一化：丢弃 %d 个块 → %s", len(dropped), "; ".join(dropped))

    return {
        "title": _clean_title(payload.get("title") or payload.get("heading")),
        "blocks": blocks,
    }


MAX_TITLE_CHARS = 120


def _clean_title(raw: Any, *, limit: int = MAX_TITLE_CHARS) -> str:
    """清洗报告标题。

    实测问题：模型会把「约束说明」「output_form=table」这类尾巴拼进 title，
    超过 Pydantic 的 120 字上限后**整份报告校验失败、整个 run 变成 failed**。
    标题只是展示字段，不该有这种杀伤力，因此在归一化层就清洗。
    """
    import re

    text = " ".join(str(raw or "").split())
    if not text:
        return "研究报告"

    # 1) 元信息尾巴：约束/output_form/depth/compare_axes 等键值说明
    text = re.sub(
        r"\s*[\[(（]?\s*(constraints?|output_form|depth|compare_axes|source_pref|time_window)\s*[:=].*$",
        "",
        text,
        flags=re.I,
    )
    # 2) 「，约束：...」「；要求：...」这类中文元信息尾巴
    text = re.sub(r"\s*[，,；;]\s*(约束|要求|限制|条件|说明|参数)\s*[:：].*$", "", text)
    # 3) 末尾方括号/圆括号补充
    text = re.sub(r"\s*[\[(（][^\])）]*[\])）]\s*$", "", text)
    text = text.strip(" -—·|,，。:：")

    if not text:
        return "研究报告"
    if len(text) <= limit:
        return text

    # 4) 超长：优先在标点处断开（保留语义完整的前半句）
    head = text[:limit]
    for sep in ("——", "—", "：", ":", "，", ",", "；", ";", "。", " "):
        idx = head.rfind(sep)
        if idx >= limit // 2:
            return head[:idx].strip(" -—·|,，。:：")
    return head.rstrip(" -—·|,，。:：")
