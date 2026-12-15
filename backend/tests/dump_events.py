"""按顺序打印某个 run 的事件骨架（type/node/status + 关键 payload 摘要）。

用法：python -m tests.dump_events r_xxxxxxxx [--full]
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "app.db"

KEYS = ("phase", "tool", "task_id", "round", "sufficient", "status", "message", "reason", "summary")


def main() -> int:
    rid = sys.argv[1] if len(sys.argv) > 1 else ""
    if not rid:
        print("需要 run_id")
        return 1
    full = "--full" in sys.argv
    c = sqlite3.connect(DB)
    rows = c.execute(
        "select seq, type, node, status, payload_json from events where run_id=? order by seq",
        (rid,),
    ).fetchall()
    print(f"{len(rows)} 条事件")
    for seq, type_, node, status, payload in rows:
        d = json.loads(payload) if payload else {}
        brief = {k: d[k] for k in KEYS if k in d}
        text = json.dumps(brief, ensure_ascii=False)
        if len(text) > 260 and not full:
            text = text[:260] + "…"
        print(f"{seq:>3} {type_:<22} {node or '-':<10} {status or '-':<10} {text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
