"""临时探查：股东户数 / 新浪分时 在 GitHub Actions 海外 runner 上的可用性。"""
import json
import time

import akshare as ak


def probe(name, func):
    t0 = time.time()
    try:
        df = func()
        print(f"[{name}] OK rows={len(df)} cols={list(df.columns)[:8]} elapsed={time.time()-t0:.1f}s")
        print(f"[{name}] sample={json.dumps(df.head(1).to_dict('records'), ensure_ascii=False, default=str)[:400]}")
        return True
    except Exception as e:
        print(f"[{name}] FAIL {type(e).__name__}: {str(e)[:300]}")
        return False


r1 = probe("gdhs_all_20260930", lambda: ak.stock_zh_a_gdhs(symbol="20260930"))
r2 = probe("sina_1min_600519", lambda: ak.stock_zh_a_hist_min_sina(symbol="sh600519", period="1", adjust=""))
r3 = probe("em_1min_600519", lambda: ak.stock_zh_a_hist_min_em(
    symbol="600519", period="1", adjust="",
    start_date="2026-12-09 09:30:00", end_date="2026-12-09 15:00:00"))

print("RESULT=" + json.dumps({"gdhs": r1, "sina_min": r2, "em_min": r3}))
