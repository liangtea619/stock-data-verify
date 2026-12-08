#!/usr/bin/env python3
"""Probe NON-EastMoney board/limit-up APIs on overseas runner."""
import sys
try:
    import akshare as ak
except ImportError:
    sys.exit("akshare not installed")

# Only interfaces NOT backed by eastmoney push2
PROBES = [
    ("stock_zt_pool_em_20261208", lambda: ak.stock_zt_pool_em(date="20261208")),
    ("stock_sector_spot", lambda: ak.stock_sector_spot(indicator="新浪行业")),
    ("stock_board_industry_summary_ths", ak.stock_board_industry_summary_ths),
    ("stock_board_concept_summary_ths", ak.stock_board_concept_summary_ths),
    ("stock_industry_category_cninfo", ak.stock_industry_category_cninfo),
    ("stock_individual_info_em_600519", lambda: ak.stock_individual_info_em(symbol="600519")),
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
        print("SAMPLE:", flush=True)
        print(df.head(4).to_string(index=False)[:1200], flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"RESULT: FAILED {type(exc).__name__}: {str(exc)[:180]}", flush=True)

print("\nPROBE2_DONE", flush=True)
