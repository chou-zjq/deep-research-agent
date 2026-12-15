"""多轮全量评测（可断点续跑）。

为什么需要它：48 题 × 单题约 200s ≈ 2.7 小时/轮，5 轮是 13 小时以上。
这么长的任务必须能断点续跑 —— 否则中途任何一次中断（会话超时、机器休眠、
后端重启）都要从第 1 题重来，实际永远跑不完。

设计：
- **逐题落盘**：每题跑完立刻 append 到 `results/<tag>_r<N>.jsonl`，
  而不是等整轮结束才写。进程被杀最多丢当前这一题。
- **自动续跑**：启动时读该轮 jsonl，已完成的 case_id 直接跳过。
- **每轮独立**：5 轮各自是干净的 48 题（不共享 run），
  这样才能算出「轮间方差」，而不是 5 次跑同一批 run。
- **轮间汇总**：最后输出每轮指标 + 跨轮 mean/std。

用法：
    python -m evaluation.run_rounds --rounds 5            # 跑 5 轮（自动续跑）
    python -m evaluation.run_rounds --rounds 5 --fresh    # 忽略已有进度重跑
    python -m evaluation.run_rounds --rounds 1 --limit 5  # 冒烟
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

_ROOT = Path(__file__).resolve().parent.parent
for p in (_ROOT, _ROOT / "backend"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from evaluation.evaluate import check_llm, render_markdown, run_case  # noqa: E402
from evaluation.metrics import CaseResult, aggregate, diagnose  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_DIR / "results"
DATASET = EVAL_DIR / "dataset.json"

#: 指标名 -> aggregate() 里 overall 的字段名
_METRICS = {
    "task_success_rate": "成功率",
    "citation_accuracy": "引用准确率",
    "answer_correctness": "要点覆盖",
    "tool_selection_accuracy": "工具选择",
    "p95_latency_seconds": "P95 延迟(s)",
    "mean_latency_seconds": "平均延迟(s)",
    "mean_tokens": "平均 token",
}


def _to_result(d: dict[str, Any]) -> CaseResult:
    """从 jsonl 里的一行还原 CaseResult。"""
    r = CaseResult(case_id=d["case_id"], category=d["category"], question=d["question"])
    for k in (
        "run_id", "status", "duration_ms", "tokens", "task_success",
        "citation_accuracy", "answer_correctness", "tool_selection_accuracy",
        "has_table", "has_chart", "source_count", "citation_total", "citation_valid",
        "keywords_hit", "keywords_missed", "tools_used", "tools_required",
        "conflicts_reported", "verification_rounds", "expected_form", "error",
    ):
        if k in d:
            setattr(r, k, d[k])
    return r


def _load_ckpt(path: Path) -> dict[str, dict[str, Any]]:
    """读 checkpoint（jsonl），返回 {case_id: record}。坏行直接跳过。"""
    out: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("case_id"):
            out[d["case_id"]] = d
    return out


def _append_ckpt(path: Path, result: CaseResult) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(result.as_dict(), ensure_ascii=False) + "\n")
        f.flush()


async def run_one_round(
    client: httpx.AsyncClient,
    cases: list[dict[str, Any]],
    *,
    round_idx: int,
    rounds: int,
    tag: str,
    fresh: bool,
) -> dict[str, Any]:
    ckpt_path = RESULTS_DIR / f"{tag}_r{round_idx}.jsonl"
    if fresh and ckpt_path.exists():
        ckpt_path.unlink()

    done = _load_ckpt(ckpt_path)
    todo = [c for c in cases if c["id"] not in done]

    print()
    print("=" * 74)
    print(f"第 {round_idx}/{rounds} 轮：共 {len(cases)} 题，"
          f"已完成 {len(done)} 题，本次需跑 {len(todo)} 题")
    print(f"checkpoint: {ckpt_path.name}")
    print("=" * 74)

    started = time.monotonic()
    for i, case in enumerate(todo, 1):
        idx = len(done) + i
        t0 = time.monotonic()
        res = await run_case(client, case)
        elapsed = time.monotonic() - t0
        _append_ckpt(ckpt_path, res)

        mark = "✓" if res.task_success else ("✗" if res.status == "completed" else "!")
        spent = time.monotonic() - started
        remain = len(todo) - i
        eta = (spent / i) * remain if i else 0
        print(
            f"[{idx:2d}/{len(cases)}] {mark} {res.case_id:<8} {res.category:<14} "
            f"{elapsed:6.1f}s src={res.source_count:<3} "
            f"cite={res.citation_accuracy:.2f} corr={res.answer_correctness:.2f}"
            + (f" err={res.error[:50]}" if res.error else "")
            + f"  | 本轮剩余 {remain} 题 ETA {eta / 60:.0f}min",
            flush=True,
        )

    # 用 checkpoint 里的全量结果做汇总（按 dataset 顺序）
    all_done = _load_ckpt(ckpt_path)
    results = [_to_result(all_done[c["id"]]) for c in cases if c["id"] in all_done]

    agg = aggregate(results)
    agg["overall"]["wall_clock_seconds"] = round(time.monotonic() - started, 1)
    agg["hints"] = diagnose(agg)

    payload = {
        "round": round_idx,
        "started_at": datetime.now().strftime("%Y%m%d-%H%M%S"),
        "case_count": len(results),
        "summary": agg,
        "cases": [r.as_dict() for r in results],
    }
    (RESULTS_DIR / f"{tag}_r{round_idx}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (RESULTS_DIR / f"{tag}_r{round_idx}.md").write_text(
        render_markdown({**payload, "model": payload.get("model", {})}), encoding="utf-8"
    )

    o = agg["overall"]
    print(
        f"--- 第 {round_idx} 轮完成：成功 {o['completed']}/{o['count']} "
        f"({o['task_success_rate']:.1%})  cite={o['citation_accuracy']:.3f} "
        f"corr={o['answer_correctness']:.3f}  P95={o['p95_latency_seconds']}s"
    )
    return agg


def write_cross_round_summary(rounds_agg: list[dict[str, Any]], tag: str) -> Path:
    """跨轮汇总：均值 ± 标准差。5 次全量的意义就在这里。"""
    lines = [
        "# 多轮全量评测汇总",
        "",
        f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 轮数：{len(rounds_agg)}",
        f"- 每轮题量：{rounds_agg[0]['overall']['count'] if rounds_agg else 0}",
        "",
        "## 跨轮指标（mean ± std）",
        "",
        "| 指标 | 均值 | 标准差 | 各轮值 |",
        "| --- | --- | --- | --- |",
    ]
    for key, label in _METRICS.items():
        vals = [r["overall"].get(key, 0) for r in rounds_agg]
        if not vals:
            continue
        mean = statistics.mean(vals)
        std = statistics.pstdev(vals) if len(vals) > 1 else 0.0
        shown = ", ".join(f"{v:.3f}" if isinstance(v, float) else str(v) for v in vals)
        lines.append(f"| {label} | {mean:.3f} | {std:.3f} | {shown} |")

    # 分类稳定性：哪一类波动最大
    cats: dict[str, list[float]] = {}
    for r in rounds_agg:
        for cat, s in r.get("by_category", {}).items():
            cats.setdefault(cat, []).append(s["task_success_rate"])
    if cats:
        lines += [
            "",
            "## 分类成功率稳定性",
            "",
            "| 类别 | 均值 | 标准差 | 各轮 |",
            "| --- | --- | --- | --- |",
        ]
        for cat, vals in sorted(cats.items()):
            mean = statistics.mean(vals)
            std = statistics.pstdev(vals) if len(vals) > 1 else 0.0
            shown = ", ".join(f"{v:.0%}" for v in vals)
            lines.append(f"| {cat} | {mean:.0%} | {std:.3f} | {shown} |")

    lines += [
        "",
        "---",
        "",
        "标准差反映的是**同一模型、同一数据集的运行间波动**。",
        "若某类标准差很大，说明该类题的结果不稳定（依赖检索运气），"
        "比「均值低」更值得关注。",
    ]

    path = RESULTS_DIR / f"{tag}_summary.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


async def main() -> int:
    ap = argparse.ArgumentParser(description="多轮全量评测（可续跑）")
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--dataset", default=str(DATASET))
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--category", default="")
    ap.add_argument("--tag", default="")
    ap.add_argument("--fresh", action="store_true", help="忽略已有进度，重跑")
    ap.add_argument("--no-llm-check", action="store_true")
    args = ap.parse_args()

    dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    cases = dataset["cases"]
    if args.category:
        cases = [c for c in cases if c["category"] == args.category]
    if args.limit:
        cases = cases[: args.limit]

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    async with httpx.AsyncClient(base_url=args.base, timeout=60.0) as client:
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

        try:
            models = (await client.get("/settings/models")).json()
            primary = next((m for m in models if m.get("is_default")), models[0])
            tag = args.tag or (
                f"{primary['provider']}-{primary['model']}".replace("/", "-")
            )
        except Exception:  # noqa: BLE001
            tag = args.tag or "unknown"
        print(f"评测标签：{tag}")

        rounds_agg: list[dict[str, Any]] = []
        for i in range(1, args.rounds + 1):
            agg = await run_one_round(
                client, cases, round_idx=i, rounds=args.rounds,
                tag=tag, fresh=args.fresh,
            )
            rounds_agg.append(agg)

        summary = write_cross_round_summary(rounds_agg, tag)
        print()
        print("=" * 74)
        print(summary.read_text(encoding="utf-8"))
        print("=" * 74)
        print(f"汇总已写入：{summary}")
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
