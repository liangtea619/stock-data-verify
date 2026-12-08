#!/usr/bin/env python3
"""Probe AkShare board/limit-up APIs to find working data sources.

Run on GitHub Actions (overseas runner) where akshare is freshly installed.
Prints interface availability, row counts, columns and sample rows.
"""
import sys

try:
    import akshare as ak
except ImportError:
    sys.exit("akshare not installed")

PROBES = [
    ("stock_zt_pool_em", lambda: ak.stock_zt_pool_em(date="20261205")),
    ("stock_board_industry_name_em", ak.stock_board_industry_name_em),
    ("stock_board_concept_name_em", ak.stock_board_concept_name_em),
    ("stock_board_industry_cons_em", lambda: ak.stock_board_industry_cons_em(symbol="半导体")),
    ("stock_board_concept_cons_em", lambda: ak.stock_board_concept_cons_em(symbol="人工智能")),
    ("stock_individual_info_em", lambda: ak.stock_individual_info_em(symbol="600519")),
]

for name, fn in PROBES:
    print(f"\n=== {name} ===")
    try:
        df = fn()
        if df is None:
            print("RESULT: None")
            continue
        print(f"RESULT: OK rows={len(df)}")
        print(f"COLUMNS: {list(df.columns)}")
        print("SAMPLE:")
        print(df.head(3).to_string(index=False)[:900])
    except Exception as exc:  # noqa: BLE001
        print(f"RESULT: FAILED {type(exc).__name__}: {str(exc)[:200]}")

print("\nPROBE_DONE")
