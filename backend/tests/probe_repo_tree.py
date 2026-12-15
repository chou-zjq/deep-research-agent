"""探测 MCP 仓库里 changelog 相关文件路径（决定是否值得加 github_tree 工具）。

用法：python -m tests.probe_repo_tree
"""

from __future__ import annotations

import asyncio
import json

from app.tools._http import fetch_json

API = "https://api.github.com"
REPO = "modelcontextprotocol/modelcontextprotocol"


async def ls(path: str) -> None:
    url = f"{API}/repos/{REPO}/contents/{path}" if path else f"{API}/repos/{REPO}/contents"
    try:
        data, _ = await fetch_json(
            url, timeout=30.0, headers={"Accept": "application/vnd.github+json"}
        )
    except Exception as exc:  # noqa: BLE001
        print(f"{path or '/'} -> ERROR {exc}")
        return
    if isinstance(data, list):
        names = [f"{d['type'][:3]}:{d['name']}" for d in data]
        print(f"{path or '/'} -> {len(names)} 项: {', '.join(names[:40])}")
    else:
        print(f"{path} -> {data.get('type')} {data.get('size')}")


async def main() -> None:
    for p in ("", "docs", "docs/specification", "spec", "schema"):
        await ls(p)
    # 猜几个 changelog 路径
    for p in (
        "docs/specification/2025-06-18/changelog.mdx",
        "docs/specification/2025-06-18/changelog.md",
        "CHANGELOG.md",
    ):
        url = f"{API}/repos/{REPO}/contents/{p}"
        try:
            data, _ = await fetch_json(url, timeout=30.0, headers={"Accept": "application/vnd.github+json"})
            print(f"{p} -> {data.get('type')} size={data.get('size')}")
        except Exception as exc:  # noqa: BLE001
            print(f"{p} -> {exc}")


if __name__ == "__main__":
    asyncio.run(main())
