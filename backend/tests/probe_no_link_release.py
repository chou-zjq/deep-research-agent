"""验证「release body 没有 changelog 链接」时的仓库兜底路径。

MCP 的 2025-03-26 release body 只有一句「This release marks the initial
2025-03-26 revision」，一个链接都没有。这类版本过去完全拿不到变更清单。

用法：python -m tests.probe_no_link_release
"""

from __future__ import annotations

import asyncio

from app.tools import registry


async def main() -> None:
    # limit=30 覆盖到较早的 release
    res = await registry.execute(
        "github_releases",
        {"repo": "modelcontextprotocol/modelcontextprotocol", "limit": 30},
    )
    if not res.ok:
        print(f"FAILED {res.error_code}: {res.error}")
        return
    data = res.data
    print(f"count={data['count']} latency={res.latency_ms}ms\n")
    for rel in data["releases"]:
        body_len = len(rel["body"])
        cl_len = len(rel["changelog"])
        has_link = any("changelog" in u.lower() for u in rel["links"])
        flag = "LINK " if has_link else ("REPO " if cl_len else "NONE ")
        print(
            f"{flag} {rel['tag']:<20} body={body_len:<5} changelog={cl_len:<6} "
            f"links={len(rel['links'])}"
        )
        if cl_len and not has_link:
            print("      → 兜底来源：" + rel["changelog"][:200].replace("\n", " "))


if __name__ == "__main__":
    asyncio.run(main())
