"""打印某个 run 的计划任务（排查「验证器在按什么标准判」）。

用法：python -m tests.dump_plan r_xxxxxxxx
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
    content_col = "content_json" if "content_json" in cols else "content"
    row = c.execute(
        f"select {content_col} from artifacts where run_id=? and kind='plan'", (rid,)
    ).fetchone()
    if not row:
        print("没有 plan 产物")
        return 1
    plan = json.loads(row[0])
    print(f"objective: {plan.get('objective')}")
    print(f"rationale: {plan.get('rationale')}")
    for t in plan.get("tasks") or []:
        print(f"\n[{t.get('id')}] {t.get('question')}")
        print(f"     purpose = {t.get('purpose')}")
        print(f"     tools   = {t.get('suggested_tools')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
