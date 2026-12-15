"""澄清反问（§4.2）—— 先问清楚，再开工。

三个不可退让的约束：
1. **固定 6 个维度**，LLM 只能从中挑 2-4 个，**不允许发明新维度**
   —— 这是选项质量唯一的保障（§4.2.2）
2. **允许 0 问**：问题足够明确时直接进 Planner
3. **每题必须预填默认值**，一键「按推荐开始」即可开跑

数据结构是前端渲染的唯一契约，字段名与 §4.2.3 完全一致。
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

Dimension = Literal[
    "scope", "time_window", "depth", "output_form", "source_pref", "compare_axes"
]

ALLOWED_DIMENSIONS: tuple[str, ...] = (
    "scope",
    "time_window",
    "depth",
    "output_form",
    "source_pref",
    "compare_axes",
)

# 每个维度的默认选项模板 —— LLM 只负责生成文案，不给它自由发挥的空间
DIMENSION_TEMPLATES: dict[str, dict[str, Any]] = {
    "scope": {
        "title": "研究范围",
        "type": "single",
        "options": [
            {"id": "compare_all", "label": "三者横向对比", "description": "覆盖全部对象", "recommended": True},
            {"id": "deep_one", "label": "只深入一个", "description": "聚焦单一对象", "recommended": False},
            {"id": "add_more", "label": "加上更多方案", "description": "如 Dify、Coze", "recommended": False},
        ],
        "default": ["compare_all"],
    },
    "time_window": {
        "title": "时间窗口",
        "type": "single",
        "options": [
            {"id": "1y", "label": "近 1 年", "description": "只看最新", "recommended": True},
            {"id": "3y", "label": "近 3 年", "description": "兼顾稳定版本", "recommended": False},
            {"id": "all", "label": "不限", "description": "含演进历史", "recommended": False},
        ],
        "default": ["1y"],
    },
    "depth": {
        "title": "深度篇幅",
        "type": "single",
        "options": [
            {"id": "brief", "label": "快读版", "description": "1 屏读完", "recommended": False},
            {"id": "standard", "label": "标准报告", "description": "5-8 段", "recommended": True},
            {"id": "deep", "label": "深度长文", "description": "多轮验证", "recommended": False},
        ],
        "default": ["standard"],
    },
    "output_form": {
        "title": "产出形态",
        "type": "single",
        "options": [
            {"id": "table", "label": "对比表为主", "description": "便于逐项比较", "recommended": True},
            {"id": "narrative", "label": "叙述为主", "description": "连贯论述", "recommended": False},
            {"id": "chart", "label": "图表为主", "description": "柱/饼图呈现", "recommended": False},
        ],
        "default": ["table"],
    },
    "source_pref": {
        "title": "来源偏好",
        "type": "single",
        "options": [
            {"id": "official", "label": "官方文档优先", "description": "权威但可能滞后", "recommended": True},
            {"id": "github", "label": "GitHub 优先", "description": "看指标与代码", "recommended": False},
            {"id": "paper", "label": "论文优先", "description": "学术严谨", "recommended": False},
            {"id": "chinese", "label": "中文来源优先", "description": "阅读成本低", "recommended": False},
        ],
        "default": ["official"],
    },
    "compare_axes": {
        "title": "对比维度",
        "type": "multi",
        "options": [
            {"id": "feature", "label": "功能", "description": "能力覆盖", "recommended": True},
            {"id": "ecosystem", "label": "生态与社区", "description": "活跃度与集成", "recommended": True},
            {"id": "learning", "label": "学习成本", "description": "上手难度", "recommended": False},
            {"id": "scenario", "label": "适用场景", "description": "何时选它", "recommended": True},
        ],
        "default": ["feature", "ecosystem", "scenario"],
    },
}


class Option(BaseModel):
    id: str
    label: str = Field(..., max_length=12)
    description: str | None = Field(None, max_length=20)
    recommended: bool = False


class Question(BaseModel):
    id: str
    dimension: Dimension
    title: str = Field(..., max_length=20)
    type: Literal["single", "multi", "free"]
    options: list[Option] = Field(default_factory=list)
    default: list[str] = Field(default_factory=list)
    allow_custom: bool = True
    required: bool = True

    @model_validator(mode="after")
    def _check_shape(self) -> "Question":
        if self.type in {"single", "multi"}:
            if not (2 <= len(self.options) <= 4):
                raise ValueError(
                    f"{self.dimension} 的选项必须是 2-4 个，当前 {len(self.options)} 个"
                )
            option_ids = {o.id for o in self.options}
            unknown = [d for d in self.default if d not in option_ids]
            if unknown:
                raise ValueError(f"default 引用了不存在的选项：{unknown}")
            if self.type == "single" and len(self.default) > 1:
                raise ValueError(f"{self.dimension} 是单选，default 最多 1 个")
        return self


class Clarification(BaseModel):
    run_id: str
    questions: list[Question] = Field(default_factory=list, max_length=4)
    allow_skip: bool = True

    @model_validator(mode="after")
    def _check(self) -> "Clarification":
        dims = [q.dimension for q in self.questions]
        if len(dims) != len(set(dims)):
            raise ValueError("同一维度不能问两次")
        for q in self.questions:
            if q.dimension not in ALLOWED_DIMENSIONS:
                raise ValueError(f"不允许的维度：{q.dimension}")
        return self

    def defaults_as_answers(self) -> dict[str, list[str]]:
        """「按推荐开始」= 直接用每题 default。"""
        return {q.id: list(q.default) for q in self.questions if q.default}

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump()


# --------------------------------------------------------------------------
# 生成
# --------------------------------------------------------------------------

CLARIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "needs_clarification": {
            "type": "boolean",
            "description": "问题是否真的需要澄清。已足够明确时必须为 false（允许 0 问）",
        },
        "reason": {"type": "string", "description": "一句话说明为什么问 / 为什么不问"},
        "questions": {
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "object",
                "properties": {
                    "dimension": {
                        "type": "string",
                        "enum": list(ALLOWED_DIMENSIONS),
                        "description": "只能从这 6 个维度里选，不允许发明新维度",
                    },
                    "title": {
                        "type": "string",
                        "description": "一句话提问，不超过 20 字，例如「研究范围？」",
                    },
                    "type": {"type": "string", "enum": ["single", "multi", "free"]},
                    "options": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 4,
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "英文短 id"},
                                "label": {"type": "string", "description": "不超过 12 字"},
                                "description": {
                                    "type": "string",
                                    "description": "不超过 20 字，hover 显示",
                                },
                                "recommended": {"type": "boolean"},
                            },
                            "required": ["id", "label", "recommended"],
                            "additionalProperties": False,
                        },
                    },
                    "default": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "默认选中的 option id，必须存在于 options 中",
                    },
                },
                "required": ["dimension", "title", "type", "options", "default"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["needs_clarification", "reason", "questions"],
    "additionalProperties": False,
}

SYSTEM = """你是研究需求分析师。判断用户的研究问题是否足够明确，需要时提出澄清问题。

判断标准 —— 只有满足以下全部条件才可 needs_clarification=false：
1. 研究**对象**明确（比什么/研究什么）
2. 研究**范围**明确（横向对比还是深入一个）
3. **产出形态**明确（要表、要图、还是要叙述）

否则必须提问。提问规则（非常重要）：
- 最多 4 个问题，**同一轮问完**，绝不连环追问
- 只能从这 6 个维度里选：scope / time_window / depth / output_form / source_pref / compare_axes
- **不允许发明新维度**
- 每题 2-4 个选项，每个选项 label 不超过 12 字、description 不超过 20 字
- 每题必须给 default（默认选中的 option id），且 default 必须存在于 options 中
- 每题必须有且只有 1 个 recommended=true 的选项
- 优先问「回答错了代价最大」的维度：scope、output_form、depth
"""


async def generate_clarification(
    question: str,
    client: Any,
    *,
    run_id: str,
) -> Clarification:
    """让 LLM 判断是否需要澄清，并生成结构化问题。

    任何异常或不合规输出 → 返回「0 问」的 Clarification（绝不阻塞用户）。
    """
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"研究问题：{question}"},
    ]

    try:
        raw = await client.complete_structured(
            messages,
            CLARIFY_SCHEMA,
            schema_name="Clarification",
            # 澄清只输出 2-4 个小问题，2048 足够；不继承全局上限
            max_tokens=2048,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("澄清生成失败，跳过澄清：%s", exc)
        return Clarification(run_id=run_id, questions=[], allow_skip=True)

    if not raw.get("needs_clarification"):
        logger.info("问题已足够明确，跳过澄清：%s", raw.get("reason"))
        return Clarification(run_id=run_id, questions=[], allow_skip=True)

    questions: list[Question] = []
    seen_dims: set[str] = set()

    for idx, item in enumerate(raw.get("questions") or []):
        dim = item.get("dimension")
        if dim not in ALLOWED_DIMENSIONS or dim in seen_dims:
            # 维度不合法或重复 → 丢弃，绝不接受 LLM 发明的维度
            logger.info("丢弃非法/重复维度：%r", dim)
            continue
        seen_dims.add(dim)

        try:
            q = _build_question(item, idx)
        except Exception as exc:  # noqa: BLE001
            logger.info("丢弃不合规问题 %r：%s", dim, exc)
            continue
        questions.append(q)
        if len(questions) >= 4:
            break

    # 一问都没有 → 视为无需澄清
    return Clarification(run_id=run_id, questions=questions, allow_skip=True)


def _clean_label(raw: str, *, limit: int = 12) -> str:
    """把模型给的长标签压到 <=12 字，且不能截出半个括号。

    例：「整体定位对比（适合场景、核心差异化）」→「整体定位对比」
        「架构与工程化能力」→「架构与工程化能力」
    """
    import re

    text = (raw or "").strip()
    if not text:
        return ""
    # 先剥掉括号补充说明（中文/英文括号）
    stripped = re.sub(r"[（(][^）)]*[）)]", "", text).strip()
    if stripped:
        text = stripped
    # 去掉结尾的标点
    text = text.rstrip("：:，,。.、 ")
    if len(text) <= limit:
        return text
    return text[:limit].rstrip("：:，,。.、 ")


def _clean_description(raw: Any, *, limit: int = 20) -> str | None:
    """描述压到 <=20 字，且尽量在标点处断开，避免出现「底层机」这种半截词。"""
    if not raw:
        return None
    text = " ".join(str(raw).split())
    if len(text) <= limit:
        return text
    # 在标点处截断（保留标点前的完整语义）
    head = text[:limit]
    for sep in ("，", ",", "、", "；", ";", "。", " "):
        idx = head.rfind(sep)
        if idx >= limit // 2:
            return head[:idx]
    return head


def _build_question(item: dict[str, Any], idx: int) -> Question:
    dim = item["dimension"]
    options_raw = item.get("options") or []

    options = [
        Option(
            id=str(o.get("id") or f"o{i}"),
            label=_clean_label(str(o.get("label") or "")),
            description=_clean_description(o.get("description")),
            recommended=bool(o.get("recommended")),
        )
        for i, o in enumerate(options_raw)
        if _clean_label(str(o.get("label") or ""))
    ]

    # 选项数量不合法 → 用维度模板兜底，而不是丢掉整个问题
    if not (2 <= len(options) <= 4):
        return _question_from_template(dim, idx, item.get("title"))

    option_ids = {o.id for o in options}
    defaults = [d for d in (item.get("default") or []) if d in option_ids]
    if not defaults:
        # 模型给的 default 常常是 "a"/"选项1" 这种占位符 —— 回退到 recommended
        rec = [o.id for o in options if o.recommended]
        defaults = rec[:1] if rec else [options[0].id]

    qtype = item.get("type")
    if qtype not in {"single", "multi", "free"}:
        qtype = DIMENSION_TEMPLATES.get(dim, {}).get("type", "single")

    if qtype == "single" and len(defaults) > 1:
        defaults = defaults[:1]
    # multi 且模型没给默认值时，采用全部 recommended
    if qtype == "multi" and not defaults:
        defaults = [o.id for o in options if o.recommended] or [options[0].id]

    # 保证恰好一个 recommended
    if not any(o.recommended for o in options):
        target = options[0]
        for o in options:
            if o.id in defaults:
                target = o
                break
        target.recommended = True

    return Question(
        id=f"q_{dim}",
        dimension=dim,
        title=_clean_title(item.get("title"), dim),
        type=qtype,
        options=options,
        default=defaults,
        allow_custom=True,
    )


def _clean_title(raw: Any, dim: str) -> str:
    """题目 <=20 字，且优先用维度模板的短标题（LLM 爱写长句）。"""
    text = " ".join(str(raw or "").split()).rstrip("？?")
    if text and len(text) <= 20:
        return text + "？"
    return DIMENSION_TEMPLATES.get(dim, {}).get("title", dim)


def _question_from_template(dim: str, idx: int, title: Any = None) -> Question:
    tpl = DIMENSION_TEMPLATES[dim]
    return Question(
        id=f"q_{dim}",
        dimension=dim,  # type: ignore[arg-type]
        title=str(title or tpl["title"])[:20],
        type=tpl["type"],
        options=[Option(**o) for o in tpl["options"]],
        default=list(tpl["default"]),
        allow_custom=True,
    )


def build_default_clarification(run_id: str, dimensions: list[str] | None = None) -> Clarification:
    """不走 LLM 的兜底澄清卡（LLM 不可用时仍能演示 0 打字流程）。"""
    dims = dimensions or ["scope", "depth", "output_form"]
    return Clarification(
        run_id=run_id,
        questions=[_question_from_template(d, i) for i, d in enumerate(dims)],
        allow_skip=True,
    )


# --------------------------------------------------------------------------
# 答案 → 记忆 / 下游约束
# --------------------------------------------------------------------------


def _map_semantic(dimension: str, picked: list[str], q: Question) -> str | None:
    """把「模型自己起的 option id」映射到我们的规范取值。

    模型经常给出 overview/report/table_chart 这类自造 id，直接按 id 查表会落空，
    导致 output_form / depth 静默失效。因此按 **id → label → description** 三级
    关键词匹配，保证用户的选择真的影响下游（§4.2.5 硬要求）。
    """
    if not picked:
        return None
    raw = picked[0]
    label = next((o.label for o in q.options if o.id == raw), "")
    desc = next((o.description or "" for o in q.options if o.id == raw), "")
    haystack = f"{raw} {label} {desc}".lower()

    if dimension == "depth":
        if any(k in haystack for k in ("brief", "快读", "概览", "快速", "简短", "一屏", "overview")):
            return "brief"
        if any(k in haystack for k in ("deep", "深入", "深度", "长文", "详细", "完整报告")):
            return "deep"
        if any(k in haystack for k in ("standard", "标准", "常规", "中等")):
            return "standard"
        return "standard"

    if dimension == "output_form":
        if any(k in haystack for k in ("chart", "图", "可视化", "饼", "柱")):
            return "chart"
        if any(k in haystack for k in ("narrative", "叙述", "文字", "段落")):
            return "narrative"
        if any(k in haystack for k in ("table", "表", "对比表")):
            return "table"
        return "table"

    return None


def answers_to_constraints(
    clarification: Clarification,
    answers: dict[str, list[str]],
) -> tuple[list[str], dict[str, Any]]:
    """把答案翻译成 (人类可读约束列表, 机器可读设置)。

    机器可读设置直接驱动下游：
      output_form=chart → Reporter 必须产 Chart
      depth=brief      → 段落数受限、Verifier 降低门槛
      compare_axes     → Comparison 章节的列
    """
    labels = {
        "scope": "研究范围",
        "time_window": "时间窗口",
        "depth": "深度篇幅",
        "output_form": "产出形态",
        "source_pref": "来源偏好",
        "compare_axes": "对比维度",
    }
    axis_keywords = {
        "功能": ("功能", "能力", "feature", "架构", "arch", "编排"),
        "生态与社区": ("生态", "社区", "ecosystem", "star", "github", "集成"),
        "学习成本": ("学习", "成本", "learning", "上手", "易用", "曲线", "usability"),
        "性能": ("性能", "performance", "延迟", "吞吐"),
        "适用场景": ("场景", "scenario", "用途", "适用", "选型"),
    }

    constraints: list[str] = []
    settings: dict[str, Any] = {}

    for q in clarification.questions:
        picked = answers.get(q.id) or answers.get(q.dimension) or []
        if not picked:
            continue

        option_labels = {o.id: o.label for o in q.options}
        human = [option_labels.get(p, p) for p in picked]
        constraints.append(f"{labels.get(q.dimension, q.dimension)}={'+'.join(human)}")

        if q.dimension in {"output_form", "depth"}:
            value = _map_semantic(q.dimension, picked, q)
            if value:
                settings[q.dimension] = value
        elif q.dimension == "compare_axes":
            axes: list[str] = []
            for p in picked:
                text = f"{p} {option_labels.get(p, '')}".lower()
                matched = False
                # 一个选项可能同时覆盖多个维度（如「架构+适用场景」），
                # 因此扫描全部关键词，而不是命中第一个就 break。
                for axis, keys in axis_keywords.items():
                    if any(k.lower() in text for k in keys):
                        if axis not in axes:
                            axes.append(axis)
                        matched = True
                if not matched:
                    # 自由输入：原样当作一个对比维度
                    label = option_labels.get(p, p)
                    if label and label not in axes:
                        axes.append(label)
            settings["compare_axes"] = axes or ["功能", "生态与社区", "学习成本", "适用场景"]
        elif q.dimension in {"time_window", "source_pref", "scope"}:
            settings[q.dimension] = picked[0]

    return constraints, settings


def summarize_answers(
    clarification: Clarification,
    answers: dict[str, list[str]],
) -> str:
    """实时回显的一行摘要：``近 3 年 · 标准报告 · 对比表为主 · 功能+生态``。"""
    parts: list[str] = []
    for q in clarification.questions:
        picked = answers.get(q.id) or answers.get(q.dimension) or []
        if not picked:
            continue
        labels = {o.id: o.label for o in q.options}
        parts.append("+".join(labels.get(p, p) for p in picked))
    return " · ".join(parts)
