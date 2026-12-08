#!/usr/bin/env python3
"""Probe THS concept constituent APIs for stock->concept mapping."""
import sys
try:
    import akshare as ak
except ImportError:
    sys.exit("akshare not installed")

PROBES = [
    ("stock_board_concept_cons_ths_人工智能", lambda: ak.stock_board_concept_cons_ths(symbol="人工智能")),
    ("stock_board_industry_cons_ths_半导体", lambda: ak.stock_board_industry_cons_ths(symbol="半导体")),
    ("stock_board_concept_summary_ths", lambda: ak.stock_board_concept_summary_ths()),
]

for name, fn in PROBES:
    print(f"\n=== {name} ===", flush=True)
    try:
        df = fn()
        if df is None:
            print("RESULT: None", flush=True)
            continue
        print(f"RESULT: OK rows={len(df)}", flush=True)
        print(f"COLUMNS: {list(df.columns)}", flush=True)
        print(df.head(3).to_string(index=False)[:600], flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"RESULT: FAILED {type(exc).__name__}: {str(exc)[:180]}", flush=True)
print("\nPROBE3_DONE", flush=True)
