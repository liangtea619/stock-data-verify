"""探测东财「板块逐日资金流」新接口：字段、日期范围、可批量性。"""
import traceback
from datetime import datetime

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
            print("HEAD", df.head(3).to_dict("records"), flush=True)
            print("TAIL", df.tail(6).to_dict("records"), flush=True)
    except Exception as e:
        print("FAIL", type(e).__name__, str(e)[:400], flush=True)
        traceback.print_exc(limit=1)


def main():
    print("TIME", datetime.now().isoformat(), "akshare", ak.__version__, flush=True)
    for fn in ("stock_fund_flow_sector_hist_em", "stock_fund_flow_sector_rank_em",
               "stock_fund_flow_industry_ths", "stock_fund_flow_concept_ths"):
        print("HAS", fn, hasattr(ak, fn), flush=True)
    try:
        print("INFO hist", ak.interface_info("stock_fund_flow_sector_hist_em"), flush=True)
    except Exception as e:
        print("INFO hist FAIL", e, flush=True)
    try:
        print("INFO rank", ak.interface_info("stock_fund_flow_sector_rank_em"), flush=True)
    except Exception as e:
        print("INFO rank FAIL", e, flush=True)

    show("rank_em(今日, 行业资金流)", lambda: ak.stock_fund_flow_sector_rank_em(indicator="今日", sector_type="行业资金流"))
    show("rank_em(5日, 行业资金流)", lambda: ak.stock_fund_flow_sector_rank_em(indicator="5日", sector_type="行业资金流"))
    show("rank_em(今日, 概念资金流)", lambda: ak.stock_fund_flow_sector_rank_em(indicator="今日", sector_type="概念资金流"))
    for sym in ("半导体", "银行", "汽车零部件", "人工智能"):
        show(f"hist_em({sym})", lambda sym=sym: ak.stock_fund_flow_sector_hist_em(symbol=sym))


if __name__ == "__main__":
    main()
