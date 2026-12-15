"""手工验证 github_releases 的 changelog 跟进是否真的取到变更清单。

用法：python -m tests.probe_releases [owner/repo]
"""

from __future__ import annotations

import asyncio
import sys

from app.tools import registry


async def main() -> None:
    repo = sys.argv[1] if len(sys.argv) > 1 else "modelcontextprotocol/modelcontextprotocol"
    res = await registry.execute("github_releases", {"repo": repo, "limit": 4})
    if not res.ok:
        print(f"FAILED {res.error_code}: {res.error}")
        return
    data = res.data
    print(f"repo={data['repo']} count={data['count']} latency={res.latency_ms}ms")
    for rel in data["releases"]:
        print(f"\n--- {rel['tag']} ({rel['published_at']}) ---")
        print(f"  body     : {len(rel['body'])} 字  links={rel['links']}")
        print(f"  changelog: {len(rel['changelog'])} 字")
        if rel["changelog"]:
            print("  " + rel["changelog"][:500].replace("\n", " "))


if __name__ == "__main__":
    asyncio.run(main())
