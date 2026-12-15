"""Reporter：把证据写成结构化报告块（§4.7 / §8 L5）。

硬性规则（代码强制，不靠 prompt 自觉）：
1. 结构固定 6 章：Executive Summary / Research Method / Main Findings /
   Comparison / Conclusion / Sources
2. 引用必须真实存在 —— 悬空引用直接校验失败并重生成（最多 2 次）
3. ``output_form=对比表为主`` → 至少 1 张 Table
   ``output_form=图表为主`` → 至少 1 张 Chart
4. ``depth=快读版`` → 段落数受限
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import ValidationError

from app.agent.models import Evidence, Plan, ResearchTask, VerificationResult
from app.agent.report_normalizer import normalize_report_payload
from app.agent.report_schema import (
    SECTION_ORDER,
    Chart,
    Report,
    Table,
    block_schema_for_prompt,
)
from app.agent.verifier import evidence_brief
from app.services.llm import LLMClient, LLMError

logger = logging.getLogger(__name__)

MAX_REGEN = 2


def _system_prompt(
    *, output_form: str, depth: str, compare_axes: list[str], language: str = "zh"
) -> str:
    paragraph_hint = {
        "brief": "全文正文段落总数不超过 4 段，每段不超过 80 字。",
        "standard": "正文段落 5-8 段。",
        "deep": "正文段落 8-14 段，每个论点都要有证据支撑。",
    }.get(depth, "正文段落 5-8 段。")

    form_hint = {
        "table": "必须以对比表为主要呈现方式，Comparison 章节至少 1 张 Table。",
        "chart": "必须包含至少 1 张 Chart（bar 或 pie），用来展示可量化对比。",
        "narrative": "以叙述为主，但 Comparison 章节仍需 1 张 Table 承载对比。",
    }.get(output_form, "Comparison 章节至少 1 张 Table。")

    axes = "、".join(compare_axes) if compare_axes else "功能、生态、学习成本、适用场景"

    # 语言必须显式规定：不写死，模型会跟着证据的语言走。
    # 实测：中文提问、证据全是英文官方文档时，报告会整篇写成英文
    # （某题中文占比仅 3.4%），用户拿到的是一份「不是自己语言」的报告。
    if language == "zh":
        lang_rule = (
            "- **全文必须用中文撰写**（含标题、表格列名、图表标签、结论）。\n"
            "  专有名词、产品名、代码标识符可保留英文原文，但句子必须是中文。\n"
            "  即使证据原文是英文，也要翻译成中文再写。"
        )
    else:
        lang_rule = "- 全文用英文撰写。"

    return f"""你是研究报告撰写者。基于给定证据，输出**结构化报告块数组**（不是 Markdown）。

必须包含且仅包含这 6 个一级章节（用 heading 块，level=2）：
{chr(10).join(f'  {i + 1}. {s}' for i, s in enumerate(SECTION_ORDER))}

内容要求：
- {paragraph_hint}
- {form_hint}
- Comparison 章节的表格列必须覆盖这些维度：{axes}
- **引用必须走 source_refs 字段**：每个 paragraph / bullet_list / table 块都要填
  `source_refs: ["S1","S8"]`，而不是把 [S1] 写在正文文字里。
  正文里可以保留 [S8] 作为可读角标，但 source_refs 必须同步填上同样的 id。
- 只能引用给定证据里出现过的 id
- 来源之间若有矛盾，用 callout 块（variant="conflict"）显式标出，不要自行调和
- 图表：数据点 ≤12，标签 ≤16 字，必须有 source_refs
- 最后一章 Sources 用 citation_group 块，列出所有被引用的 source id

{lang_rule}

纪律：
- 只写证据支持的内容。证据没说的，不要编。
- 不要输出 markdown 语法、不要输出解释性开场白。
"""


def _report_json_schema() -> dict[str, Any]:
    return block_schema_for_prompt()


def detect_language(text: str) -> str:
    """粗判问题语言：出现足够多中文就返回 "zh"，否则 "en"。

    只用来决定报告语言，不需要精确。判据是「绝对数量 + 占比」二者满足其一：
    - 中文占比 ≥15%（正常中文句子），或
    - 中文绝对字数 ≥3（短问句如「比较 LangGraph 和 CrewAI」只有 3 个汉字，
      占比被英文产品名稀释到 8%，但显然仍是中文提问）

    只按占比判会把短中文问句误判成英文（实测踩过）。
    """
    if not text:
        return "zh"
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    if cjk >= 3 or cjk / len(text) >= 0.15:
        return "zh"
    return "en"


async def _stream_summary_draft(
    *,
    question: str,
    evidence: list[Evidence],
    verification: VerificationResult,
    client: LLMClient,
    on_delta: Any,
    max_chars: int = 700,
) -> None:
    """先流式写一段摘要草稿，纯粹为了让用户「等的时候能看到东西」。

    代价约 1-2k token（占一次研究总量的 2% 以内），换来写报告阶段
    前 20 秒就有内容可读 —— 结构化报告本身仍然只生成一次。
    """
    if not hasattr(client, "stream_text"):
        return

    language = "中文" if detect_language(question) == "zh" else "English"
    system = (
        "你是研究报告的先遣写手。用 5 句以内、200 字以内给出结论预览，"
        f"必须使用{language}。只写证据支持的内容，不要编造，不要输出标题和 markdown 语法。\n"
        "即使证据只是搜索摘要、并不完整，也要写出**已经能确认的 2-3 条要点**"
        "（摘要里也有事实），最后用半句话说明还缺什么。不要整段拒答。"
    )
    user = (
        f"研究问题：{question}\n\n"
        f"验证结论：{verification.reason}"
        + (f"（未覆盖：{'；'.join(verification.missing[:3])}）" if verification.missing else "")
        + "\n\n证据摘录：\n"
        + evidence_brief(evidence, max_items=6, max_chars=300)
    )

    sent = 0
    async for chunk in client.stream_text(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        max_tokens=400,
    ):
        if not chunk:
            continue
        await on_delta(chunk)
        sent += len(chunk)
        if sent >= max_chars:
            break


async def write_report(
    *,
    question: str,
    plan: Plan,
    evidence: list[Evidence],
    verification: VerificationResult,
    client: LLMClient,
    output_form: str = "table",
    depth: str = "standard",
    compare_axes: list[str] | None = None,
    constraints: list[str] | None = None,
    version: int = 1,
    prior_feedback: str = "",
    rounds: int = 1,
    on_delta: Any = None,
) -> Report:
    """生成并校验报告。校验失败会自动重生成（最多 MAX_REGEN 次）。

    ``on_delta(text)``：边生成边把「摘要草稿」推给前端。

    这里刻意**不**把结构化报告拆成多次调用：块数组是整体校验的（引用、
    章节完整性），拆开必然引入拼接错误。所以做法是——先流式写一段
    200 字内的摘要草稿让用户有东西看，再走原来的一次性结构化生成，
    最终报告仍然是同一份、同一次生成的结果，草稿只是「预览」。
    """
    compare_axes = compare_axes or []
    known_ids = {e.id for e in evidence}

    if not evidence:
        # 完全没证据时也要给一份诚实的报告，而不是抛异常
        return _empty_evidence_report(question, version)

    if on_delta is not None:
        try:
            await _stream_summary_draft(
                question=question,
                evidence=evidence,
                verification=verification,
                client=client,
                on_delta=on_delta,
            )
        except Exception as exc:  # noqa: BLE001 - 草稿失败绝不能影响正式报告
            logger.info("摘要草稿流式失败（忽略，继续正式生成）：%s", exc)

    messages = [
        {"role": "system", "content": _system_prompt(
            output_form=output_form,
            depth=depth,
            compare_axes=compare_axes,
            # 报告语言跟随**用户提问**的语言，而不是证据的语言。
            # 反例：中文提问 + 全英文官方文档 → 报告整篇英文（实测某题中文占比 3.4%）。
            language=detect_language(question),
        )},
        {
            "role": "user",
            "content": (
                f"研究问题：{question}\n\n"
                f"研究目标：{plan.objective}\n\n"
                f"已完成的子任务与结论：\n"
                + "\n".join(f"- [{t.id}] {t.question}" for t in plan.tasks)
                + f"\n\n验证结论：{verification.reason}\n"
                + (f"已知冲突：{'; '.join(verification.conflicts)}\n" if verification.conflicts else "")
                # 证据不足时必须把缺口明写进 prompt：
                # 否则模型会照着「写一份完整报告」的惯性输出，
                # 读者看不出哪些结论是硬结论、哪些地方其实没查到 ——
                # 这正是「报告看着正常、实际站不住」的来源。
                + (
                    "未覆盖的方面（必须在报告的局限说明里如实交代，不要假装已回答）：\n"
                    + "\n".join(f"- {m}" for m in verification.missing)
                    + "\n"
                    if not verification.sufficient and verification.missing
                    else ""
                )
                + (f"硬约束：{'; '.join(constraints)}\n" if constraints else "")
                + f"\n证据（共 {len(evidence)} 条，可用 id：{', '.join(sorted(known_ids))}）：\n"
                + evidence_brief(evidence, max_items=16, max_chars=700)
                + (f"\n\n上一版报告的问题（必须修正）：\n{prior_feedback}" if prior_feedback else "")
            ),
        },
    ]

    schema = _report_json_schema()
    feedback = prior_feedback

    for attempt in range(MAX_REGEN + 1):
        try:
            raw = await client.complete_structured(
                messages,
                schema,
                schema_name="Report",
                # 报告块数组较大，但 8192 足够；避免推理模型写不完
                max_tokens=12288,
            )
            # 模型常常漏掉 block 的 type 字段 —— 先按形状归一，再校验
            normalized = normalize_report_payload(raw)
            report = Report.model_validate({**normalized, "version": version})
        except (LLMError, ValidationError) as exc:
            feedback = f"输出不符合 schema：{exc}"
            logger.warning("Reporter 第 %d 次生成失败：%s", attempt + 1, feedback)
            if attempt >= MAX_REGEN:
                report = _fallback_report(question, evidence, plan, version, reason=str(exc))
                _mark_degraded(report, str(exc))
                report = _ensure_quality_disclosure(
                    report, verification=verification, evidence=evidence, rounds=rounds
                )
                return report
            messages.append(
                {"role": "user", "content": f"上一次输出不合法：{exc}\n请修正后重新输出完整报告。"}
            )
            continue
        except Exception as exc:  # noqa: BLE001
            # 兜底：报告生成绝不该让整个 run 失败（§10 失败必须可恢复）
            logger.exception("Reporter 未预期异常")
            report = _fallback_report(
                question, evidence, plan, version, reason=f"{type(exc).__name__}: {exc}"
            )
            _mark_degraded(report, f"{type(exc).__name__}: {exc}")
            return report

        problems = _lint_report(report, known_ids, output_form=output_form, depth=depth)
        if not problems:
            # 最后一道防线：整份报告一个引用都没有 → 说明模型完全没按格式走。
            # 直接交付会得到「citation_accuracy = 0」的报告（实测发生过），
            # 因此按证据相关性补一组引用，保证结论可溯源。
            report = _ensure_min_citations(report, evidence)
            # 证据不足的披露由代码保证，不依赖模型自觉（见函数注释）
            report = _ensure_quality_disclosure(
                report, verification=verification, evidence=evidence, rounds=rounds
            )
            logger.info("Reporter 产出报告 v%d：%d 块", version, len(report.blocks))
            return report

        feedback = "；".join(problems)
        logger.warning("Reporter 第 %d 次校验未通过：%s", attempt + 1, feedback)
        if attempt >= MAX_REGEN:
            # 最后一次仍不完美：先补结构，再剔悬空引用，保证交付的报告「可读且可溯源」。
            # 只 strip 引用是不够的 —— 实测出现过「5 个段落、0 个 heading」的报告，
            # 缺章节会让前端的目录/锚点全失效。
            report = _ensure_sections(report, question=question, evidence=evidence)
            report = _ensure_required_blocks(
                report, evidence=evidence, output_form=output_form
            )
            report = _strip_dangling_refs(report, known_ids)
            report = _ensure_min_citations(report, evidence)
            report = _ensure_quality_disclosure(
                report, verification=verification, evidence=evidence, rounds=rounds
            )
            return report
        messages.append(
            {"role": "user", "content": f"报告有以下问题，请修正后重新输出：\n{feedback}"}
        )

    return _fallback_report(question, evidence, plan, version, reason="未知")


def _ensure_required_blocks(
    report: Report, *, evidence: list[Evidence], output_form: str
) -> Report:
    """保证「产出形态」要求的块真的存在。

    实测问题：``output_form=table`` 时模型可能整篇只写段落、不出表格；
    重试两次仍不行后走兜底路径，而兜底只补了章节，没补表格 ——
    最终交付一份 37 段文字、0 张表的「对比报告」，与用户选定的形态不符。

    这里用已收集证据合成一张「来源与要点」表：不编造结论，只把
    已有证据结构化，既满足形态要求，也便于用户逐条核对。
    """
    from app.agent.report_schema import Heading, Table

    need_table = output_form in {"table", "narrative"} and not report.tables()
    need_chart = output_form == "chart" and not report.charts()

    if not need_table and not need_chart:
        return report

    rows: list[list[str]] = []
    for e in evidence[:8]:
        point = (e.snippet or e.content or "").replace("\n", " ").strip()
        rows.append([f"[{e.id}]", e.title[:40], e.domain or "—", point[:60] or "—"])

    if not rows:
        return report

    if need_table:
        block = Table(
            caption="已收集来源与要点（证据结构化视图）",
            columns=["来源", "标题", "域名", "要点"],
            rows=rows,
            source_refs=[e.id for e in evidence[:8]],
        )
        _append_to_comparison(report, block)
        logger.warning("报告缺少表格，已按证据合成 1 张来源表")

    if need_chart and evidence:
        # 图表只在 output_form=chart 时补；用来源类型计数做一个诚实的柱图
        from collections import Counter

        from app.agent.report_schema import Chart, Series

        counter = Counter(e.source_type or "webpage" for e in evidence)
        points = [
            {"label": k[:16], "value": v} for k, v in counter.most_common(12)
        ]
        if points:
            chart = Chart(
                chart_type="bar",
                title="证据来源类型分布",
                unit="条",
                series=[Series(name="条数", data=points)],
                note="按已收集证据的来源类型统计",
                source_refs=[e.id for e in evidence[:8]],
            )
            _append_to_comparison(report, chart)
            logger.warning("报告缺少图表，已按来源类型合成 1 张柱图")

    return report


def _append_to_comparison(report: Report, block: Any) -> None:
    """把块插到 Comparison 章节的末尾（找不到就追加到结尾）。"""
    from app.agent.report_schema import Heading

    insert_at = None
    for i, b in enumerate(report.blocks):
        if isinstance(b, Heading) and "comparison" in b.text.lower():
            insert_at = i + 1
            # 找到该章节的结束位置（下一个 heading 之前）
            for j in range(i + 1, len(report.blocks)):
                if isinstance(report.blocks[j], Heading):
                    insert_at = j
                    break
            else:
                insert_at = len(report.blocks)
            break

    if insert_at is None:
        report.blocks.append(block)
    else:
        report.blocks.insert(insert_at, block)


def _ensure_sections(
    report: Report, *, question: str, evidence: list[Evidence]
) -> Report:
    """补齐缺失的固定章节，保证报告结构完整。

    实测问题：模型有时只输出若干段落，一个 heading 都没有。这种报告在
    前端会失去目录锚点、`missing_sections()` 报 6 个章节全缺，但状态却是
    completed —— 因为兜底路径没有做结构修补。

    做法：把现有段落按顺序分配进缺失的章节，缺哪个补哪个。
    不编造新内容，只是把已有内容归位。
    """
    from app.agent.report_schema import Heading, Paragraph

    missing = report.missing_sections()
    if not missing:
        return report

    # 现有段落（用于填充空章节）
    paragraphs = [b for b in report.blocks if isinstance(b, Paragraph)]
    cursor = {"i": 0}

    def next_paragraph(fallback_text: str) -> Paragraph:
        if cursor["i"] < len(paragraphs):
            p = paragraphs[cursor["i"]]
            cursor["i"] += 1
            return p
        return Paragraph(text=fallback_text)

    # 把现有块按 heading 分组；没有 heading 时全部归入「待分配」
    new_blocks: list[Any] = []
    has_any_heading = any(isinstance(b, Heading) for b in report.blocks)

    if not has_any_heading:
        # 全部段落按序分配给 6 个章节
        assignments: list[tuple[str, list[Any]]] = []
        pool = [b for b in report.blocks if isinstance(b, Paragraph)]
        per = max(1, len(pool) // len(missing)) if pool else 0
        idx = 0
        for sec in missing:
            take = pool[idx : idx + per] if per else []
            idx += len(take)
            assignments.append((sec, take))
        # 剩余的全塞进最后一个缺失章节
        if idx < len(pool) and assignments:
            assignments[-1][1].extend(pool[idx:])

        for sec, blocks in assignments:
            new_blocks.append(Heading(level=2, text=sec))
            if blocks:
                new_blocks.extend(blocks)
            else:
                new_blocks.append(
                    next_paragraph(
                        "本报告在此章节未能收集到足够的独立证据，"
                        "结论以上文已引用的来源为准。"
                    )
                )
        report.blocks = new_blocks
        logger.warning("报告缺少全部章节，已按段落归位补齐：%s", missing)
        return report

    # 有部分 heading：只在首尾补缺失章节，不动已有结构
    existing_texts = " ".join(
        b.text.lower() for b in report.blocks if isinstance(b, Heading)
    )
    prefix: list[Any] = []
    suffix: list[Any] = []

    for sec in missing:
        if sec in {"Executive Summary", "Research Method"}:
            prefix.append(Heading(level=2, text=sec))
            prefix.append(
                next_paragraph(f"本节概述「{question}」的研究背景与方法。")
            )
        else:
            suffix.append(Heading(level=2, text=sec))
            suffix.append(
                next_paragraph(
                    "本节内容因证据不足未能充分展开，请参考上文引用来源。"
                )
            )

    report.blocks = [*prefix, *report.blocks, *suffix]
    logger.warning("报告缺少章节 %s，已在首尾补齐", missing)
    return report


def _ensure_min_citations(report: Report, evidence: list[Evidence]) -> Report:
    """整份报告没有任何**有效**引用时，按证据相关度补齐 source_refs。

    为什么需要这一步：模型偶尔会完全忽略「用 source_refs」的指令
    （实测出现过 citation_accuracy = 0 的报告）。一份没有任何可溯源引用的
    研究报告，在 Deep Research 场景里等于废稿，因此这里做保底处理。

    注意：判据是「有效引用」（引用真实存在的 source），不是「有引用字段」——
    否则模型给一堆 S99 这种悬空引用时，兜底会被错误地跳过。
    """
    if not evidence:
        return report

    known_ids = {e.id for e in evidence}
    if report.referenced_source_ids() & known_ids:
        return report  # 已有有效引用，尊重模型的选择

    # 按相关度排序，取前若干个最可信的来源
    ranked = sorted(
        evidence, key=lambda e: (e.relevance, len(e.content or "")), reverse=True
    )[:3]
    top_ids = [e.id for e in ranked]
    if not top_ids:
        return report

    from app.agent.report_schema import Chart, CitationGroup, Table

    for block in report.blocks:
        if isinstance(block, (Chart, Table)):
            if not (set(block.source_refs) & known_ids):
                block.source_refs = top_ids[:2]
        elif isinstance(block, CitationGroup):
            valid = [r for r in block.source_ids if r in known_ids]
            if not valid:
                block.source_ids = [e.id for e in evidence]
        else:
            refs = getattr(block, "source_refs", None)
            if (
                refs is not None
                and not (set(refs) & known_ids)
                and block.type in {"paragraph", "bullet_list", "callout"}
            ):
                block.source_refs = top_ids

    logger.warning(
        "报告缺少有效引用，已按证据相关度补齐 %d 个 source id：%s", len(top_ids), top_ids
    )
    return report


def _ensure_quality_disclosure(
    report: Report,
    *,
    verification: VerificationResult,
    evidence: list[Evidence],
    rounds: int = 1,
) -> Report:
    """验证器判「不足」时，用代码在首屏插一条披露，而不是靠模型自觉。

    实测问题（真实 run）：Verifier 三轮全部 ``sufficient=false``（置信度 0.65），
    报告却照样以肯定语气交付；唯一一句「覆盖不足」被模型写在 Research Method
    中段，读者第一屏看到的是「WAL 是一种…」，根本看不出这份报告的结论没过验证。
    语言模型写不写、写在哪、写多重，都是不可控的 —— 这类「可信度声明」必须由
    代码保证（与「表格缺失就补表」同样的处理思路）。

    插入位置在 Executive Summary 之后：这是用户第一眼看的地方。
    """
    if verification.sufficient:
        return report

    from app.agent.report_schema import Callout, Heading

    # 已经有披露就别重复插（模型偶尔会自己写一条）
    for b in report.blocks[:6]:
        if isinstance(b, Callout) and (
            "证据不足" in (b.title or "") or "证据不足" in (b.text or "")[:40]
        ):
            return report

    substantive = sum(1 for e in evidence if e.source_type in {"webpage", "github"})
    gaps = [str(m).strip() for m in (verification.missing or []) if str(m).strip()][:3]
    gap_text = "；".join(g[:60] for g in gaps) if gaps else "验证器未能确认关键事实"

    title = f"证据不足（置信度 {verification.confidence:.2f}）"
    text = (
        f"经过 {max(1, rounds)} 轮检索，验证器仍未判定证据充分："
        f"共 {len(evidence)} 条来源，其中读过正文/一手数据的 {substantive} 条。"
        f"未查清的部分：{gap_text}。"
        "以下结论可能不完整，请结合文末来源自行核对。"
    )
    callout = Callout(variant="warning", title=title[:80], text=text)

    insert_at = 0
    for i, b in enumerate(report.blocks):
        if isinstance(b, Heading) and "executive summary" in (b.text or "").lower():
            insert_at = i + 1
            break
    report.blocks.insert(insert_at, callout)
    logger.warning(
        "报告在证据不足状态下交付（sufficient=false, conf=%.2f），已强制插入披露块",
        verification.confidence,
    )
    return report


def _lint_report(
    report: Report,
    known_ids: set[str],
    *,
    output_form: str,
    depth: str,
) -> list[str]:
    """返回问题列表（空 = 通过）。"""
    problems: list[str] = []

    dangling = report.validate_citations(known_ids)
    if dangling:
        problems.append(f"引用了不存在的来源：{', '.join(dangling)}（只能引用 {', '.join(sorted(known_ids))}）")

    missing = report.missing_sections()
    if missing:
        problems.append(f"缺少章节：{', '.join(missing)}")

    if output_form == "chart" and not report.charts():
        problems.append("output_form=图表为主，必须包含至少 1 张 chart 块（bar/pie）")
    if output_form in {"table", "narrative"} and not report.tables():
        problems.append("必须包含至少 1 张 table 块用于横向对比")

    if depth == "brief":
        paragraphs = sum(1 for b in report.blocks if b.type == "paragraph")
        if paragraphs > 5:
            problems.append(f"depth=快读版要求正文段落 ≤4，当前 {paragraphs} 段")

    return problems


def _strip_dangling_refs(report: Report, known_ids: set[str]) -> Report:
    """降级：把悬空引用删掉，保证交付一份引用自洽的报告。"""
    from app.agent.report_schema import CitationGroup

    for block in report.blocks:
        refs = getattr(block, "source_refs", None)
        if refs is not None:
            block.source_refs = [r for r in refs if r in known_ids]
        if isinstance(block, CitationGroup):
            block.source_ids = [r for r in block.source_ids if r in known_ids]
    # 图表引用被清空的，直接删掉该图表（比留一张无源图诚实）
    report.blocks = [
        b for b in report.blocks if not (isinstance(b, Chart) and not b.source_refs)
    ]
    return report


def _empty_evidence_report(question: str, version: int) -> Report:
    return Report(
        title=f"研究报告：{question}",
        version=version,
        blocks=[
            {"type": "heading", "level": 2, "text": "Executive Summary"},
            {
                "type": "paragraph",
                "text": "本次研究未能获取到任何可用证据，因此无法给出有依据的结论。",
            },
            {"type": "heading", "level": 2, "text": "Research Method"},
            {
                "type": "paragraph",
                "text": "已尝试公网搜索与网页抓取，但全部工具调用失败或返回空结果。",
            },
            {"type": "heading", "level": 2, "text": "Main Findings"},
            {"type": "bullet_list", "items": ["无可用证据"]},
            {"type": "heading", "level": 2, "text": "Comparison"},
            {"type": "paragraph", "text": "证据不足，无法进行对比。"},
            {"type": "heading", "level": 2, "text": "Conclusion"},
            {
                "type": "callout",
                "variant": "warning",
                "title": "证据不足",
                "text": "建议检查网络连通性，或缩小研究范围后重试。",
            },
            {"type": "heading", "level": 2, "text": "Sources"},
            {"type": "paragraph", "text": "（无）"},
        ],
    )


def _fallback_report(
    question: str,
    evidence: list[Evidence],
    plan: Plan,
    version: int,
    *,
    reason: str,
) -> Report:
    """LLM 彻底失败时的兜底：用证据拼一份「诚实但朴素」的报告。

    有降级报告 > 没有报告。用户至少能看到抓到了什么。
    """
    table_rows = [
        [e.id, e.title[:40], e.domain, e.source_type] for e in evidence[:12]
    ]
    return Report(
        title=f"研究报告：{question}",
        version=version,
        blocks=[
            {"type": "heading", "level": 2, "text": "Executive Summary"},
            {
                "type": "callout",
                "variant": "warning",
                "title": "自动生成失败",
                "text": f"报告生成模型未能产出合法结构（{reason}）。以下为已收集证据的原始汇总。",
            },
            {"type": "heading", "level": 2, "text": "Research Method"},
            {
                "type": "paragraph",
                "text": f"按计划执行了 {len(plan.tasks)} 个子任务，共沉淀 {len(evidence)} 条证据。",
            },
            {"type": "heading", "level": 2, "text": "Main Findings"},
            {
                "type": "bullet_list",
                "items": [f"[{e.id}] {e.title[:80]}" for e in evidence[:8]] or ["无"],
            },
            {"type": "heading", "level": 2, "text": "Comparison"},
            {
                "type": "table",
                "caption": "已收集来源一览",
                "columns": ["来源", "标题", "域名", "类型"],
                "rows": table_rows or [["-", "-", "-", "-"]],
                "source_refs": [e.id for e in evidence[:12]],
            },
            {"type": "heading", "level": 2, "text": "Conclusion"},
            {"type": "paragraph", "text": "请参考上方来源自行判断；自动结论生成失败。"},
            {"type": "heading", "level": 2, "text": "Sources"},
            {
                "type": "citation_group",
                "title": "参考来源",
                "source_ids": [e.id for e in evidence] or ["S1"],
            },
        ],
    )


def _mark_degraded(report: Report, reason: str) -> None:
    """给降级报告打标记，供图节点判断「要不要发 error 事件」。

    为什么不在 write_report 里直接发事件：它是纯函数，不该依赖 hooks。
    用 Pydantic 的私有属性携带元信息，序列化时不会泄漏到 JSON。
    """
    try:
        object.__setattr__(report, "_degraded", True)
        object.__setattr__(report, "_degraded_reason", reason[:300])
    except Exception:  # noqa: BLE001
        pass


def is_degraded(report: Any) -> bool:
    return bool(getattr(report, "_degraded", False))


def degraded_reason(report: Any) -> str:
    return str(getattr(report, "_degraded_reason", ""))


def fallback_report_for_state(state: Any, *, reason: str) -> Report:
    """图节点用的兜底入口：从 ResearchState 里取需要的东西。

    注意：``Plan`` 要求至少 1 个 task，所以不能传空列表 —— 否则兜底本身
    又会抛 ValidationError，等于没有兜底（这个坑实测踩到过）。
    """
    question = str(state.get("question") or "研究报告")
    plan = state.get("plan")
    if plan is None:
        plan = Plan(
            objective=question,
            tasks=[
                ResearchTask(
                    id="T_fallback",
                    question=f"{question}（兜底占位任务）",
                    purpose="报告生成失败时的占位",
                )
            ],
        )
    return _fallback_report(
        question,
        list(state.get("evidence") or []),
        plan,
        1,
        reason=reason,
    )