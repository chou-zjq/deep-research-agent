"""检查一个 run 的完成情况（给 L9 手工验证用）。"""

from __future__ import annotations

import json
import sys

import httpx


def main(base: str, run_id: str) -> int:
    with httpx.Client(base_url=base, timeout=30.0) as c:
        d = c.get(f"/runs/{run_id}").json()
        print(f"status       : {d['status']}")
        print(f"evidence     : {d['evidence_count']}")
        print(f"tokens       : {d['total_tokens']}")
        print(f"duration     : {d['duration_ms']}ms")

        r = c.get(f"/runs/{run_id}/report")
        if r.status_code != 200:
            print(f"report       : {r.status_code} {r.text[:120]}")
            return 1

        rep = r.json()
        kinds: dict[str, int] = {}
        for b in rep["blocks"]:
            kinds[b["type"]] = kinds.get(b["type"], 0) + 1
        print(f"report       : v{rep['version']} 《{rep['title']}》")
        print(f"blocks       : {kinds}")
        print(f"markdown len : {len(rep['markdown'])}")

        # 检查章节齐全
        heads = [b["text"] for b in rep["blocks"] if b["type"] == "heading"]
        print(f"headings     : {heads}")

        arts = c.get(f"/runs/{run_id}/artifacts").json()
        print(f"artifacts    : {[(a['kind'], a['version']) for a in arts]}")
        tr = c.get(f"/runs/{run_id}/artifacts/trace").json()
        print(f"traces       : {len(tr.get('traces', []))}")
        mem = c.get(f"/runs/{run_id}/memory").json()
        print(f"memory       : {mem['count']}")

        ok = (
            d["status"] == "completed"
            and kinds.get("table", 0) >= 1
            and len(heads) >= 6
        )
        print("\n✅ 通过" if ok else "\n❌ 未通过")
        return 0 if ok else 1


if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    run_id = sys.argv[2]
    raise SystemExit(main(base, run_id))
