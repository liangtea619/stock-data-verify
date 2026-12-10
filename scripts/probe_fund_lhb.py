"""临时探查：龙虎榜 / 资金流向 在 GitHub Actions 海外 runner 上的可用性。"""
import json
import time

import akshare as ak

DATE = "20261210"


def probe(name, func):
    t0 = time.time()
    try:
        df = func()
        if df is None:
            print(f"[{name}] OK but None")
            return False
        print(f"[{name}] OK rows={len(df)} cols={list(df.columns)[:14]} elapsed={time.time()-t0:.1f}s")
        print(f"[{name}] sample={json.dumps(df.head(2).to_dict('records'), ensure_ascii=False, default=str)[:700]}")
        return True
    except Exception as e:
        print(f"[{name}] FAIL {type(e).__name__}: {str(e)[:300]}")
        return False


results = {}
results["lhb_detail"] = probe("lhb_detail", lambda: ak.stock_lhb_detail_em(start_date=DATE, end_date=DATE))
results["lhb_stock_detail"] = probe("lhb_stock_detail", lambda: ak.stock_lhb_stock_detail_em(symbol="002786"))
results["fund_rank_today"] = probe("fund_rank_today", lambda: ak.stock_individual_fund_flow_rank(indicator="今日"))
results["fund_rank_5day"] = probe("fund_rank_5day", lambda: ak.stock_individual_fund_flow_rank(indicator="5日"))
results["fund_industrial"] = probe("fund_industrial", lambda: ak.stock_fund_flow_industrial(symbol="即时"))
results["fund_concept"] = probe("fund_concept", lambda: ak.stock_fund_flow_concept(symbol="即时"))
results["fund_main"] = probe("fund_main", lambda: ak.stock_main_fund_flow())
results["individual_flow"] = probe("individual_flow_600519", lambda: ak.stock_individual_fund_flow(stock="600519", market="sh"))

print("RESULT=" + json.dumps(results))
