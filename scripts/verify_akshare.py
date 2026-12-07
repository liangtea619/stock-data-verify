#!/usr/bin/env python3
"""Verify that AkShare's A-share data sources work from an overseas runner.

This script mirrors the exact API calls used by scripts/generate_data.py:
  1. ak.stock_zh_a_spot_tx()          -> realtime quotes with PE/PB/market cap
  2. ak.stock_zh_a_hist_sina(sh600000)-> daily K-line history
  3. ak.stock_financial_abstract()    -> financial summary

Exit code 0 means all three sources are reachable; non-zero means at least one
failed. Run it on GitHub Actions (ubuntu-latest, US出口) to confirm that the
overseas runner can pull the same data as the local machine.
"""

from __future__ import annotations

import sys
import time
from datetime import datetime

try:
    import akshare as ak
except ImportError:
    sys.exit("akshare not installed. Run: pip install akshare")


def log(message: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {message}", flush=True)


def check(name: str, fn, label: str) -> bool:
    log(f"Testing {name} ...")
    started = time.time()
    try:
        df = fn()
        if df is None or df.empty:
            log(f"  FAILED: {name} returned empty data")
            return False
        elapsed = time.time() - started
        log(f"  OK: {name} -> {len(df)} rows in {elapsed:.1f}s")
        log(f"  Columns: {list(df.columns)[:10]}")
        if label == "spot":
            required = {"code", "name", "zxj", "zdf", "pe_ttm", "pn", "zsz"}
            missing = required - set(df.columns)
            if missing:
                log(f"  FAILED: missing expected columns {missing}")
                return False
            sample = df[df["code"].astype(str).str.contains("600000")].head(1)
            if not sample.empty:
                row = sample.iloc[0]
                log(f"  Sample 600000: price={row['zxj']} chg={row['zdf']}% "
                    f"PE={row['pe_ttm']} PB={row['pn']} mcap={row['zsz']}")
        elif label == "kline":
            log(f"  Sample last row: {df.tail(1).to_dict('records')[0]}")
        elif label == "finance":
            log(f"  Sample indicators: {list(df['指标'].head(5)) if '指标' in df.columns else 'n/a'}")
        return True
    except Exception as exc:  # noqa: BLE001 - external APIs throw varied errors
        log(f"  FAILED: {name} -> {type(exc).__name__}: {str(exc)[:200]}")
        return False


def main() -> int:
    log("=" * 60)
    log("AkShare overseas runner verification")
    log(f"akshare version: {ak.__version__}")
    log("=" * 60)

    results = [
        check("stock_zh_a_spot_tx (Tencent realtime)", ak.stock_zh_a_spot_tx, "spot"),
        check("stock_zh_a_hist_sina (Sina K-line)",
              lambda: ak.stock_zh_a_hist_sina(symbol="sh600000"), "kline"),
        check("stock_financial_abstract (financials)",
              lambda: ak.stock_financial_abstract(symbol="600000"), "finance"),
    ]

    log("=" * 60)
    log(f"RESULT: {sum(results)}/{len(results)} sources OK")
    if all(results):
        log("CONCLUSION: Overseas runner CAN pull all A-share data sources.")
        log("GitHub Actions approach is viable.")
        return 0
    log("CONCLUSION: At least one source failed from overseas.")
    log("Fallback: run generate_data.py locally and git push the JSON files.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
