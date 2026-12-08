#!/usr/bin/env python3
"""Probe EastMoney concept constituents ALONE (avoid rate limit)."""
import sys
import time
try:
    import akshare as ak
except ImportError:
    sys.exit("akshare not installed")

time.sleep(3)  # let any prior rate limit cool down
for name, symbol in [("concept_人工智能", "人工智能"), ("industry_半导体", "半导体")]:
    fn = ak.stock_board_concept_cons_em if "concept" in name else ak.stock_board_industry_cons_em
    print(f"\n=== {name} ===", flush=True)
    try:
        df = fn(symbol=symbol)
        print(f"RESULT: OK rows={len(df)}", flush=True)
        print(f"COLUMNS: {list(df.columns)}", flush=True)
        print(df.head(3).to_string(index=False)[:600], flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"RESULT: FAILED {type(exc).__name__}: {str(exc)[:180]}", flush=True)
    time.sleep(5)
print("\nPROBE5_DONE", flush=True)
