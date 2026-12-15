"""探测 git trees API：能否通用地定位仓库里的 changelog 文件。

比「猜固定路径」更通用：一次调用列出全树，按文件名过滤。
用法：python -m tests.probe_tree_api
"""

from __future__ import annotations

import asyncio
import re

from app.tools._http import fetch_json


async def main() -> None:
    repo = "modelcontextprotocol/modelcontextprotocol"
    for ref in ("2025-03-26", "main", "HEAD"):
        url = f"https://api.github.com/repos/{repo}/git/trees/{ref}?recursive=1"
        try:
            data, _ = await fetch_json(
                url, timeout=40.0, headers={"Accept": "application/vnd.github+json"}
            )
        except Exception as exc:  # noqa: BLE001
            print(f"{ref} -> ERROR {exc}")
            continue
        tree = data.get("tree") or []
        print(f"\n{ref}: {len(tree)} 个条目 (truncated={data.get('truncated')})")
        hits = [
            t["path"]
            for t in tree
            if t.get("type") == "blob" and re.search(r"changelog", t["path"], re.I)
        ]
        for h in hits:
            print(f"   {h}")


if __name__ == "__main__":
    asyncio.run(main())
