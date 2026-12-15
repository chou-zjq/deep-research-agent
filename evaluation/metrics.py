"""评测指标定义（L10）。

六个指标，全部可自动计算，不依赖人工标注：

- Task Success Rate      run 是否完成且报告结构完整
- Citation Accuracy      报告引用中真实存在于 sources 的比例
- Answer Correctness     报告是否命中 expected_keywords（覆盖率）
- Tool Selection Accuracy 实际调用的工具是否覆盖 requires_tool
- P95 Latency            完成耗时
- Token Usage            累计 token

为什么用「关键词覆盖率」而不是 LLM 打分：
- 可复现：同一 dataset 跑两次结果可比
- 零成本：不额外调用模型
- 局限也明确：只衡量「有没有讲到」，不衡量「讲得好不好」——在 README 里写清楚
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CaseResult:
    case_id: str
    category: str
    question: str
    run_id: str | None = None

    status: str = "pending"
    duration_ms: int = 0
    tokens: int = 0

    # 指标
    task_success: bool = False
    citation_accuracy: float = 0.0
    answer_correctness: float = 0.0
    tool_selection_accuracy: float = 0.0
    has_table: bool = False
    has_chart: bool = False

    # 诊断信息
    source_count: int = 0
    citation_total: int = 0
    citation_valid: int = 0
    keywords_hit: list[str] = field(default_factory=list)
    keywords_missed: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    tools_required: list[str] = field(default_factory=list)
    conflicts_reported: int = 0
    verification_rounds: int = 0
    error: str | None = None

    #: 该用例期望的产出形态（table / chart / narrative）。
    #: 为什么要记：评测走 skip_clarify，output_form 恒为 table，
    #: 此时 chart_rate == 0 是**正常**的，不该报「图表产出率极低」。
    expected_form: str = "table"

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "category": self.category,
            "question": self.question,
            "run_id": self.run_id,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "tokens": self.tokens,
            "task_success": self.task_success,
            "citation_accuracy": round(self.citation_accuracy, 4),
            "answer_correctness": round(self.answer_correctness, 4),
            "tool_selection_accuracy": round(self.tool_selection_accuracy, 4),
            "has_table": self.has_table,
            "has_chart": self.has_chart,
            "source_count": self.source_count,
            "citation_total": self.citation_total,
            "citation_valid": self.citation_valid,
            "keywords_hit": self.keywords_hit,
            "keywords_missed": self.keywords_missed,
            "tools_used": self.tools_used,
            "tools_required": self.tools_required,
            "conflicts_reported": self.conflicts_reported,
            "verification_rounds": self.verification_rounds,
            "expected_form": self.expected_form,
            "error": self.error,
        }


def compute_citation_accuracy(citation_ids: list[str], known_ids: set[str]) -> tuple[float, int, int]:
    """引用准确率 = 有效引用 / 总引用。

    没有引用时记 0（而不是 1）——「没有引用」不能算「引用全对」。
    """
    if not citation_ids:
        return 0.0, 0, 0
    valid = sum(1 for c in citation_ids if c in known_ids)
    return valid / len(citation_ids), len(citation_ids), valid


#: 同义表述组：命中组内任一写法即视为命中该关键词。
#:
#: 为什么需要：这是「措辞」问题，不是「内容」问题。
#: 实测 sf_03（SQLite WAL）报告写的是「Write-Ahead Logging，**写前日志**」，
#: 数据集关键词是「预写」，字面不等 → 判 miss，正确率从 1.0 掉到 0.67，
#: 看上去像「模型没讲清楚」，实际是评测口径把同义词当成了缺失。
#: 只做**显式、可审计**的同义映射，不引入模糊匹配（那会让指标不可复现）。
_KEYWORD_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("预写", "写前", "write-ahead", "write ahead"),
    ("上下文", "context", "上下文窗口"),
    ("并发", "concurrency", "concurrent"),
    ("编排", "orchestration", "orchestrator"),
    ("持久化", "persistence", "persistent", "durable"),
    ("状态", "state", "状态机", "checkpoint"),
    ("图", "graph"),
    ("检查点", "checkpoint", "检查点机制"),
    ("微调", "fine-tune", "fine tuning", "微调训练"),
    ("向量", "vector", "embedding", "嵌入"),
)


def _keyword_hit(keyword: str, lowered_text: str) -> bool:
    key = (keyword or "").lower()
    if not key:
        return False
    if key in lowered_text:
        return True
    for group in _KEYWORD_ALIAS_GROUPS:
        lowered_group = [g.lower() for g in group]
        if key in lowered_group:
            return any(g in lowered_text for g in lowered_group)
    return False


def compute_answer_correctness(text: str, keywords: list[str]) -> tuple[float, list[str], list[str]]:
    """关键词覆盖率（命中同义表述也算命中）。返回 (比例, 命中, 未命中)。"""
    if not keywords:
        return 1.0, [], []
    lowered = (text or "").lower()
    hit = [k for k in keywords if _keyword_hit(k, lowered)]
    missed = [k for k in keywords if not _keyword_hit(k, lowered)]
    return len(hit) / len(keywords), hit, missed


def compute_tool_accuracy(used: list[str], required: list[str]) -> float:
    """需要的工具都用了才算 1.0；没要求则记 1.0（不惩罚）。"""
    if not required:
        return 1.0
    used_set = set(used)
    return sum(1 for r in required if r in used_set) / len(required)


def p95(values: list[float]) -> float:
    """P95：样本少时用 nearest-rank，避免插值给出不存在的时间。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, int(round(0.95 * (len(ordered) - 1))))
    return ordered[idx]


def aggregate(results: list[CaseResult]) -> dict[str, Any]:
    """汇总成总指标 + 分类别指标 + 分节点诊断。"""
    if not results:
        return {"count": 0}

    done = [r for r in results if r.status == "completed"]
    durations = [r.duration_ms / 1000.0 for r in results if r.duration_ms > 0]
    tokens = [r.tokens for r in results if r.tokens > 0]

    passed = [r for r in results if r.task_success]

    overall = {
        "count": len(results),
        "completed": len(done),
        # 成功率必须看 task_success，而不是「跑完了没有」。
        # 旧口径把「跑完但 0 证据 / 无冲突 / 不诚实」也算成功：
        # 实测一轮 10 题里 4 题不合格，汇总却写着「成功率 100%」。
        "task_success_rate": round(len(passed) / len(results), 4),
        "pass_count": len(passed),
        "citation_accuracy": round(
            statistics.mean([r.citation_accuracy for r in results]), 4
        ),
        "answer_correctness": round(
            statistics.mean([r.answer_correctness for r in results]), 4
        ),
        "tool_selection_accuracy": round(
            statistics.mean([r.tool_selection_accuracy for r in results]), 4
        ),
        "p95_latency_seconds": round(p95(durations), 1),
        "mean_latency_seconds": round(statistics.mean(durations), 1) if durations else 0.0,
        "mean_tokens": round(statistics.mean(tokens)) if tokens else 0,
        "total_tokens": sum(tokens),
        "table_rate": round(sum(1 for r in results if r.has_table) / len(results), 4),
        "chart_rate": round(sum(1 for r in results if r.has_chart) / len(results), 4),
        # 期望图表形态的用例数：chart_rate 只有在这个数 > 0 时才有解释力
        "chart_expected": sum(1 for r in results if r.expected_form == "chart"),
        "chart_missing_when_expected": sum(
            1 for r in results if r.expected_form == "chart" and not r.has_chart
        ),
    }

    # 按类别
    by_category: dict[str, Any] = {}
    categories = sorted({r.category for r in results})
    for cat in categories:
        rows = [r for r in results if r.category == cat]
        by_category[cat] = {
            "count": len(rows),
            "task_success_rate": round(sum(1 for r in rows if r.task_success) / len(rows), 4),
            "citation_accuracy": round(
                statistics.mean([r.citation_accuracy for r in rows]), 4
            ),
            "answer_correctness": round(
                statistics.mean([r.answer_correctness for r in rows]), 4
            ),
            "mean_latency_seconds": round(
                statistics.mean([r.duration_ms / 1000.0 for r in rows]), 1
            ),
            "mean_sources": round(statistics.mean([r.source_count for r in rows]), 1),
            "failed_ids": [r.case_id for r in rows if not r.task_success],
            "low_citation_ids": [
                r.case_id for r in rows if r.citation_accuracy < 0.8
            ],
            "low_correctness_ids": [
                r.case_id for r in rows if r.answer_correctness < 0.5
            ],
        }

    return {"overall": overall, "by_category": by_category}


def diagnose(aggregate_result: dict[str, Any]) -> list[str]:
    """把「哪一类题、哪个环节掉的」翻译成人话。"""
    hints: list[str] = []
    by_cat = aggregate_result.get("by_category", {})
    overall = aggregate_result.get("overall", {})

    for cat, stats in by_cat.items():
        if stats["task_success_rate"] < 1.0:
            hints.append(
                f"【{cat}】成功率 {stats['task_success_rate']:.0%}，"
                f"失败用例：{', '.join(stats['failed_ids'])}"
            )
        if stats["citation_accuracy"] < 0.8:
            hints.append(
                f"【{cat}】引用准确率仅 {stats['citation_accuracy']:.0%}，"
                f"低分用例：{', '.join(stats['low_citation_ids'][:5])}"
            )
        if stats["answer_correctness"] < 0.5:
            hints.append(
                f"【{cat}】答案要点覆盖率仅 {stats['answer_correctness']:.0%}，"
                f"可能是检索没抓到关键信息：{', '.join(stats['low_correctness_ids'][:5])}"
            )

    # 只有「有用例期望图表」时，chart_rate 才是有效信号。
    #
    # 反例（每轮评测都会出现）：评测走 skip_clarify，output_form 默认 table，
    # 于是 chart_rate 恒为 0 —— 这不是缺陷，却被诊断成
    # 「图表产出率极低，检查 output_form=chart 的下游传递」，连续误导排查方向。
    if overall.get("chart_missing_when_expected", 0) > 0:
        hints.append("【全局】有用例期望图表但未产出，检查 output_form=chart 的下游传递")
    if overall.get("table_rate", 0) < 0.8:
        hints.append("【全局】表格产出率偏低，Comparison 章节可能没稳定出表")

    return hints
