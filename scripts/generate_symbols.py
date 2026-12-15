#!/usr/bin/env python3
"""从 index.json 提取轻量「股票目录」（code + name），供 App 本地搜索/自选使用。

全 A 股行情/K线/财务不再每日全量抓取（App 端查看个股时直连腾讯/东财按需抓取），
云端只保留这份 ~150KB 的目录，App 搜索与名称匹配无需下载 1.6MB 的全量快照。

用法：
    python scripts/generate_symbols.py
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


def main() -> int:
    src = DATA_DIR / "index.json"
    if not src.exists():
        raise SystemExit("缺少 data/index.json")
    idx = json.loads(src.read_text(encoding="utf-8"))
    stocks = [
        {"code": str(s.get("code", "")).zfill(6), "name": str(s.get("name", "")).strip()}
        for s in idx.get("stocks", [])
        if s.get("code") and s.get("name")
    ]
    payload = {
        "generatedAt": idx.get("generatedAt") or datetime.now().isoformat(timespec="seconds"),
        "source": "A股股票目录",
        "market": "A股",
        "count": len(stocks),
        "stocks": stocks,
    }
    out = DATA_DIR / "symbols.json"
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(out)
    print(f"symbols.json: {len(stocks)} 只，{out.stat().st_size / 1024:.1f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
