"""打印某个 run 的报告结构（章节 / 段落 / 表格 / callout）。

用法：python -m tests.dump_report r_xxxxxxxx
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "app.db"


def main() -> int:
    rid = sys.argv[1] if len(sys.argv) > 1 else ""
    if not rid:
        print("需要 run_id")
        return 1
    c = sqlite3.connect(DB)
    cols = [r[1] for r in c.execute("pragma table_info(artifacts)")]
    col = "content_json" if "content_json" in cols else "content"
    row = c.execute(
        f"select {col} from artifacts where run_id=? and kind='report' order by version desc",
        (rid,),
    ).fetchone()
    if not row:
        print("没有 report 产物")
        return 1
    d = json.loads(row[0])
    print(f"title: {d.get('title')}")
    for b in d.get("blocks") or []:
        t = b.get("type")
        if t == "heading":
            print(f"  H{b.get('level')} {b.get('text')}")
        elif t == "paragraph":
            print(f"    P: {str(b.get('text'))[:110]}")
        elif t == "bullet_list":
            items = b.get("items") or []
            print(f"    UL: {len(items)} 项 / 首项 {str(items[0])[:70] if items else ''}")
        elif t == "table":
            print(f"    TABLE cols={b.get('columns')} rows={len(b.get('rows') or [])}")
        elif t == "chart":
            print(f"    CHART {b.get('chart_type')} points={len(b.get('data') or [])}")
        elif t == "callout":
            print(f"    CALLOUT[{b.get('variant')}]: {str(b.get('text'))[:80]}")
        elif t == "citation_group":
            print(f"    CITE: {b.get('source_refs')}")
        else:
            print(f"    {t}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
