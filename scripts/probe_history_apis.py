"""探测「近几日涨停 / 板块资金历史」可用接口与字段（GitHub runner 上运行）。"""
import traceback
from datetime import datetime, timedelta

import akshare as ak
import pandas as pd

pd.set_option("display.max_columns", 40)
pd.set_option("display.width", 260)


def show(name, fn):
    print("=" * 70, flush=True)
    print("CALL", name, flush=True)
    try:
        df = fn()
        print("shape", None if df is None else df.shape, flush=True)
        if df is not None and len(df):
            print("columns", list(df.columns), flush=True)
            print(df.head(3).to_string(), flush=True)
    except Exception as e:
        print("FAIL", type(e).__name__, str(e)[:300], flush=True)
        traceback.print_exc(limit=1)


def main():
    # 1) 涨停池按日期回溯
    for back in (0, 1, 2, 3, 6):
        d = (datetime.now() - timedelta(days=back)).strftime("%Y%m%d")
        show(f"stock_zt_pool_em({d})", lambda d=d: ak.stock_zt_pool_em(date=d))

    # 2) 东财板块资金排行（多周期）
    for ind in ("今日", "3日", "5日", "10日"):
        show(
            f"stock_sector_fund_flow_rank({ind}, 行业资金流)",
            lambda ind=ind: ak.stock_sector_fund_flow_rank(indicator=ind, sector_type="行业资金流"),
        )

    # 3) 东财单板块历史资金流
    for sym in ("半导体", "银行", "汽车零部件"):
        show(f"stock_sector_fund_flow_hist({sym})", lambda sym=sym: ak.stock_sector_fund_flow_hist(symbol=sym))

    # 4) 同花顺行业资金流多周期排行
    for sym in ("即时", "3日排行", "5日排行", "10日排行", "20日排行"):
        show(f"stock_fund_flow_industry_ths({sym})", lambda sym=sym: ak.stock_fund_flow_industry_ths(symbol=sym))

    # 5) 同花顺概念资金流多周期排行
    for sym in ("即时", "3日排行", "5日排行"):
        show(f"stock_fund_flow_concept_ths({sym})", lambda sym=sym: ak.stock_fund_flow_concept_ths(symbol=sym))

    # 6) 东财概念板块历史
    show("stock_sector_fund_flow_hist(人工智能)", lambda: ak.stock_sector_fund_flow_hist(symbol="人工智能"))


if __name__ == "__main__":
    main()
