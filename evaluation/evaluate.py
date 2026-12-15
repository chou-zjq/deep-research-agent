"""评测执行器（L10）。

一条命令跑完整个 dataset：

    python -m evaluation.evaluate --limit 5              # 先跑 5 题冒烟
    python -m evaluation.evaluate                        # 跑全部
    python -m evaluation.evaluate --category comparison  # 只跑某类
    python -m evaluation.evaluate --no-llm-check         # 跳过模型连通自检

产物（文件名带模型标识，保证可比性 —— §4.9.4）：
    results/<model>_<timestamp>.json     原始逐题结果
    results/<model>_<timestamp>.md       人读报告

设计取舍：
- 走真实 HTTP（不 in-process），这样评测覆盖的是「用户实际用的那条链路」
- 每题跳过澄清（评测要的是可复现，不是交互体验）
- 单题失败不中断整批（记 status=failed 继续跑）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

# 允许直接 `python evaluation/evaluate.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(_ROOT / "backend"))

from evaluation.metrics import (  # noqa: E402
    CaseResult,
    aggregate,
    compute_answer_correctness,
    compute_citation_accuracy,
    compute_tool_accuracy,
    diagnose,
)

EVAL_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_DIR / "results"
DATASET = EVAL_DIR / "dataset.json"

# 单题超时：研究型问题本身要跑几分钟
CASE_TIMEOUT_SECONDS = 900


async def run_case(
    client: httpx.AsyncClient,
    case: dict[str, Any],
) -> CaseResult:
    """跑单题并计算指标。异常一律记为该题失败，不抛出。"""
    result = CaseResult(
        case_id=case["id"],
        category=case["category"],
        question=case["question"],
        tools_required=list(case.get("requires_tool") or []),
        # 评测强制 skip_clarify，产出形态取默认值 table；数据集可用
        # expected_form 显式要求 chart，否则 chart_rate 不参与诊断。
        expected_form=str(case.get("expected_form") or "table"),
    )

    started = time.monotonic()
    try:
        r = await client.post(
            "/runs",
            json={"question": case["question"], "skip_clarify": True},
            timeout=60.0,
        )
        if r.status_code != 201:
            result.status = "failed"
            result.error = f"创建失败 {r.status_code}: {r.text[:200]}"
            return result

        run_id = r.json()["id"]
        result.run_id = run_id

        # 轮询到终态
        deadline = time.monotonic() + CASE_TIMEOUT_SECONDS
        final: dict[str, Any] = {}
        while time.monotonic() < deadline:
            d = (await client.get(f"/runs/{run_id}", timeout=30.0)).json()
            if d["status"] in {"completed", "failed", "paused", "cancelled"}:
                final = d
                break
            await asyncio.sleep(3.0)

        if not final:
            result.status = "timeout"
            result.error = f"超过 {CASE_TIMEOUT_SECONDS}s 未完成"
            result.duration_ms = int((time.monotonic() - started) * 1000)
            return result

        result.status = final["status"]
        result.duration_ms = final.get("duration_ms") or int(
            (time.monotonic() - started) * 1000
        )
        result.tokens = final.get("total_tokens") or 0
        result.error = final.get("error")

        if result.status != "completed":
            return result

        # --- 取产物 ---
        report = (await client.get(f"/runs/{run_id}/report", timeout=30.0)).json()
        sources = (await client.get(f"/runs/{run_id}/sources", timeout=30.0)).json()
        events = (
            await client.get(f"/runs/{run_id}/events/history", timeout=30.0)
        ).json()

        known_ids = {s["id"] for s in sources.get("sources", [])}
        result.source_count = len(known_ids)

        # 引用准确率
        citation_ids: list[str] = []
        for b in report.get("blocks", []):
            citation_ids.extend(b.get("source_refs") or [])
            if b.get("type") == "citation_group":
                citation_ids.extend(b.get("source_ids") or [])
        acc, total, valid = compute_citation_accuracy(citation_ids, known_ids)
        result.citation_accuracy = acc
        result.citation_total = total
        result.citation_valid = valid

        # 答案要点覆盖
        text = report.get("markdown") or ""
        corr, hit, missed = compute_answer_correctness(
            text, case.get("expected_keywords") or []
        )
        result.answer_correctness = corr
        result.keywords_hit = hit
        result.keywords_missed = missed

        # 工具选择
        tools = [
            e["payload"].get("tool")
            for e in events.get("events", [])
            if e["type"] == "tool_call"
        ]
        result.tools_used = sorted({t for t in tools if t})
        result.tool_selection_accuracy = compute_tool_accuracy(
            result.tools_used, result.tools_required
        )

        # 结构
        kinds = [b.get("type") for b in report.get("blocks", [])]
        result.has_table = "table" in kinds
        result.has_chart = "chart" in kinds

        # 冲突 / 验证轮数
        verifications = [e for e in events.get("events", []) if e["type"] == "verification"]
        result.verification_rounds = len(verifications)
        result.conflicts_reported = sum(
            len((e["payload"] or {}).get("conflicts") or []) for e in verifications
        )

        # Task Success：完成 + 章节齐全 + 有来源
        headings = [b.get("text", "") for b in report.get("blocks", []) if b.get("type") == "heading"]
        required_sections = [
            "Executive Summary",
            "Research Method",
            "Main Findings",
            "Comparison",
            "Conclusion",
            "Sources",
        ]
        has_sections = all(
            any(sec.lower() in h.lower() for h in headings) for sec in required_sections
        )
        result.task_success = bool(has_sections and result.source_count > 0)

        # 题型专项：预期冲突 / 预期证据不足
        if case.get("expect_conflict") and result.conflicts_reported == 0:
            result.task_success = False
        if case.get("expect_insufficient"):
            # 诚实说明「证据不足」也算成功
            honest = any(
                kw in text for kw in ("证据不足", "无法确认", "未找到", "无法回答", "没有找到")
            )
            result.task_success = result.task_success and honest

    except Exception as exc:  # noqa: BLE001
        result.status = "failed"
        result.error = f"{type(exc).__name__}: {exc}"
        result.duration_ms = int((time.monotonic() - started) * 1000)

    return result


async def check_llm(client: httpx.AsyncClient) -> dict[str, Any]:
    r = await client.post("/settings/models/test", json={}, timeout=60.0)
    return r.json()


async def main() -> int:
    parser = argparse.ArgumentParser(description="Deep Research Agent 评测")
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--dataset", default=str(DATASET))
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题（冒烟）")
    parser.add_argument("--category", default="", help="只跑某一类")
    parser.add_argument("--concurrency", type=int, default=1, help="并发数（默认串行，避免限流）")
    parser.add_argument("--no-llm-check", action="store_true", help="跳过模型连通自检")
    args = parser.parse_args()

    dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    cases = dataset["cases"]
    if args.category:
        cases = [c for c in cases if c["category"] == args.category]
    if args.limit:
        cases = cases[: args.limit]

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    async with httpx.AsyncClient(base_url=args.base, timeout=60.0) as client:
        # 0) 自检
        model_info: dict[str, Any] = {}
        if not args.no_llm_check:
            try:
                ping = await check_llm(client)
                print(f"模型自检：ok={ping.get('ok')} latency={ping.get('latency_ms')}ms "
                      f"model={ping.get('model_echo')}")
                if not ping.get("ok"):
                    print(f"❌ 模型不可用：{ping.get('error')}")
                    return 2
            except Exception as exc:  # noqa: BLE001
                print(f"❌ 自检失败：{exc}")
                return 2

        # 记录本次评测所用模型（评测可比性的前提）
        try:
            models = (await client.get("/settings/models")).json()
            primary = next((m for m in models if m.get("is_default")), models[0])
            model_info = {
                "provider": primary["provider"],
                "model": primary["model"],
                "temperature": primary["temperature"],
                "max_tokens": primary["max_tokens"],
                "flags": primary["flags"],
            }
        except Exception:  # noqa: BLE001
            model_info = {"provider": "unknown", "model": "unknown"}

        model_tag = f"{model_info['provider']}-{model_info['model']}".replace("/", "-")
        print(f"评测模型：{model_tag}")
        print(f"题目数量：{len(cases)}")
        print("=" * 70)

        # 1) 跑批
        results: list[CaseResult] = []
        started = time.monotonic()
        sem = asyncio.Semaphore(max(1, args.concurrency))

        async def worker(idx: int, case: dict[str, Any]) -> CaseResult:
            async with sem:
                t0 = time.monotonic()
                res = await run_case(client, case)
                elapsed = time.monotonic() - t0
                mark = "✓" if res.task_success else ("✗" if res.status == "completed" else "!")
                print(
                    f"[{idx:2d}/{len(cases)}] {mark} {res.case_id:<8} {res.category:<14} "
                    f"{elapsed:6.1f}s src={res.source_count:<3} "
                    f"cite={res.citation_accuracy:.2f} corr={res.answer_correctness:.2f}"
                    + (f" err={res.error[:60]}" if res.error else "")
                )
                return res

        # gather 保留输入顺序，Semaphore 控制实际并发；
        # 之前这里误写成顺序 await，--concurrency 实际失效。
        results = await asyncio.gather(
            *(worker(i, case) for i, case in enumerate(cases, 1))
        )

        wall = time.monotonic() - started

        # 2) 汇总
        agg = aggregate(results)
        agg["overall"]["wall_clock_seconds"] = round(wall, 1)
        agg["model"] = model_info
        agg["hints"] = diagnose(agg)

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        json_path = RESULTS_DIR / f"{model_tag}_{stamp}.json"
        md_path = RESULTS_DIR / f"{model_tag}_{stamp}.md"

        payload = {
            "model": model_info,
            "started_at": stamp,
            "dataset": str(DATASET),
            "case_count": len(cases),
            "summary": agg,
            "cases": [r.as_dict() for r in results],
        }
        json_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        md = render_markdown(payload)
        md_path.write_text(md, encoding="utf-8")

        print("=" * 70)
        print(md)
        print("=" * 70)
        print(f"JSON: {json_path}")
        print(f"MD  : {md_path}")

        return 0


def render_markdown(payload: dict[str, Any]) -> str:
    agg = payload["summary"]
    overall = agg["overall"]
    model = payload["model"]

    lines = [
        "# Deep Research Agent 评测报告",
        "",
        f"- 时间：{payload['started_at']}",
        f"- 模型：`{model.get('provider')}/{model.get('model')}` "
        f"(temp={model.get('temperature')}, max_tokens={model.get('max_tokens')})",
        f"- 题量：{payload['case_count']}",
        "",
        "## 总体指标",
        "",
        "| 指标 | 数值 |",
        "| --- | --- |",
        f"| Task Success Rate | {overall['task_success_rate']:.1%} "
        f"（通过 {overall.get('pass_count', 0)}/{overall['count']}，"
        f"跑完 {overall['completed']}） |",
        f"| Citation Accuracy | {overall['citation_accuracy']:.1%} |",
        f"| Answer Correctness | {overall['answer_correctness']:.1%} |",
        f"| Tool Selection Accuracy | {overall['tool_selection_accuracy']:.1%} |",
        f"| P95 Latency | {overall['p95_latency_seconds']}s |",
        f"| Mean Latency | {overall['mean_latency_seconds']}s |",
        f"| Mean Tokens | {overall['mean_tokens']} |",
        f"| Total Tokens | {overall['total_tokens']} |",
        f"| 表格产出率 | {overall['table_rate']:.1%} |",
        f"| 图表产出率 | {overall['chart_rate']:.1%} |",
        "",
        "## 分类指标",
        "",
        "| 类别 | 题数 | 成功率 | 引用准确 | 要点覆盖 | 平均耗时 | 平均来源 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]

    for cat, s in agg["by_category"].items():
        lines.append(
            f"| {cat} | {s['count']} | {s['task_success_rate']:.0%} | "
            f"{s['citation_accuracy']:.0%} | {s['answer_correctness']:.0%} | "
            f"{s['mean_latency_seconds']}s | {s['mean_sources']} |"
        )

    if agg.get("hints"):
        lines += ["", "## 诊断", ""]
        for h in agg["hints"]:
            lines.append(f"- {h}")

    # 失败清单
    failed = [c for c in payload["cases"] if not c["task_success"]]
    if failed:
        lines += ["", "## 未通过用例", "", "| ID | 类别 | 状态 | 引用 | 覆盖 | 原因 |", "| --- | --- | --- | --- | --- | --- |"]
        for c in failed:
            lines.append(
                f"| {c['case_id']} | {c['category']} | {c['status']} | "
                f"{c['citation_accuracy']:.2f} | {c['answer_correctness']:.2f} | "
                f"{(c.get('error') or '')[:60]} |"
            )

    lines += [
        "",
        "---",
        "",
        "指标口径：Citation Accuracy = 有效引用/总引用；"
        "Answer Correctness = expected_keywords 命中率；"
        "P95 用 nearest-rank（样本少时不插值）。",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
