"""探查：涨停原因 + 龙虎榜营业部席位接口在海外 runner 的可用性（akshare 1.20.45+）。"""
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
        cols = list(df.columns)
        print(f"[{name}] OK rows={len(df)} cols={cols[:20]} elapsed={time.time()-t0:.1f}s")
        print(f"[{name}] sample={json.dumps(df.head(3).to_dict('records'), ensure_ascii=False, default=str)[:1200]}")
        return True
    except Exception as e:
        print(f"[{name}] FAIL {type(e).__name__}: {str(e)[:400]}")
        return False


# 先列出所有可能相关的接口名是否存在
candidates = [
    "stock_zt_pool_reason_em", "stock_zt_pool_strong_em", "stock_zt_pool_em",
    "stock_lhb_stock_detail_em", "stock_lhb_stock_detail_sina", "stock_lhb_detail_em",
    "stock_lhb_jgdetail_em", "stock_lhb_jgmmtj_em", "stock_lhb_hyyyb_em",
    "stock_lhb_acted_stock_em", "stock_lhb_active_broker", "stock_lhb_traderstatistic_em",
    "stock_lhb_stock_statistic_em", "stock_lhb_detail_daily_sina",
]
print("EXISTS=" + json.dumps({n: hasattr(ak, n) for n in candidates}))

results = {}
# 涨停原因池
if hasattr(ak, "stock_zt_pool_reason_em"):
    results["zt_reason"] = probe("zt_reason", lambda: ak.stock_zt_pool_reason_em(date=DATE))
if hasattr(ak, "stock_zt_pool_strong_em"):
    results["zt_strong"] = probe("zt_strong", lambda: ak.stock_zt_pool_strong_em(date=DATE))

# 龙虎榜：个股营业部买卖明细（核心）
if hasattr(ak, "stock_lhb_stock_detail_em"):
    results["lhb_stock_detail"] = probe(
        "lhb_stock_detail",
        lambda: ak.stock_lhb_stock_detail_em(symbol="银宝山新", date=DATE),
    )
# 活跃营业部
if hasattr(ak, "stock_lhb_hyyyb_em"):
    results["lhb_hyyyb"] = probe("lhb_hyyyb", lambda: ak.stock_lhb_hyyyb_em())
# 营业部上榜股票明细
if hasattr(ak, "stock_lhb_acted_stock_em"):
    results["lhb_acted"] = probe(
        "lhb_acted",
        lambda: ak.stock_lhb_acted_stock_em(symbol="东方财富拉萨东环路第二证券营业部"),
    )
# 机构买卖明细
if hasattr(ak, "stock_lhb_jgdetail_em"):
    results["lhb_jgdetail"] = probe("lhb_jgdetail", lambda: ak.stock_lhb_jgdetail_em(symbol=DATE))

print("RESULT=" + json.dumps(results))
