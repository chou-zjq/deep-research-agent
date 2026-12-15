"""L3 手工验收：枚举工具、导出 schema、真实调用四个工具。

运行：python -m app.tools.verify
"""

from __future__ import annotations

import asyncio
import json
import sys

from app.tools import registry


async def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    print("=" * 66)
    print("工具枚举")
    print("=" * 66)
    for name in registry.names():
        spec = registry.get(name)
        assert spec is not None
        print(f"- {name:<15} timeout={spec.timeout_seconds}s retries={spec.max_retries} tags={spec.tags}")
    print(f"共 {len(registry)} 个工具\n")

    print("=" * 66)
    print("导出的 JSON Schema（前 600 字符）")
    print("=" * 66)
    exported = registry.export_schemas()
    print(json.dumps(exported, ensure_ascii=False)[:600], "...\n")

    print("=" * 66)
    print("非法参数必须被 schema 拒绝")
    print("=" * 66)
    bad = await registry.execute("search_web", {"query": "", "max_results": 99})
    print(f"ok={bad.ok} code={bad.error_code}\n  {bad.error}\n")

    print("=" * 66)
    print("真实调用")
    print("=" * 66)

    r = await registry.execute("calculate", {"expression": "(23*47 + 108) / 3"})
    print(f"[calculate]      ok={r.ok} -> {r.data}")

    r = await registry.execute("search_web", {"query": "LangGraph vs CrewAI", "max_results": 3})
    if r.ok:
        print(f"[search_web]     ok=True engine={r.data['engine']} count={r.data['count']}")
        for item in r.data["results"]:
            print(f"                 · {item['title'][:50]} | {item['domain']}")
    else:
        print(f"[search_web]     FAILED {r.error_code}: {r.error}")

    if r.ok and r.data["results"]:
        url = r.data["results"][0]["url"]
        r2 = await registry.execute("fetch_webpage", {"url": url, "max_chars": 1200})
        if r2.ok:
            print(f"[fetch_webpage]  ok=True title={r2.data['title'][:40]!r} chars={r2.data['chars']}")
        else:
            print(f"[fetch_webpage]  FAILED {r2.error_code}: {r2.error}")

    r = await registry.execute("search_github", {"query": "langgraph", "max_results": 2})
    if r.ok:
        for repo in r.data["repos"]:
            print(f"[search_github]  {repo['full_name']} ★{repo['stars']} ({repo['language']})")
    else:
        print(f"[search_github]  FAILED {r.error_code}: {r.error}")

    print("\n" + "=" * 66)
    print("未知工具 / 坏 JSON 也必须优雅失败")
    print("=" * 66)
    r = await registry.execute("does_not_exist", {})
    print(f"unknown tool -> ok={r.ok} code={r.error_code}")
    r = await registry.execute("calculate", "{not json")
    print(f"bad json     -> ok={r.ok} code={r.error_code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
