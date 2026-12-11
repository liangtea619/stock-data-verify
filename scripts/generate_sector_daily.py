"""生成「近 5 交易日逐日板块资金流动」sector_daily.json。

背景：同花顺多周期接口（即时/3日/5日/10日/20日）返回的是各自**独立区间口径**，
不是逐日累加（实测今日流入可能大于近3日流入），因此**不能用区间差分反推逐日**。
本脚本改用东方财富板块历史资金流 daykline 接口，直接取逐日主力净额，再按日汇总出
「当日净流入板块合计 / 当日净流出板块合计 / 全市场净额」，实现真正的每日资金流动统计。

东财 push2.eastmoney.com 的 clist 接口在海外 runner 上被 502 限流，AkShare 新版
stock_fund_flow_sector_hist_em 会先走 clist 拿板块代码因而不可用；故这里直连
push2his.eastmoney.com 的 daykline，并用本地静态映射 scripts/em_board_codes.json 查 BK 代码。

单位：接口返回「元」，统一 /1e8 转成「亿元」。
"""
from __future__ import annotations

import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "sector_daily.json"
CODES = ROOT / "scripts" / "em_board_codes.json"
HISTORY = ROOT / "data" / "history.json"
BEIJING = timezone(timedelta(hours=8))
YI = 1e8
DAYS = 5
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
URL = ("https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
       "?lmt=0&klt=101&fields1=f1,f2,f3,f7"
       "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65&secid=90.{}")


def log(msg: str) -> None:
    print(f"[{datetime.now(BEIJING):%H:%M:%S}] {msg}", flush=True)


def r2(v):
    try:
        f = float(v) / YI
        return round(f if f == f else 0.0, 2)
    except (TypeError, ValueError):
        return 0.0


def fetch(code: str):
    url = URL.format(code)
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            raw = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace")
            d = json.loads(raw)
            kl = (d.get("data") or {}).get("klines") or []
            if not kl:
                return None
            rows = []
            for line in kl[-40:]:  # 只需要最近若干交易日
                p = line.split(",")
                if len(p) < 13:
                    continue
                date = p[0].replace("-", "")
                rows.append({
                    "date": date,
                    # f52 主力 / f53 小单 / f54 中单 / f55 大单 / f56 超大单
                    "net": r2(p[1]),
                    "big": r2(p[4]),
                    "super": r2(p[5]),
                    "chg": _pct(p[12]),
                })
            return rows
        except Exception:
            if attempt < 2:
                time.sleep(1.2)
    return None


def _pct(v):
    try:
        f = float(v)
        return round(f if f == f else 0.0, 2)
    except (TypeError, ValueError):
        return 0.0


def base_days() -> list[str]:
    """优先用 history.json 的真实交易日；没有时按自然日剔除周末兜底。"""
    try:
        d = json.loads(HISTORY.read_text(encoding="utf-8"))
        days = [x for x in d.get("days", []) if isinstance(x, str) and len(x) == 8]
        if len(days) >= DAYS:
            return days[-DAYS:]
    except Exception:
        pass
    out = []
    cur = datetime.now(BEIJING)
    while len(out) < DAYS:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y%m%d"))
        cur -= timedelta(days=1)
    return sorted(out)


def main() -> int:
    codes = json.loads(CODES.read_text(encoding="utf-8"))
    days = base_days()
    log(f"基准交易日 {days}，待抓板块 {len(codes)} 个")

    # 并发抓逐日资金，控制并发避免东财限流
    results: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch, v["code"]): name for name, v in codes.items()}
        done = 0
        for f in as_completed(futs):
            name = futs[f]
            done += 1
            try:
                rows = f.result()
            except Exception:
                rows = None
            if rows:
                results[name] = rows
            if done % 80 == 0:
                log(f"  进度 {done}/{len(codes)}，成功 {len(results)}")
    log(f"抓取完成：成功 {len(results)} / {len(codes)} 个板块")

    try:
        old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    except Exception:
        old = {}
    if len(results) < 20:  # 大面积失败则保留旧文件，不把好数据清掉
        log("成功板块过少，沿用旧数据不覆盖")
        return 0

    # 按基准 5 个交易日对齐
    boards = {}
    for name, rows in results.items():
        by_date = {r["date"]: r for r in rows}
        aligned = [by_date.get(d) for d in days]
        if not any(aligned):
            continue
        meta = codes[name]
        boards[name] = {
            "code": meta["code"],
            "type": meta["type"],
            "net": [x["net"] if x else 0.0 for x in aligned],
            "big": [x["big"] if x else 0.0 for x in aligned],
            "super": [x["super"] if x else 0.0 for x in aligned],
            "chg": [x["chg"] if x else 0.0 for x in aligned],
        }

    # 每日资金流动汇总：净流入板块合计 / 净流出板块合计 / 差额
    market = []
    for i in range(len(days)):
        vals = [b["net"][i] for b in boards.values() if len(b["net"]) > i]
        inflow = round(sum(v for v in vals if v > 0), 2)
        outflow = round(-sum(v for v in vals if v < 0), 2)
        market.append({"in": inflow, "out": outflow, "net": round(inflow - outflow, 2)})

    data = {
        "generatedAt": datetime.now(BEIJING).isoformat(timespec="seconds"),
        "tradeDate": days[-1],
        "days": days,
        "source": "东财板块历史资金流 · 主力净额（亿元，逐日真实值，非区间差分）",
        "boards": boards,
        "market": market,
        "boardCount": len(boards),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(OUT)
    log(f"DONE: {OUT.name} size={OUT.stat().st_size} boards={len(boards)} "
        f"market={[(d, m['net']) for d, m in zip(days, market)]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
