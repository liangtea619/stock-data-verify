"""探查2：涨停题材原因接口 + 龙虎榜个股席位明细的正确调用方式。"""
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
        print(f"[{name}] OK rows={len(df)} cols={cols}")
        print(f"[{name}] sample={json.dumps(df.head(3).to_dict('records'), ensure_ascii=False, default=str)[:1600]}")
        return True
    except Exception as e:
        print(f"[{name}] FAIL {type(e).__name__}: {str(e)[:400]}")
        return False


# 列出所有相关接口名
allnames = [n for n in dir(ak) if any(k in n for k in ("zt_pool", "ztb", "reason", "lhb", "limit_up", "涨停"))]
print("ALLNAMES=" + json.dumps(allnames))

# 涨停池本身完整字段（看是否含原因）
probe("zt_pool_em", lambda: ak.stock_zt_pool_em(date=DATE))

# 龙虎榜：个股席位明细，用代码试几种调用
probe("lhb_detail_code", lambda: ak.stock_lhb_stock_detail_em(symbol="002642", date=DATE))
probe("lhb_detail_code_node", lambda: ak.stock_lhb_stock_detail_em(symbol="002642"))
# 游资/机构统计类
probe("lhb_traderstatistic", lambda: ak.stock_lhb_traderstatistic_em())
probe("lhb_stock_statistic", lambda: ak.stock_lhb_stock_statistic_em(symbol=DATE))
probe("lhb_jgmmtj", lambda: ak.stock_lhb_jgmmtj_em())
