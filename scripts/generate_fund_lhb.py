"""生成全市场资金流 + 龙虎榜数据 flow.json（akshare 1.20.45+ 新接口名）。

数据源均为盘后静态数据，交易日 15:40 之后由 GitHub Actions 定时更新。
失败时保留旧文件不覆盖，避免 CDN 上的数据回退到空。
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from trade_calendar import latest_trade_date

import akshare as ak
import pandas as pd

OUT = Path(__file__).resolve().parent.parent / "data" / "flow.json"
BEIJING = timezone(timedelta(hours=8))


def num(v, digits=3):
    """安全转数值：NaN/None -> 0.0，元转亿元。"""
    if v is None:
        return 0.0
    try:
        f = float(v)
        if pd.isna(f):
            return 0.0
        return round(f / 1e8, digits)
    except (ValueError, TypeError):
        return 0.0


def pct(v):
    if v is None:
        return 0.0
    try:
        f = float(v)
        return 0.0 if pd.isna(f) else round(f, 2)
    except (ValueError, TypeError):
        return 0.0


def num_yi(v, digits=3):
    """板块资金流专用：akshare 同花顺行业/概念接口的「流入/流出/净额」列名源自
    「XX(亿)」，单位已是亿元，不能再除以 1e8（否则 round 3 位后全变 0）。"""
    if v is None:
        return 0.0
    try:
        f = float(v)
        return 0.0 if pd.isna(f) else round(f, digits)
    except (ValueError, TypeError):
        return 0.0


def log(msg):
    print(f"[{datetime.now(BEIJING).strftime('%H:%M:%S')}] {msg}", flush=True)


def fetch(name, func, retries=3):
    for attempt in range(retries + 1):
        t0 = time.time()
        try:
            df = func()
            if df is None or len(df) == 0:
                raise RuntimeError("empty dataframe")
            log(f"{name}: rows={len(df)} elapsed={time.time()-t0:.1f}s")
            return df
        except Exception as e:
            log(f"{name}: attempt {attempt+1} FAIL {type(e).__name__}: {str(e)[:200]}")
            if attempt == retries:
                raise
            time.sleep(8)


def today_flow():
    df = fetch("fund_rank_today", lambda: ak.stock_fund_flow_individual_rank_em(indicator="今日"))
    result = {}
    for r in df.to_dict("records"):
        code = str(r.get("代码", "")).strip()
        if not code:
            continue
        result[code] = {
            "net": num(r.get("今日主力净流入-净额")),
            "pct": pct(r.get("今日主力净流入-净占比")),
            "super": num(r.get("今日超大单净流入-净额")),
            "big": num(r.get("今日大单净流入-净额")),
            "mid": num(r.get("今日中单净流入-净额")),
            "small": num(r.get("今日小单净流入-净额")),
            "chg": pct(r.get("今日涨跌幅")),
        }
    return result


def five_day_flow():
    df = fetch("fund_rank_5day", lambda: ak.stock_fund_flow_individual_rank_em(indicator="5日"))
    result = {}
    for r in df.to_dict("records"):
        code = str(r.get("代码", "")).strip()
        if not code:
            continue
        result[code] = {
            "net": num(r.get("5日主力净流入-净额")),
            "pct": pct(r.get("5日主力净流入-净占比")),
            "chg": pct(r.get("5日涨跌幅")),
        }
    return result


def lhb_today(trade_date):
    df = fetch("lhb_detail", lambda: ak.stock_lhb_detail_em(start_date=trade_date, end_date=trade_date))
    rows = []
    for r in df.to_dict("records"):
        rows.append({
            "code": str(r.get("代码", "")).strip(),
            "name": str(r.get("名称", "")).strip(),
            "date": str(r.get("上榜日", ""))[:10],
            "reason": str(r.get("解读", "")).strip(),
            "close": pct(r.get("收盘价")),
            "chg": pct(r.get("涨跌幅")),
            "net": num(r.get("龙虎榜净买额")),
            "buy": num(r.get("龙虎榜买入额")),
            "sell": num(r.get("龙虎榜卖出额")),
            "netPct": pct(r.get("净买额占总成交比")),
            "turnover": pct(r.get("换手率")),
            "floatCap": num(r.get("流通市值")),
        })
    return rows


def sector_flow(name, func):
    df = fetch(name, func)
    rows = []
    for r in df.to_dict("records"):
        rows.append({
            "name": str(r.get("行业", "")).strip(),
            "chg": pct(r.get("行业-涨跌幅")),
            "in": num_yi(r.get("流入资金")),
            "out": num_yi(r.get("流出资金")),
            "net": num_yi(r.get("净额")),
            "count": int(r.get("公司家数") or 0),
            "leader": str(r.get("领涨股", "")).strip(),
            "leaderChg": pct(r.get("领涨股-涨跌幅")),
        })
    return rows


def main():
    trade_date = latest_trade_date()
    log(f"trade_date={trade_date}")

    # 任一数据源失败（东财接口常被反爬/限流返回非 JSON）时不覆盖旧文件：
    # 半份新数据比一份完整的旧数据更危险；正常退出让 workflow 不标红，由 App 侧「昨日数据」提示兜底。
    try:
        today = today_flow()
        five = five_day_flow()
        lhb = lhb_today(trade_date)
        industry = sector_flow("fund_industry", lambda: ak.stock_fund_flow_industry_ths(symbol="即时"))
        concept = sector_flow("fund_concept", lambda: ak.stock_fund_flow_concept_ths(symbol="即时"))
    except Exception as e:
        log(f"ABORT: 数据源不完整（{type(e).__name__}: {str(e)[:120]}），保留现有 flow.json 不覆盖")
        return

    # 合并：只保留今日或5日有数据的股票
    stocks = {}
    for code in set(today) | set(five):
        t = today.get(code, {})
        f = five.get(code, {})
        stocks[code] = {
            "t": t,  # today: net/pct/super/big/mid/small/chg
            "f": f,  # five-day: net/pct/chg
        }

    # 龙虎榜按净买额降序
    lhb.sort(key=lambda x: x["net"], reverse=True)
    industry.sort(key=lambda x: x["net"], reverse=True)
    concept.sort(key=lambda x: x["net"], reverse=True)

    data = {
        "generatedAt": datetime.now(BEIJING).isoformat(timespec="seconds"),
        "tradeDate": trade_date,
        "count": len(stocks),
        "stocks": stocks,
        "lhb": lhb,
        "industry": industry,
        "concept": concept,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(OUT)
    log(f"DONE: {OUT.name} size={OUT.stat().st_size} stocks={len(stocks)} lhb={len(lhb)}")


if __name__ == "__main__":
    main()
