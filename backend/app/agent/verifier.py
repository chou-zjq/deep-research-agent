"""Verifier：判断证据是否充分、是否冲突，不足则驱动回环（§8 L5）。

关键约束：
- ``max_rounds`` 保护 —— 回环最多 N 次，防止无限重研
- 证据门槛随 ``depth`` 变化（§4.2.5：快读版降低门槛）
- 冲突必须显式记录，不能被静默忽略
"""

from __future__ import annotations

import logging
from typing import Any

from app.agent.models import Evidence, Plan, VerificationResult
from app.services.llm import LLMClient

logger = logging.getLogger(__name__)

VERIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "sufficient": {
            "type": "boolean",
            "description": "现有证据是否足以写出可信、有引用的报告",
        },
        "confidence": {"type": "number", "description": "0-1 之间，对结论的把握"},
        "missing": {
            "type": "array",
            "items": {"type": "string"},
            "description": "还缺哪些关键信息（sufficient=false 时必填）",
        },
        "conflicts": {
            "type": "array",
            "items": {"type": "string"},
            "description": "来源之间互相矛盾的点；没有就给空数组",
        },
        "follow_up_questions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "为了补齐缺口，下一轮应该研究的具体问题（最多 2 条）",
        },
        "reason": {"type": "string", "description": "一句话说明判断依据"},
    },
    "required": ["sufficient", "confidence", "missing", "conflicts", "follow_up_questions", "reason"],
    "additionalProperties": False,
}

SYSTEM = """你是研究质量审核员。你要判断：现有证据够不够回答**用户的研究问题**。

**判断基准是用户的问题，不是计划任务列表。**
计划只是手段，可能包含超出问题范围的探索性任务。
若某个计划任务涉及问题里没问的维度（例如问「版本演进」却去查「各客户端支持情况」、
「GitHub star 趋势」），该任务没查到**不算缺口**，不要因此判 insufficient。
反过来，问题明确要求的每个方面都必须有证据。

判断标准：
1. 问题要求的每个方面是否都被覆盖？
2. 关键事实是否有**至少两个独立来源**支持？（只有 1 个来源 = 证据薄弱）
3. 是否有来源之间互相矛盾却未被解释？
4. 是否存在只有摘要、没读过正文的关键来源？

证据标注说明（每条证据标题前都有 `(域名 · 类型)`）：
- `webpage`  = 已读过的网页正文，含细节，可信度最高
- `github`   = GitHub 官方数据/Release 记录/仓库文件原文，一手来源
- `search_result` = 只有搜索摘要，没有细节，**不能作为关键结论的唯一依据**

因此：
- 若某方面已有 `webpage` 或 `github` 证据覆盖，就不要再以「缺少该方面」为由判不足
- 版本号、日期、变更清单这类事实，只要 `github` 证据里出现了，就视为已覆盖
- 只有当你确实在证据里找不到某个关键事实时，才说它缺失

**关于证据里的「…(本条另有 N 字未展示)」**：
那是**展示配额**，不是数据缺失。该条证据在系统里是完整的、报告生成时会读到全文。
绝对不要以「内容被截断」为由判 insufficient，也不要把它写成 missing 项 ——
你可以基于已展示的部分判断覆盖情况，未展示部分按「已存在」处理。

**关于「某版本没有 changelog」**：
版本演进类问题里，**首个发布版本本来就没有 changelog**（changelog 记录的是
「相对上一版的变化」，没有上一版自然没有条目）。这是正常现象，不是缺口。
同理，不要凭空断定存在某个中间版本 —— 只依据证据里实际出现的版本号，
不要自己补一个版本号再要求补它的资料。

**关于重复来源**：
同一条 changelog 被多个版本引用、或同一 URL 的摘要版与正文版并存，属正常现象。
判断「独立来源」时按域名+内容实质计，不要因为条数多就认为已交叉验证，
也不要因为条数少就认为证据薄弱 —— 关键看是否覆盖了问题要求的每个方面。

纪律：
- 宁可说「不够」也不要放过明显缺口；但也不要把「不够完美」当成「不够用」。
- 冲突信息必须列出来，不要自行调和。
- follow_up_questions 必须是能直接拿去搜索的具体问题，不要空泛，
  且**只能针对问题本身要求的内容**。
"""


def evidence_brief(evidence: list[Evidence], *, max_items: int = 14, max_chars: int = 400) -> str:
    """把证据压缩成给 Verifier/Reporter 看的摘要块（控制 token）。

    **按相关度排序后取样**，不能按收集顺序取前 N 条 ——
    实测问题：`github_releases` 拿到的一手版本记录排在 S18-S25，
    而按顺序只取前 14 条时它们全被截掉，Verifier 因此判「完全没有版本演进证据」，
    白白多跑一轮回环。

    截断必须**显式标注**（``…(本条还有 N 字未展示)``）。
    反例（实测）：changelog 正文在 800 字处被硬截，Verifier 看到
    「Add sup」「SEP-」这种半句，把它当成「证据本身不完整」，
    连续 3 轮都判 insufficient 并要求「读取被截断的部分」——
    而正文其实早就完整存在库里。标注之后它才知道是「展示配额」而非「数据缺失」。
    """
    # 排序：相关度为主，但给「内容充实的证据」一个**有上限的等效加分**。
    #
    # 反例（实测踩过两次，都是同一类错误）：
    # 1) 按收集顺序取前 N 条 → github_releases 拿到的版本记录排在 S18-S25 全被截掉，
    #    Verifier 判「完全没有版本演进证据」。
    # 2) 只按 (relevance, len) 排序 → 4 条 star/fork 指标行（rel 0.90，几十字）
    #    挤掉了 20k 字的 2025-03-26 changelog（rel 0.85），
    #    Verifier 又说「该版本 changelog 缺失」，而它其实就在库里第 15 条。
    #
    # 为什么用「加分」而不是「分档」：分档的边界怎么写都别扭 ——
    # 0.90/0.85 归同档会把 0.95 的一手证据也拉平，归不同档又解决不了问题。
    # 加分则语义清晰：内容够长的证据等效 +0.05 相关度（最多 0.05），
    # 刚好能抵消「短指标行天然占优」，又不会让低相关度的长垃圾文翻身。
    _SUBSTANTIVE_BONUS = 0.05
    _SUBSTANTIVE_MIN_CHARS = 1500

    def _rank_key(e: Evidence) -> tuple[float, int]:
        size = len(e.content or e.snippet or "")
        bonus = _SUBSTANTIVE_BONUS if size >= _SUBSTANTIVE_MIN_CHARS else 0.0
        return (e.relevance + bonus, size)

    # ① 同一 URL 只留信息量最大的一条。
    #    实测：一次 run 里同一份 changelog 会被多个 task / 多轮回环重复抓取，
    #    82 条证据里有大量同 URL 副本，直接把展示窗口占满。
    by_url: dict[str, Evidence] = {}
    for e in evidence:
        key = (e.url or e.id).rstrip("/").lower()
        cur = by_url.get(key)
        if cur is None or len(e.content or "") > len(cur.content or ""):
            by_url[key] = e
    deduped = list(by_url.values())

    ranked = sorted(deduped, key=_rank_key, reverse=True)

    # ② 来源多样性：单个域名最多占窗口的一半。
    #    实测：模型先查错仓库（SDK 而非 spec）时，会产出几十条同域噪音，
    #    把真正的一手 changelog 挤出窗口。限制单域配额后，
    #    少量高价值来源不会被大量同源条目淹没。
    max_per_domain = max(2, max_items // 2)
    picked: list[Evidence] = []
    domain_count: dict[str, int] = {}
    overflow: list[Evidence] = []
    for e in ranked:
        d = e.domain or ""
        if domain_count.get(d, 0) < max_per_domain:
            picked.append(e)
            domain_count[d] = domain_count.get(d, 0) + 1
        else:
            overflow.append(e)
        if len(picked) >= max_items:
            break
    # 窗口没填满时，用溢出的高相关度证据补齐（不要浪费名额）
    if len(picked) < max_items:
        picked.extend(overflow[: max_items - len(picked)])

    parts: list[str] = []
    for e in picked:
        # 实质证据（读过正文 / 官方数据）给更长配额：
        # 版本变更、changelog 细节都在正文中段，400 字会被截掉关键内容。
        # github/webpage 是报告结论的主要依据，配额再放大一档 ——
        # changelog 类证据常 3-4k 字，配额太小等于让 Verifier 盲判。
        quota = max_chars * 5 if e.source_type in {"webpage", "github"} else max_chars
        full = (e.content or e.snippet or "").replace("\n", " ")
        body = full[:quota]
        if len(full) > quota:
            body += f" …(本条另有 {len(full) - quota} 字未展示，证据本身是完整的)"
        # 标注来源类型，让 Verifier 知道这是正文/官方数据还是仅摘要
        parts.append(f"[{e.id}] ({e.domain} · {e.source_type}) {e.title}\n{body}")
    if len(evidence) > len(picked):
        rest = len(evidence) - len(picked)
        parts.append(f"…另有 {rest} 条低相关度证据未列出")
    return "\n\n".join(parts)


async def verify(
    *,
    question: str,
    plan: Plan,
    evidence: list[Evidence],
    client: LLMClient,
    depth: str = "standard",
    round_index: int = 0,
) -> VerificationResult:
    """返回验证结论。LLM 失败时降级为「按证据量硬判断」。

    证据数量按**有效证据**统计：只有读过正文的证据（``source_type=webpage``）
    或客观指标（``github``）才算「实打实的证据」，纯摘要只算参考。
    否则 30 条无关摘要会让 Verifier 误以为「证据很充分」（实测发生过）。

    门槛按「每个任务至少 1 条实质证据」计算，而不是固定条数：
    2 个任务各读到 1 篇官方正文，就已经是合格的证据链，
    不该因为凑不满「4 条」而白白多跑一轮（每轮约 15-30s + token）。
    """
    substantive = [e for e in evidence if e.source_type in {"webpage", "github"}]
    task_count = max(1, len(plan.tasks))
    # 每任务至少 1 条，但总量不超过该深度档位的上限
    depth_cap = {"brief": 2, "standard": 5, "deep": 8}.get(depth, 5)
    min_evidence = min(depth_cap, task_count)

    if len(substantive) < min_evidence:
        return VerificationResult(
            sufficient=False,
            confidence=0.2,
            missing=[
                f"实质证据不足（读过正文/官方数据的仅 {len(substantive)} 条，"
                f"需要 ≥{min_evidence} 条；另有 {len(evidence) - len(substantive)} 条仅摘要）"
            ],
            conflicts=[],
            follow_up_questions=[
                f"{question} 的官方文档或 changelog 原文",
                f"{question} 的具体数据、版本号或时间线",
            ],
            reason="读过正文的证据数量未达门槛（未调用 LLM，节省预算）。",
        )

    messages = [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": (
                f"研究问题（判断基准，只有这里问到的才算必须覆盖）：\n{question}\n\n"
                f"计划目标：{plan.objective}\n"
                f"计划任务（手段，可能包含超出问题范围的探索项）：\n"
                + "\n".join(f"- {t.question}" for t in plan.tasks)
                + f"\n\n已有证据（共 {len(evidence)} 条，其中读过正文的实质证据 "
                f"{len(substantive)} 条）：\n{evidence_brief(evidence)}\n\n"
                f"这是第 {round_index + 1} 轮验证。请判断证据是否足以回答上面的研究问题。"
            ),
        },
    ]

    try:
        raw = await client.complete_structured(
            messages,
            VERIFY_SCHEMA,
            schema_name="Verification",
            max_tokens=2048,
        )
        result = VerificationResult(
            sufficient=bool(raw.get("sufficient")),
            confidence=float(raw.get("confidence") or 0),
            missing=list(raw.get("missing") or []),
            conflicts=list(raw.get("conflicts") or []),
            follow_up_questions=list(raw.get("follow_up_questions") or [])[:2],
            reason=str(raw.get("reason") or ""),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Verifier LLM 失败，降级为规则判断：%s", exc)
        result = VerificationResult(
            sufficient=len(evidence) >= min_evidence,
            confidence=0.5,
            missing=[] if len(evidence) >= min_evidence else ["验证器不可用，按证据量判断"],
            conflicts=[],
            follow_up_questions=[],
            reason=f"LLM 验证失败（{type(exc).__name__}），已按证据数量降级判断。",
        )

    # 硬性兜底：即使 LLM 说 sufficient，一条证据都没有也不许过
    if not evidence:
        result.sufficient = False
        result.confidence = 0.0
        if not result.missing:
            result.missing = ["没有任何证据"]

    return result


def should_loop(
    result: VerificationResult,
    *,
    round_index: int,
    max_rounds: int,
) -> bool:
    """是否要回环重研。"""
    if result.sufficient:
        return False
    if round_index + 1 >= max_rounds:
        return False
    if not result.follow_up_questions:
        return False
    return True
