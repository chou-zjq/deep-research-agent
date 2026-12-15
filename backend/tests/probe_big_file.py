"""验证 github_file 对大文件的关键词聚焦是否真能取到正文。

真实场景：Kubernetes 的 CHANGELOG-1.31.md 有 30k+ 字，
前 15k 全是自动生成的目录，只保留头部会拿到几千行锚点链接，
一条废弃记录都读不到。

用法：python -m tests.probe_big_file
"""

from __future__ import annotations

import asyncio

from app.tools import registry

REPO = "kubernetes/kubernetes"
PATH = "CHANGELOG/CHANGELOG-1.31.md"


async def main() -> None:
    print("=" * 60)
    print("1) 不带 focus（旧行为对照）")
    print("=" * 60)
    r = await registry.execute(
        "github_file", {"repo": REPO, "path": PATH, "max_chars": 4000}
    )
    if not r.ok:
        print(f"FAILED {r.error_code}: {r.error}")
        return
    d = r.data
    print(f"mode={d['mode']} total={d['total_chars']} shown={d['chars']}")
    head = d["content"][:300].replace("\n", " ")
    print(f"开头: {head}")
    print(f"含 'Deprecated'? {'Deprecated' in d['content']}")

    print()
    print("=" * 60)
    print("2) 带 focus='Deprecated'（新行为）")
    print("=" * 60)
    r = await registry.execute(
        "github_file",
        {"repo": REPO, "path": PATH, "max_chars": 6000, "focus": "Deprecated"},
    )
    if not r.ok:
        print(f"FAILED {r.error_code}: {r.error}")
        return
    d = r.data
    print(f"mode={d['mode']} total={d['total_chars']} shown={d['chars']}")
    print(f"含 'Deprecated'? {'Deprecated' in d['content']}")
    print(f"开头: {d['content'][:400].replace(chr(10), ' ')}")


if __name__ == "__main__":
    asyncio.run(main())
