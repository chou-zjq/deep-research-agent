"""L9 验收：SSE 事件流（补发 / 顺序 / 无重复）。

不依赖浏览器，直接用 httpx 消费 SSE。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time

import httpx


async def collect_sse(
    client: httpx.AsyncClient,
    run_id: str,
    *,
    last_event_id: int = 0,
    timeout: float = 60.0,
    stop_on_finish: bool = False,
) -> list[dict]:
    """消费 SSE，返回解析后的事件列表。"""
    events: list[dict] = []
    deadline = time.monotonic() + timeout
    headers = {"Accept": "text/event-stream"}
    if last_event_id:
        headers["Last-Event-ID"] = str(last_event_id)

    async with client.stream(
        "GET", f"/runs/{run_id}/events", headers=headers, timeout=timeout
    ) as resp:
        if resp.status_code != 200:
            raise RuntimeError(f"SSE 状态码 {resp.status_code}")

        buf_id: str | None = None
        buf_event: str | None = None
        buf_data: list[str] = []

        async for line in resp.aiter_lines():
            if time.monotonic() > deadline:
                break
            if line == "":
                if buf_data:
                    raw = "\n".join(buf_data)
                    try:
                        obj = json.loads(raw)
                    except json.JSONDecodeError:
                        obj = {"raw": raw}
                    obj["_sse_id"] = buf_id
                    obj["_sse_event"] = buf_event
                    events.append(obj)
                    if stop_on_finish and obj.get("type") == "run_finished":
                        return events
                buf_id, buf_event, buf_data = None, None, []
                continue
            if line.startswith("id:"):
                buf_id = line[3:].strip()
            elif line.startswith("event:"):
                buf_event = line[6:].strip()
            elif line.startswith("data:"):
                buf_data.append(line[5:].lstrip())
            # 心跳注释行（": ping"）忽略
    return events


async def main(base: str) -> int:
    ok = True
    async with httpx.AsyncClient(base_url=base, timeout=30.0) as c:
        # 1) 建 run（跳过澄清，直接跑）
        r = await c.post(
            "/runs",
            json={"question": "LangGraph 的核心抽象是什么？", "skip_clarify": True},
        )
        run_id = r.json()["id"]
        print(f"run_id = {run_id}")

        # 2) 消费完整事件流
        print("\n" + "=" * 66)
        print("1) 实时事件流")
        print("=" * 66)
        events = await collect_sse(c, run_id, timeout=600, stop_on_finish=True)
        print(f"  收到 {len(events)} 个事件")

        types = [e.get("type") for e in events]
        counts: dict[str, int] = {}
        for t in types:
            counts[t] = counts.get(t, 0) + 1
        print(f"  类型分布：{counts}")

        # 3) seq 连续无洞
        seqs = [e["seq"] for e in events if "seq" in e]
        contiguous = seqs == list(range(1, len(seqs) + 1))
        print(f"  seq 连续无洞：{contiguous}（1..{len(seqs)}）")
        if not contiguous:
            print(f"  ❌ seq 不连续，前 20 个：{seqs[:20]}")
            ok = False

        # 4) 无重复
        dup = len(seqs) != len(set(seqs))
        print(f"  无重复：{not dup}")
        if dup:
            ok = False

        # 5) 关键事件齐全
        required = {"run_started", "plan_created", "task_started", "evidence_added",
                    "verification", "artifact_updated", "run_finished"}
        missing = required - set(types)
        print(f"  关键事件齐全：{not missing}" + (f"（缺 {missing}）" if missing else ""))
        if missing:
            ok = False

        # 6) Last-Event-ID 补发
        print("\n" + "=" * 66)
        print("2) Last-Event-ID 断线重连补发")
        print("=" * 66)
        total = len(seqs)
        mid = max(1, total // 2)
        replayed = await collect_sse(c, run_id, last_event_id=mid, timeout=20)
        replay_seqs = [e["seq"] for e in replayed if "seq" in e]
        expected = list(range(mid + 1, total + 1))
        print(f"  从 seq={mid} 重连，收到 {len(replay_seqs)} 个")
        print(f"  期望 {len(expected)} 个（seq {mid + 1}..{total}）")
        # 重连会同时补发历史 + 挂上实时流，因此允许等于或多于期望（但顺序必须对）
        prefix_ok = replay_seqs[: len(expected)] == expected
        print(f"  补发序列正确：{prefix_ok}")
        if not prefix_ok:
            print(f"  ❌ 实际前 20：{replay_seqs[:20]}")
            ok = False

        # 7) 历史接口一致
        print("\n" + "=" * 66)
        print("3) /events/history 与 SSE 一致")
        print("=" * 66)
        hist = (await c.get(f"/runs/{run_id}/events/history")).json()
        hist_seqs = [e["seq"] for e in hist["events"]]
        print(f"  历史接口 {len(hist_seqs)} 个事件")
        print(f"  与 SSE seq 一致：{hist_seqs == seqs}")
        if hist_seqs != seqs:
            ok = False

        print("\n" + "=" * 66)
        print("✅ L9 SSE 全部通过" if ok else "❌ L9 SSE 有失败项")
        print("=" * 66)
        return 0 if ok else 1


if __name__ == "__main__":
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    raise SystemExit(asyncio.run(main(base_url)))
