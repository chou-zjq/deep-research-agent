"""L8 端到端冒烟：真实 HTTP + 真实 LLM，走完澄清→研究→报告→导出。

运行前先启动后端：
    uvicorn app.main:app --port 8023
然后：
    python -m tests.smoke_api http://127.0.0.1:8023
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import Any

import httpx


async def wait_for(
    client: httpx.AsyncClient, run_id: str, *, statuses: set[str], timeout: float = 60.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = await client.get(f"/runs/{run_id}")
        data = r.json()
        if data["status"] in statuses:
            return data
        await asyncio.sleep(1.0)
    raise TimeoutError(f"等待状态 {statuses} 超时，当前 {data['status']}")


async def main(base: str) -> int:
    ok = True
    async with httpx.AsyncClient(base_url=base, timeout=30.0) as c:
        print("=" * 66)
        print("1) /health")
        print("=" * 66)
        h = (await c.get("/health")).json()
        print(f"  {h}")
        if h["status"] != "ok":
            ok = False

        print("\n" + "=" * 66)
        print("2) 创建 run（不跳过澄清）")
        print("=" * 66)
        r = await c.post(
            "/runs",
            json={"question": "比较 LangGraph 与 CrewAI 在架构与适用场景上的差异", "skip_clarify": False},
        )
        run = r.json()
        run_id = run["id"]
        print(f"  run_id={run_id} status={run['status']}")
        print(f"  model={run['model']['provider']}/{run['model']['model']}")

        print("\n" + "=" * 66)
        print("3) 等澄清卡")
        print("=" * 66)
        detail = await wait_for(c, run_id, statuses={"clarifying"})
        clar = detail.get("clarification")
        if not clar:
            print("  ❌ 澄清卡未落库")
            ok = False
        else:
            qs = clar["payload"]["questions"]
            print(f"  问题数：{len(qs)}")
            for q in qs:
                opts = " / ".join(
                    f"{o['label']}{'★' if o['recommended'] else ''}" for o in q["options"]
                )
                print(f"    · {q['id']:<16} {q['title']:<10} [{q['type']}] {opts}")
                print(f"      默认={q['default']}")

            print("\n  模拟「按推荐开始」（0 打字）：直接用每题 default")
            answers = {q["id"]: q["default"] for q in qs if q["default"]}
            r2 = await c.post(
                f"/runs/{run_id}/clarifications",
                json={"answers": answers, "client_msg_id": "clar_smoke_1"},
            )
            print(f"  提交结果：{r2.json()}")
            if not r2.json().get("accepted"):
                ok = False

        print("\n" + "=" * 66)
        print("4) 等研究完成（最长 8 分钟）")
        print("=" * 66)
        final = await wait_for(
            c, run_id, statuses={"completed", "failed", "paused"}, timeout=900
        )
        print(f"  status={final['status']} evidence={final['evidence_count']} "
              f"tokens={final['total_tokens']}")
        if final["status"] != "completed":
            print(f"  ❌ 未完成：{final.get('error')}")
            ok = False

        print("\n" + "=" * 66)
        print("5) 取报告")
        print("=" * 66)
        rep = await c.get(f"/runs/{run_id}/report")
        if rep.status_code != 200:
            print(f"  ❌ 报告 {rep.status_code}")
            ok = False
        else:
            data = rep.json()
            blocks = data["blocks"]
            kinds: dict[str, int] = {}
            for b in blocks:
                kinds[b["type"]] = kinds.get(b["type"], 0) + 1
            print(f"  v{data['version']} 《{data['title']}》")
            print(f"  块统计：{kinds}")
            print(f"  Markdown 长度：{len(data['markdown'])}")
            if kinds.get("table", 0) < 1:
                print("  ❌ 缺少表格")
                ok = False
            else:
                print("  ✅ 含表格")

        print("\n" + "=" * 66)
        print("6) Artifacts / Sources / Memory / Trace")
        print("=" * 66)
        arts = (await c.get(f"/runs/{run_id}/artifacts")).json()
        print(f"  artifacts: {[(a['kind'], a['version']) for a in arts]}")
        srcs = (await c.get(f"/runs/{run_id}/sources")).json()
        print(f"  sources: {srcs['count']} 条")
        mem = (await c.get(f"/runs/{run_id}/memory")).json()
        print(f"  memory: {mem['count']} 条 → {[i['kind'] for i in mem['items']]}")
        trace = (await c.get(f"/runs/{run_id}/artifacts/trace")).json()
        print(f"  traces: {len(trace.get('traces', []))} 条")

        print("\n" + "=" * 66)
        print("7) 导出 Markdown / JSON")
        print("=" * 66)
        md = await c.get(f"/runs/{run_id}/export?fmt=markdown")
        js = await c.get(f"/runs/{run_id}/export?fmt=json")
        print(f"  markdown {md.status_code} {len(md.content)} bytes")
        print(f"  json     {js.status_code} {len(js.content)} bytes")
        if md.status_code != 200 or js.status_code != 200:
            ok = False

        print("\n" + "=" * 66)
        print("8) 模型盒子：掩码 + 连通测试")
        print("=" * 66)
        models = (await c.get("/settings/models")).json()
        for m in models:
            print(f"  {m['id']}: {m['provider']}/{m['model']} key={m['api_key_mask']} "
                  f"default={m['is_default']}")
            if "api_key" in m:
                print("  ❌ 明文 key 泄漏！")
                ok = False
        test = (await c.post("/settings/models/test", json={})).json()
        print(f"  连通测试：ok={test['ok']} latency={test['latency_ms']}ms "
              f"echo={test['model_echo']}")

        print("\n" + "=" * 66)
        print("✅ 全部通过" if ok else "❌ 有失败项")
        print("=" * 66)
        return 0 if ok else 1


if __name__ == "__main__":
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8023"
    raise SystemExit(asyncio.run(main(base_url)))
