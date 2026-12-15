"""跑一个新 run 并等它完成，用于 L9 的 UI 验证。

用法：python -m tests.run_one "问题" [--skip-clarify]
"""

from __future__ import annotations

import asyncio
import sys
import time

import httpx


async def main() -> int:
    question = sys.argv[1] if len(sys.argv) > 1 else "比较 LangGraph 与 CrewAI 的架构差异"
    skip = "--skip-clarify" in sys.argv
    base = "http://127.0.0.1:8000"

    async with httpx.AsyncClient(base_url=base, timeout=30.0) as c:
        r = await c.post("/runs", json={"question": question, "skip_clarify": skip})
        if r.status_code != 201:
            print(f"创建失败 {r.status_code}: {r.text}")
            return 1
        run = r.json()
        run_id = run["id"]
        print(f"run_id = {run_id}")

        # 若在澄清态，直接用默认值提交（模拟「按推荐开始」）
        deadline = time.monotonic() + 900
        answered = False
        while time.monotonic() < deadline:
            d = (await c.get(f"/runs/{run_id}")).json()
            st = d["status"]

            if st == "clarifying" and not answered:
                clar = d.get("clarification")
                if clar:
                    qs = clar["payload"]["questions"]
                    answers = {q["id"]: q["default"] for q in qs if q["default"]}
                    await c.post(
                        f"/runs/{run_id}/clarifications",
                        json={"answers": answers, "client_msg_id": "auto_1"},
                    )
                    print(f"已提交澄清默认值（{len(qs)} 题）")
                    answered = True

            if st in {"completed", "failed", "paused", "cancelled"}:
                print(f"status  = {st}")
                print(f"tokens  = {d['total_tokens']}")
                print(f"用例    = {d['evidence_count']} 条证据")
                if st == "completed":
                    rep = (await c.get(f"/runs/{run_id}/report")).json()
                    refs_total = 0
                    for b in rep["blocks"]:
                        refs_total += len(b.get("source_refs") or [])
                    kinds: dict[str, int] = {}
                    for b in rep["blocks"]:
                        kinds[b["type"]] = kinds.get(b["type"], 0) + 1
                    print(f"报告    = v{rep['version']} {kinds}")
                    print(f"source_refs 总数 = {refs_total}")
                    print(f"RUN_ID={run_id}")
                    return 0 if refs_total > 0 else 2
                print(f"RUN_ID={run_id}")
                return 1
            await asyncio.sleep(3.0)

        print("超时")
        return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
