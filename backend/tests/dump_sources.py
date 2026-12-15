"""打印某个 run 的证据正文（排查「读到了但内容为空/过短」）。

用法：python -m tests.dump_sources r_xxxxxxxx [--type webpage] [--max 800]
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "app.db"


def main() -> int:
    rid = sys.argv[1] if len(sys.argv) > 1 else ""
    if not rid:
        print("需要 run_id")
        return 1
    only = ""
    if "--type" in sys.argv:
        only = sys.argv[sys.argv.index("--type") + 1]
    limit = 800
    if "--max" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--max") + 1])

    c = sqlite3.connect(DB)
    sql = "select id, source_type, relevance, title, url, content from sources where run_id=?"
    params: list[str] = [rid]
    if only:
        sql += " and source_type=?"
        params.append(only)
    sql += " order by id"
    rows = c.execute(sql, params).fetchall()
    print(f"{len(rows)} 条")
    for sid, stype, rel, title, url, content in rows:
        body = (content or "").replace("\n", " ")
        print(f"\n=== [{stype}] rel={rel:.2f} len={len(content or '')} {title[:70]}")
        print(f"    {url}")
        print(f"    {body[:limit]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
