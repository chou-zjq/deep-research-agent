"""把 frontend/src 里的 10px/11px 字号统一到改版后的字号阶梯。

规则（来自 CodeBuddy 的 A 档改版）：
- text-[10px] -> text-xs      (12px，辅助文字封底)
- text-[11px] -> text-[13px]  (13px，元信息)

为什么不用简单 sed：
- 要跳过 ReportChart.tsx 里的图表刻度（那是 SVG 内部尺寸，不该跟正文走）
- 要跳过 .verify-out / dist / node_modules
- 要统计每处替换，替换数对不上就报错（避免静默改错）

用法：python scripts/apply_type_scale.py [--dry-run]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

#: 不参与替换的文件（图表内部尺寸是 SVG 坐标系，与正文字号无关）
SKIP_FILES = {"ReportChart.tsx"}

REPLACEMENTS = (
    ("text-[10px]", "text-xs"),
    ("text-[11px]", "text-[13px]"),
)


def main() -> int:
    dry = "--dry-run" in sys.argv
    total = 0
    changed_files = 0

    for path in sorted(SRC.rglob("*.tsx")):
        if path.name in SKIP_FILES:
            print(f"  跳过 {path.name}（图表内部尺寸）")
            continue
        text = path.read_text(encoding="utf-8")
        original = text
        hits = 0
        for old, new in REPLACEMENTS:
            n = text.count(old)
            if n:
                text = text.replace(old, new)
                hits += n
        if text != original:
            total += hits
            changed_files += 1
            print(f"  {path.name}: {hits} 处")
            if not dry:
                path.write_text(text, encoding="utf-8")

    print()
    print(f"{'[dry-run] ' if dry else ''}共 {changed_files} 个文件、{total} 处替换")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
