#!/usr/bin/env python3
import sys
try:
    import akshare as ak
except ImportError:
    sys.exit("no akshare")

df = ak.stock_board_concept_summary_ths()
print("COLUMNS:", list(df.columns), flush=True)
print(df.head(12).to_string(index=False)[:2000], flush=True)
print("DONE", flush=True)
