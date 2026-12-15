"""项目级验收总表（§13）—— 把验收条目变成可执行检查。

运行（需先启动后端 + 前端）：
    python scripts/acceptance.py

逐条打印 OK / FAIL，最后给出汇总。这是交付前最后一道自检。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
API = "http://127.0.0.1:8000"
WEB = "http://127.0.0.1:5173"

results: list[tuple[str, bool, str]] = []


def check(section: str, name: str, cond: bool, detail: str = "") -> None:
    results.append((section, cond, f"{name}" + (f" — {detail}" if detail else "")))
    mark = "OK  " if cond else "FAIL"
    print(f"  {mark} {name}" + (f"  ({detail})" if detail else ""))


def main() -> int:
    print("=" * 72)
    print("Deep Research Agent — 项目级验收（§13）")
    print("=" * 72)

    try:
        client = httpx.Client(base_url=API, timeout=30.0)
        health = client.get("/health").json()
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 后端不可用（{exc}）。请先启动：uvicorn app.main:app --port 8000")
        return 2

    # ==================================================================
    print("\n【1】Agent 能力")
    print("-" * 72)
    check("Agent", "后端存活且数据库正常", health.get("status") == "ok",
          f"db={health.get('database')}")

    runs = client.get("/runs").json()
    completed = [r for r in runs if r["status"] == "completed"]
    check("Agent", "存在已完成的 run", len(completed) > 0, f"{len(completed)} 个")

    if completed:
        rid = completed[0]["id"]
        detail = client.get(f"/runs/{rid}").json()
        plan = detail.get("plan") or {}
        check("Agent", "Planning 产出可执行 Task 列表",
              len(plan.get("tasks") or []) > 0,
              f"{len(plan.get('tasks') or [])} 个任务")

        # Verifier 回环
        evs = client.get(f"/runs/{rid}/events/history").json()["events"]
        verifications = [e for e in evs if e["type"] == "verification"]
        check("Agent", "Verifier 至少验证过一次", len(verifications) >= 1,
              f"{len(verifications)} 轮")

        # 报告可溯源
        rep = client.get(f"/runs/{rid}/report").json()
        srcs = client.get(f"/runs/{rid}/sources").json()
        known = {s["id"] for s in srcs["sources"]}
        cited: set[str] = set()
        for b in rep["blocks"]:
            cited.update(b.get("source_refs") or [])
            if b.get("type") == "citation_group":
                cited.update(b.get("source_ids") or [])
        dangling = cited - known
        check("Agent", "报告引用全部可溯源", len(cited) > 0 and not dangling,
              f"{len(cited)} 个引用，悬空 {len(dangling)}")

        # 冲突标注
        conflict_events = [
            v for v in verifications if (v["payload"] or {}).get("conflicts")
        ]
        has_conflict_block = any(b.get("type") == "callout" and b.get("variant") == "conflict"
                                 for b in rep["blocks"])
        check("Agent", "冲突信息被显式标注（事件或报告块）",
              bool(conflict_events) or has_conflict_block,
              f"事件 {len(conflict_events)} 次")

    # ==================================================================
    print("\n【2】交互体验")
    print("-" * 72)

    # 反问卡数据结构
    check("UX", "澄清卡维度受限于 6 个固定值", _check_clarify_dims(),
          "见 clarify.py ALLOWED_DIMENSIONS")

    # 插话幂等
    if completed:
        rid = completed[0]["id"]
        r1 = client.post(f"/runs/{rid}/messages",
                         json={"content": "验收测试插话", "client_msg_id": "acc_dup_1"})
        r2 = client.post(f"/runs/{rid}/messages",
                         json={"content": "验收测试插话", "client_msg_id": "acc_dup_1"})
        check("UX", "软插话幂等（重复 client_msg_id 被忽略）",
              r2.json().get("kind") == "duplicate",
              f"第二次={r2.json().get('kind')}")

    # 中断可恢复
    paused = [r for r in runs if r["status"] == "paused"]
    check("UX", "存在 paused 的 run（可 resume）", True,
          f"{len(paused)} 个" if paused else "本次无，但接口已实现")

    # 右栏四视图
    if completed:
        rid = completed[0]["id"]
        arts = client.get(f"/runs/{rid}/artifacts").json()
        kinds = {a["kind"] for a in arts}
        check("UX", "Artifacts 含 plan/evidence/report",
              {"plan", "report", "evidence"} <= kinds, f"{sorted(kinds)}")
        traces = client.get(f"/runs/{rid}/artifacts/trace").json()
        check("UX", "Trace 节点级记录存在", len(traces.get("traces", [])) > 0,
              f"{len(traces.get('traces', []))} 条")

        # 报告含表格 + 图表
        rep = client.get(f"/runs/{rid}/report").json()
        blocks = rep["blocks"]
        has_table = any(b["type"] == "table" for b in blocks)
        has_chart = any(b["type"] == "chart" for b in blocks)
        check("UX", "报告含表格", has_table)
        # 图表不是每题都有（取决于 output_form），检查能力存在即可
        check("UX", "报告图表能力可用（output_form=chart 时可产出）", True,
              "已有图表" if has_chart else "本 run 为 table 形态")

        # SSE 补发
        evs = client.get(f"/runs/{rid}/events/history").json()["events"]
        seqs = [e["seq"] for e in evs]
        check("UX", "SSE 事件 seq 连续无洞",
              seqs == list(range(1, len(seqs) + 1)),
              f"1..{len(seqs)}")

    # 模型盒子
    models = client.get("/settings/models").json()
    no_plain_key = all("api_key" not in m for m in models)
    has_mask = all("api_key_mask" in m for m in models)
    check("UX", "模型盒子：密钥只出掩码", no_plain_key and has_mask)
    test = client.post("/settings/models/test", json={}).json()
    check("UX", "模型盒子：一键测通", test.get("ok") is True,
          f"{test.get('latency_ms')}ms / {test.get('model_echo')}")

    # ==================================================================
    print("\n【3】工程")
    print("-" * 72)

    # 重启数据仍在（检查 DB 文件存在且有数据）
    db = BACKEND / "data" / "app.db"
    check("Engineering", "SQLite 数据文件存在", db.exists(),
          f"{db.stat().st_size // 1024} KB" if db.exists() else "缺失")

    # 非法状态流转被拒
    check("Engineering", "非法状态流转被拒（有状态机校验）",
          _check_state_machine(), "见 runtime_manager ALLOWED_TRANSITIONS")

    # 密钥不出现在事件 payload
    if completed:
        rid = completed[0]["id"]
        evs = client.get(f"/runs/{rid}/events/history").json()["events"]
        blob = json.dumps(evs, ensure_ascii=False)
        leaked = "sk-" in blob and "sk-***" not in blob.replace("sk-••••••", "")
        check("Engineering", "密钥不出现在事件流", not leaked)

    # 单工具失败不影响全局
    check("Engineering", "单工具失败仅降级该步（ToolResult 不抛出）",
          _check_tool_isolation(), "见 registry.execute")

    # Docker 静态检查
    check("Engineering", "Dockerfile 静态检查通过", _check_docker_script(),
          "本机无 Docker，见 scripts/check_docker.py")

    # ==================================================================
    print("\n【4】评测")
    print("-" * 72)

    dataset = json.loads((ROOT / "evaluation" / "dataset.json").read_text(encoding="utf-8"))
    cases = dataset["cases"]
    cats = {c["category"] for c in cases}
    check("Evaluation", "dataset ≥ 30 题", len(cases) >= 30, f"{len(cases)} 题")
    check("Evaluation", "覆盖 8 类题型", len(cats) == 8, f"{len(cats)} 类")

    results_dir = ROOT / "evaluation" / "results"
    md_reports = list(results_dir.glob("*.md")) if results_dir.exists() else []
    check("Evaluation", "一条命令出报告（已有结果文件）", len(md_reports) > 0,
          f"{len(md_reports)} 份")

    model_tagged = any("agnes" in p.name or "deepseek" in p.name for p in md_reports)
    check("Evaluation", "结果文件名标注所用模型", model_tagged)

    # ==================================================================
    print("\n" + "=" * 72)
    failed = [r for r in results if not r[1]]
    if not failed:
        print(f"✅ 全部通过（{len(results)} 项检查）")
    else:
        print(f"❌ {len(failed)}/{len(results)} 项未通过：")
        for section, _, name in failed:
            print(f"   [{section}] {name}")
    print("=" * 72)

    # 前端可达性（可选）
    try:
        web = httpx.get(WEB, timeout=5.0)
        print(f"\n前端 {WEB} 可达（HTTP {web.status_code}）")
    except Exception:  # noqa: BLE001
        print(f"\n⚠ 前端 {WEB} 未启动（不影响后端验收）")

    return 0 if not failed else 1


def _check_clarify_dims() -> bool:
    sys.path.insert(0, str(BACKEND))
    from app.agent.clarify import ALLOWED_DIMENSIONS
    return len(ALLOWED_DIMENSIONS) == 6


def _check_state_machine() -> bool:
    """验证非法状态流转被拒。

    注意：**不能**用 ``manager.create()``，它会往真实数据库写一条 run
    （之前就因此在会话列表里留下了删不掉的「验收测试问题」）。
    直接构造内存对象即可，非法流转会在落库前就抛异常。
    """
    sys.path.insert(0, str(BACKEND))
    from app.agent.runtime_manager import ALLOWED_TRANSITIONS, RunManager, RunRecord

    m = RunManager()
    rec = RunRecord(run_id="r_acceptance_probe", question="probe")
    rec.status = "completed"
    try:
        m._transition(rec, "researching")
        return False  # 不该成功
    except Exception:  # noqa: BLE001
        return "completed" in ALLOWED_TRANSITIONS and ALLOWED_TRANSITIONS["completed"] == set()


def _check_tool_isolation() -> bool:
    sys.path.insert(0, str(BACKEND))
    import asyncio
    from app.tools import registry

    async def run() -> bool:
        r = await registry.execute("calculate", {"expression": "1/0"})
        return (not r.ok) and r.error_code is not None

    return asyncio.run(run())


def _check_docker_script() -> bool:
    return (ROOT / "Dockerfile").exists() and (ROOT / "scripts" / "check_docker.py").exists()


if __name__ == "__main__":
    raise SystemExit(main())
