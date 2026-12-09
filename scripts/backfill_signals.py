#!/usr/bin/env python3
"""从已有详情 JSON 的 K 线重算技术信号，回填 index.json（不重抓网络，约 2 分钟）。

用途：给历史 index.json 补充 signals 字段，避免等完整分片轮转。
用法：python scripts/backfill_signals.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_data import calc_signals, to_num  # noqa: E402


def main() -> int:
    index_file = DATA_DIR / "index.json"
    if not index_file.exists():
        print("index.json 不存在，跳过")
        return 1

    index = json.loads(index_file.read_text(encoding="utf-8"))
    filled = 0
    for stock in index.get("stocks", []):
        detail = DATA_DIR / f"{stock['code']}.json"
        sig = None
        if detail.exists():
            try:
                d = json.loads(detail.read_text(encoding="utf-8"))
                kline = d.get("kline") or []
                sig = calc_signals(kline)
                # 同步写回详情，保持一致
                d["signals"] = sig
                tmp = detail.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                tmp.replace(detail)
                filled += 1
            except Exception:  # noqa: BLE001
                pass
        stock["signals"] = sig or {
            "maBull": False, "macdGolden": False, "volumeBreakout": False,
            "breakout20": False, "pullbackMa20": False,
        }

    tmp = index_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(index_file)

    hits = {k: sum(1 for s in index["stocks"] if s["signals"][k]) for k in
            ("maBull", "macdGolden", "volumeBreakout", "breakout20", "pullbackMa20")}
    print(f"回填完成：{filled} 只有详情并重算信号，全量 {len(index['stocks'])} 只")
    print(f"信号命中：{hits}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
