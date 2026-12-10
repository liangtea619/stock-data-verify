#!/usr/bin/env python3
"""Probe 同花顺板块历史走势接口（海外 runner 可达性 + 字段验证）。"""
import sys
from datetime import datetime, timedelta
try:
    import akshare as ak
except ImportError:
    sys.exit("akshare not installed")

for label, fn, sym in [
    ("行业-半导体", ak.stock_board_industry_index_ths, "半导体"),
    ("概念-存储芯片", ak.stock_board_concept_index_ths, "存储芯片"),
]:
    print(f"\n=== {label} ({sym}) ===", flush=True)
    try:
        end = datetime.now()
        start = end - timedelta(days=45)
        df = fn(
            symbol=sym,
            start_date=start.strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d"),
        )
        print(f"RESULT: OK rows={len(df)}", flush=True)
        print(f"COLUMNS: {list(df.columns)}", flush=True)
        print(df.tail(5).to_string(index=False)[:800], flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"RESULT: FAILED {type(exc).__name__}: {str(exc)[:200]}", flush=True)
print("\nPROBE_TREND_DONE", flush=True)
