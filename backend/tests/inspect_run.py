"""打印某个 run 的证据构成、工具调用、验证结论，用于人工判断检索质量。

用法：python -m tests.inspect_run r_xxxxxxxx
"""

from __future__ import annotations

import collections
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
    run = c.execute(
        "select question, status, total_tokens from runs where id=?", (rid,)
    ).fetchone()
    if not run:
        print(f"没有这个 run: {rid}")
        return 1

    rows = c.execute(
        "select source_type, relevance, url from sources where run_id=?", (rid,)
    ).fetchall()
    print(f"question = {run[0]}")
    print(f"status   = {run[1]}  tokens={run[2]}  evidence={len(rows)}")
    print("types    =", dict(collections.Counter(r[0] for r in rows)))
    print("avg rel  =", round(sum(r[1] or 0 for r in rows) / max(1, len(rows)), 2))
    for t, rel, url in rows:
        print(f"  [{t:<13}] rel={rel:.2f}  {url}")

    evs = c.execute(
        "select payload_json from events where run_id=? and type='verification' order by seq",
        (rid,),
    ).fetchall()
    for (p,) in evs:
        d = json.loads(p)
        print(f"VERIFY sufficient={d.get('sufficient')} conf={d.get('confidence')}")
        for g in d.get("gaps") or []:
            print(f"   gap: {g}")

    tools = c.execute(
        "select payload_json from events where run_id=? and type='tool_call' order by seq", (rid,)
    ).fetchall()
    names = [json.loads(p).get("tool") or json.loads(p).get("name") for (p,) in tools]
    print("tools    =", dict(collections.Counter(names)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
