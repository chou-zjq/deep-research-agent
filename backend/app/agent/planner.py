"""Planner：把研究问题拆成可执行 Task 列表（§8 L5）。

设计要点：
- 用 ``complete_structured`` 出结构化 Plan，不解析自然语言
- 任务数 3–5 条：太少覆盖不全，太多预算烧完还跑不到 Reporter
- **强制至少一条任务带对比/多来源**：Deep Research 的价值在交叉验证，
  只搜一次就写报告等于普通搜索
- 任务依赖（depends_on）只用于排序提示，不阻塞执行（单机并发没意义）
"""

from __future__ import annotations

import logging
from typing import Any

from app.agent.models import Plan, ResearchTask
from app.services.llm import LLMClient

logger = logging.getLogger(__name__)

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "objective": {
            "type": "string",
            "description": "用一句话重述研究目标，必须包含具体对象",
        },
        "rationale": {
            "type": "string",
            "description": "为什么这样拆分任务（1-2 句）",
        },
        "tasks": {
            "type": "array",
            "minItems": 3,
            "maxItems": 5,
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "T1/T2/T3 形式"},
                    "question": {
                        "type": "string",
                        "description": "这个子任务要查清的具体问题，含对象与范围，20-120 字",
                    },
                    "purpose": {"type": "string", "description": "它服务于总目标的哪一部分"},
                    "suggested_tools": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": [
                                "search_web",
                                "fetch_webpage",
                                "search_github",
                                "github_releases",
                                "github_file",
                                "calculate",
                            ],
                        },
                        "description": "建议使用的工具",
                    },
                    "depends_on": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "依赖的任务 id，可为空",
                    },
                },
                "required": ["id", "question", "purpose", "suggested_tools", "depends_on"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["objective", "rationale", "tasks"],
    "additionalProperties": False,
}

SYSTEM = """你是资深研究规划师。给定一个研究问题，你要拆出 3-5 个可执行的检索子任务。

硬性要求：
1. 任务必须具体到「能直接拿去搜索」，不能是「了解 X」这种空话。
2. 必须至少有一个任务负责**横向对比或多来源交叉验证**（对比类问题尤其如此）。
3. 若问题涉及框架/工具/库，至少有一个任务应使用 search_github 获取客观指标（star/活跃度）。
4. 任务之间尽量不重复；每个任务只解决一个子问题。
5. 全部用中文表述。

**范围纪律（重要）**：
所有任务都必须服务于**用户问的那件事**。不要自行扩大研究范围 ——
例如问「协议版本演进」，就只查版本与变更，不要额外安排
「各客户端支持情况」「star 趋势」「与竞品对比」这类用户没问的维度。
超范围任务会污染验证环节：验证器按任务清单核对覆盖度，
会因「用户没问的东西没查到」而反复判证据不足，白烧回环预算。

可用工具：search_web（公网搜索）、fetch_webpage（读正文）、search_github（GitHub 指标）、github_releases（Release 列表，版本演进类必用）、github_file（读仓库内 CHANGELOG/spec 原文）、calculate（计算）。
"""


async def make_plan(
    question: str,
    client: LLMClient,
    *,
    constraints: list[str] | None = None,
    extra_context: str = "",
) -> Plan:
    """生成研究计划。失败时抛 LLMError，由上层决定是否降级。"""
    user_parts = [f"研究问题：{question}"]
    if constraints:
        user_parts.append("必须遵守的约束：\n" + "\n".join(f"- {c}" for c in constraints))
    if extra_context:
        user_parts.append(extra_context)

    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]

    raw = await client.complete_structured(
        messages,
        PLAN_SCHEMA,
        schema_name="Plan",
        max_tokens=8192,
    )

    # 宽松归一：模型可能给出 T1 之外的形式，也可能少 depends_on
    # 关键：字段长度必须在这里裁掉。实测模型会塞进来 300+ 字的
    # 「直接搜索以下 5 类…不要自行调和」这种指令型文本，
    # 触发 ResearchTask.question 的 max_length=300 校验，整个 run 直接失败。
    #
    # 同时必须处理**过短**：ResearchTask.question 有 min_length=4，
    # 模型偶尔会给出「RAG」「MCP」这种两三个字的子问题（或只回一个词），
    # 直接构造就抛 ValidationError，异常冒到 run 级 → 整题失败。
    # 评测里 ms_02 就是这么挂的（src=0 / cite=0 / corr=0）。
    tasks: list[ResearchTask] = []
    for i, item in enumerate(raw.get("tasks") or [], start=1):
        q = _clip(str(item.get("question") or "").strip(), 300)
        if not q:
            continue
        if len(q) < 4:
            # 太短的子问题没有检索价值，补上下文而不是丢弃
            # （丢弃会让任务数掉到 Plan.min_length=1 以下，同样炸）
            q = _clip(f"{question} 的 {q} 方面", 300)
        tasks.append(
            ResearchTask(
                id=_clip(str(item.get("id") or f"T{i}"), 64),
                question=q,
                purpose=_clip(str(item.get("purpose") or "").strip(), 200),
                suggested_tools=list(item.get("suggested_tools") or ["search_web"])[:4],
                depends_on=list(item.get("depends_on") or [])[:8],
            )
        )

    # 兜底：模型一个任务都没给出来时，用内置通用计划，别让 Plan 校验失败
    if not tasks:
        logger.warning("Planner 未产出任何有效任务，使用兜底计划")
        return fallback_plan(question)

    plan = Plan(
        objective=_clip(str(raw.get("objective") or question).strip(), 500),
        tasks=tasks,
        rationale=str(raw.get("rationale") or "").strip(),
    )
    logger.info("Planner 产出 %d 个任务", len(plan.tasks))
    return plan


def _clip(text: str, limit: int) -> str:
    """把字段裁到 Pydantic 上限以内，尽量在标点处断开。

    为什么需要在归一化层做：模型会输出 300+ 字的「指令型」文本，
    直接触发 ``ResearchTask.question`` 的 max_length 校验，
    异常一路冒到 run 级，整个 run 变 failed。字段超长不该有这种杀伤力。
    """
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    head = text[:limit]
    for sep in ("。", "！", "？", "；", ";", "，", ",", " "):
        idx = head.rfind(sep)
        if idx >= limit // 2:
            return head[:idx].strip()
    return head.rstrip()


# --------------------------------------------------------------------------
# 预算控制：按题目复杂度裁剪，避免简单题也跑满 4 任务 × 3 轮验证
# --------------------------------------------------------------------------

# 简单事实题不需要横向对比，2 个任务足够（官方来源 + 佐证）
SIMPLE_MARKERS = (
    "是什么",
    "谁提出",
    "哪个团队",
    "什么时候",
    "多少",
    "定义",
    "什么是",
)

#: 出现这些词就**一定不是**简单事实题 —— 哪怕同时命中了 SIMPLE_MARKERS。
#:
#: 反例（真实踩过）：「MCP 从发布至今经历了哪些协议版本演进？每个版本的关键变更
#: 分别是什么？」命中了「是什么」，被判成简单题 → 任务裁到 2 个、回环上限压到 1 轮
#: → Verifier 说「证据不足、要补 changelog」也**永远不会执行**，
#: 最终交付一份只有版本号、没有变更内容的报告，置信度被判低。
#: 判「简单」必须比判「复杂」更保守：误判简单会静默关掉整个补证机制。
COMPLEX_MARKERS = (
    # 对比/选型
    "比较", "对比", "差异", "区别", "哪个更好", "选型", "优劣",
    # 演进/历史/时间线
    "演进", "演变", "历史", "变更", "变化", "版本", "时间线", "历程", "迭代",
    # 多面覆盖
    "每个", "各个", "分别", "哪些", "各版本", "关键", "主要",
    # 因果/机制/深度
    "为什么", "原因", "如何", "怎么", "机制", "原理", "影响", "趋势",
    "分析", "评估", "拆解", "实现", "架构",
)

#: 超过这个长度基本不可能是「一句话事实题」
SIMPLE_MAX_CHARS = 32


def looks_simple(question: str) -> bool:
    """粗判「简单事实题」。

    判据必须**双向保守**：
    - 命中明确的事实性问法
    - 且不含任何复杂信号（对比/演进/多面/因果）
    - 且题目足够短（长题几乎总是多子问题）

    这个函数的返回值会同时关掉「任务预算裁剪」和「验证回环」两条机制，
    所以宁可真题判复杂（多花一点预算），也不要复杂题判简单（丢掉补证能力）。
    """
    q = (question or "").strip()
    if not q:
        return False
    if len(q) > SIMPLE_MAX_CHARS:
        return False
    if any(k in q for k in COMPLEX_MARKERS):
        return False
    return any(k in q for k in SIMPLE_MARKERS)


def apply_budget(plan: Plan, *, question: str, depth: str = "standard") -> Plan:
    """按题目复杂度裁剪任务数。

    实测：简单事实题也会被拆成 4 个任务、跑 3 轮验证，单题耗时 ~290s。
    对「XX 是什么」这类问题，2 个任务（事实 + 佐证）已经足够，
    多余任务只会把 token 和延迟翻倍，不会提升答案质量。

    注意：**不删掉带对比性质的任务**，因为那正是 Deep Research 的价值所在。
    """
    limit = 2 if looks_simple(question) else (3 if depth == "brief" else 4)

    if len(plan.tasks) <= limit:
        return plan

    kept = plan.tasks[:limit]
    dropped = plan.tasks[limit:]
    logger.info(
        "预算裁剪：%d → %d 个任务（question=%r, depth=%s），丢弃 %s",
        len(plan.tasks),
        len(kept),
        question[:40],
        depth,
        [t.id for t in dropped],
    )
    return Plan(objective=plan.objective, tasks=kept, rationale=plan.rationale)


def fallback_plan(question: str) -> Plan:
    """LLM 不可用时的兜底计划 —— 保证流水线还能跑出东西，而不是整体失败。"""
    return Plan(
        objective=question,
        rationale="LLM 规划失败，使用内置通用检索策略。",
        tasks=[
            ResearchTask(
                id="T1",
                question=f"{question} 的核心概念与现状",
                purpose="建立基础事实",
                suggested_tools=["search_web"],
            ),
            ResearchTask(
                id="T2",
                question=f"{question} 的对比与差异",
                purpose="横向对比",
                suggested_tools=["search_web", "fetch_webpage"],
            ),
            ResearchTask(
                id="T3",
                question=f"{question} 的实践案例与评价",
                purpose="补充一手证据",
                suggested_tools=["search_web", "fetch_webpage"],
            ),
        ],
    )
