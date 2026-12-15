"""打印 verification 事件的完整 payload（判断缺口用）。

用法：python -m tests.dump_verification r_xxxxxxxx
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
    rows = c.execute(
        "select seq, payload_json from events where run_id=? and type='verification' order by seq",
        (rid,),
    ).fetchall()
    for seq, payload in rows:
        print(f"--- seq={seq} ---")
        print(json.dumps(json.loads(payload), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
