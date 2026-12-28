"""生成全市场资金流 + 龙虎榜数据 flow.json（akshare 1.20.45+ 新接口名）。

数据源均为盘后静态数据，交易日 15:40 之后由 GitHub Actions 定时更新。
失败时保留旧文件不覆盖，避免 CDN 上的数据回退到空。
"""
import json
import os
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from trade_calendar import latest_trade_date

import akshare as ak
import pandas as pd

# 东财 push2 个股资金流榜在本项目 runner 出口上被稳定反爬：akshare 的
# stock_fund_flow_individual_rank_em 不带浏览器 headers 且要翻 56 页，必失败。
# 实测：带 UA headers 的第 1 页 pz=100 稳定成功，第 2 页起被限流。
# App「资金流入 Top」只展示前 30 只，故只取第 1 页 Top100 即可，彻底绕开翻页限流。
# 东财 push2 有多个等价接入域名，限流按域名+IP 计。轮换可分散配额。
_PUSH2_HOSTS = [
    "https://push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
    "https://82.push2.eastmoney.com",
    "https://48.push2.eastmoney.com",
    "https://29.push2.eastmoney.com",
]
_PUSH2_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_PUSH2_HEADERS = {"User-Agent": _PUSH2_UA, "Referer": "https://data.eastmoney.com/"}
_PUSH2_UT = "b2884a393a59ad64002292a3e90d46a5"
# 与 akshare stock_fund_flow_individual_rank_em 相同的股票池过滤串
_PUSH2_FS = (
    "m:0+t:6+f:!2,m:0+t:13+f:!2,m:0+t:80+f:!2,"
    "m:1+t:2+f:!2,m:1+t:23+f:!2,m:0+t:7+f:!2,m:1+t:3+f:!2"
)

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


def _push2_top(name, fid, fields):
    """直连 push2 clist 取第 1 页 Top100 原始 diff（带 headers，单页不翻页）。

    多域名轮换 + 递增退避，分散东财按域名+IP 的限流配额。
    全部失败抛异常，由 main 的 ABORT 逻辑兜底（保留旧文件 + workflow 标红）。
    """
    path = (
        f"/api/qt/clist/get?fid={fid}&po=1&pz=100&pn=1&np=1"
        f"&fltt=2&invt=2&ut={_PUSH2_UT}&fs={_PUSH2_FS}&fields={fields}"
    )
    hosts = _PUSH2_HOSTS[:]
    random.shuffle(hosts)
    last = None
    for attempt in range(8):
        host = hosts[attempt % len(hosts)]
        headers = dict(_PUSH2_HEADERS)
        headers["User-Agent"] = random.choice([
            _PUSH2_UA,
            _PUSH2_UA.replace("Chrome/124.0.0.0", "Chrome/122.0.0.0"),
            _PUSH2_UA.replace("Chrome/124.0.0.0", "Chrome/120.0.0.0"),
        ])
        t0 = time.time()
        try:
            import http_guard as guard
            guard.wait_domain(host)
            r = requests.get(host + path, headers=headers, timeout=20)
            if r.status_code in (429, 403, 503):
                guard.cooldown_domain(
                    host,
                    guard.COOLDOWN_ON_403 if r.status_code == 403 else guard.COOLDOWN_ON_429,
                )
                raise RuntimeError(f"HTTP {r.status_code} rate limited")
            j = r.json()
            diff = (j.get("data") or {}).get("diff") or []
            if j.get("rc") != 0 or not diff:
                raise RuntimeError(f"rc={j.get('rc')} diff={len(diff)}")
            log(f"{name}: rows={len(diff)} via={host} elapsed={time.time()-t0:.1f}s")
            return diff
        except Exception as e:
            last = e
            log(f"{name}: attempt {attempt+1} {host} FAIL {type(e).__name__}: {str(e)[:80]}")
            # 部分 runner 出口上 requests 会被东财直接断开（RemoteDisconnected / 空响应），
            # 换 curl 的 TLS/HTTP 栈同一 host 再试一次，成功即返回。
            out = _curl_text(host + path, headers)
            if out.startswith("{"):
                try:
                    j = json.loads(out)
                    diff = (j.get("data") or {}).get("diff") or []
                    if j.get("rc") == 0 and diff:
                        log(f"{name}: rows={len(diff)} via={host} (curl) elapsed={time.time()-t0:.1f}s")
                        return diff
                except Exception:
                    pass
            if attempt < 7:
                time.sleep(8 + attempt * 3 + random.uniform(0, 2))
    raise last


def _curl_text(url, headers):
    """curl 兜底请求：部分出口上 requests 连接被对端直接关闭，curl 仍可正常握手。"""
    import subprocess
    try:
        r = subprocess.run(
            [
                "curl", "-sS", "--max-time", "15", "--compressed",
                "-H", f"User-Agent: {headers.get('User-Agent', _PUSH2_UA)}",
                "-H", f"Referer: {headers.get('Referer', 'https://data.eastmoney.com/')}",
                url,
            ],
            capture_output=True, text=True, timeout=20,
        )
        return (r.stdout or "").strip()
    except Exception:
        return ""


def today_flow():
    # 字段映射来自 akshare.stock_fund_flow_individual_rank_em(indicator="今日")
    diff = _push2_top(
        "fund_rank_today", "f62",
        "f12,f14,f2,f3,f62,f184,f66,f69,f72,f75,f78,f81,f84,f87",
    )
    result = {}
    for r in diff:
        code = str(r.get("f12", "")).strip()
        if not code:
            continue
        result[code] = {
            "net": num(r.get("f62")),       # 今日主力净流入-净额（元→亿）
            "pct": pct(r.get("f184")),      # 今日主力净流入-净占比
            "super": num(r.get("f66")),     # 超大单净额
            "big": num(r.get("f72")),       # 大单净额
            "mid": num(r.get("f78")),       # 中单净额
            "small": num(r.get("f84")),     # 小单净额
            "chg": pct(r.get("f3")),        # 今日涨跌幅
        }
    return result


def five_day_flow():
    # 字段映射来自 akshare.stock_fund_flow_individual_rank_em(indicator="5日")
    diff = _push2_top(
        "fund_rank_5day", "f164",
        "f12,f14,f2,f109,f164,f165",
    )
    result = {}
    for r in diff:
        code = str(r.get("f12", "")).strip()
        if not code:
            continue
        result[code] = {
            "net": num(r.get("f164")),      # 5日主力净流入-净额
            "pct": pct(r.get("f165")),      # 5日主力净流入-净占比
            "chg": pct(r.get("f109")),      # 5日涨跌幅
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

    # 任一数据源失败时不覆盖旧文件（半份新数据比完整旧数据更危险）。
    # 关键：必须以非零退出码让 workflow 标红——此前 return 静默成功，导致
    # workflow 显示 success 但数据停留在旧交易日，形成「假成功 + 静默滞后」，
    # 只能靠 App 本机体检才发现（2026-12-12 踩过）。真实失败必须显性告警。
    try:
        today = today_flow()
        five = five_day_flow()
        lhb = lhb_today(trade_date)
        industry = sector_flow("fund_industry", lambda: ak.stock_fund_flow_industry_ths(symbol="即时"))
        concept = sector_flow("fund_concept", lambda: ak.stock_fund_flow_concept_ths(symbol="即时"))
    except Exception as e:
        log(f"ABORT: 数据源不完整（{type(e).__name__}: {str(e)[:120]}），保留现有 flow.json 不覆盖")
        raise SystemExit(2)  # 非零退出 → workflow 标红，不再假装成功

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
