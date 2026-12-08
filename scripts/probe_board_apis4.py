#!/usr/bin/env python3
"""Probe THS name_ths / info_ths interfaces for concept constituents."""
import sys
try:
    import akshare as ak
except ImportError:
    sys.exit("akshare not installed")

PROBES = [
    ("concept_name_ths", ak.stock_board_concept_name_ths),
    ("concept_info_ths_人工智能", lambda: ak.stock_board_concept_info_ths(symbol="人工智能")),
    ("industry_name_ths", ak.stock_board_industry_name_ths),
    ("industry_info_ths_半导体", lambda: ak.stock_board_industry_info_ths(symbol="半导体")),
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
        print(df.head(3).to_string(index=False)[:700], flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"RESULT: FAILED {type(exc).__name__}: {str(exc)[:180]}", flush=True)
print("\nPROBE4_DONE", flush=True)
