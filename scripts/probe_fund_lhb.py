"""临时探查：龙虎榜 / 资金流向（akshare 1.20.45 新接口名）在海外 runner 的可用性。"""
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
        print(f"[{name}] OK rows={len(df)} cols={list(df.columns)[:16]} elapsed={time.time()-t0:.1f}s")
        print(f"[{name}] sample={json.dumps(df.head(2).to_dict('records'), ensure_ascii=False, default=str)[:800]}")
        return True
    except Exception as e:
        print(f"[{name}] FAIL {type(e).__name__}: {str(e)[:400]}")
        return False


results = {}
results["lhb_detail"] = probe("lhb_detail", lambda: ak.stock_lhb_detail_em(start_date=DATE, end_date=DATE))
results["fund_rank_today"] = probe("fund_rank_today", lambda: ak.stock_fund_flow_individual_rank_em(indicator="今日"))
results["fund_rank_5day"] = probe("fund_rank_5day", lambda: ak.stock_fund_flow_individual_rank_em(indicator="5日"))
results["fund_industry"] = probe("fund_industry", lambda: ak.stock_fund_flow_industry_ths(symbol="即时"))
results["fund_concept"] = probe("fund_concept", lambda: ak.stock_fund_flow_concept_ths(symbol="即时"))
results["fund_main"] = probe("fund_main", lambda: ak.stock_fund_flow_main_em())
results["individual_flow"] = probe("individual_flow_600519", lambda: ak.stock_fund_flow_individual_hist_em(symbol="600519"))

print("RESULT=" + json.dumps(results))
