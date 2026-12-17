#!/usr/bin/env python3
"""生成近 20 交易日「板块概念资金 + 涨跌停数量/个股/原因」聚合数据集。

设计目标（按用户给的抓取优先级）：
  1) 板块/概念优先：近 20 交易日逐日资金净额（东财真实逐日值）+ 20 日区间流入/流出
     （同花顺区间口径），并按行业/概念聚合涨停、跌停数量与个股原因；
  2) 个股详情不批量抓：这里只复用已经抓到的涨停池精简字段，不请求 5000+ 只个股详情。

输入：
  data/sector_daily.json    20 日逐日板块资金（generate_sector_daily.py）
  data/history.json         20 日涨停池逐日明细 + 板块区间资金（generate_history.py）
  data/zt_reason_history.json（本脚本维护）逐日涨停原因标签 / 跌停池
输出：
  data/board_20d.json       App「板块资金·涨跌停」页
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BJ = timezone(timedelta(hours=8))
THS_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://data.10jqka.com.cn/",
}
THS_FIELDS = "199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004"
DT_URL = ("https://push2ex.eastmoney.com/getTopicDTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
          "&dpt=wz.ztzt&Pageindex=0&pagesize=10000&sort=zdp%3Adesc&date={date}")
MAX_STOCKS_PER_BOARD = 60


def log(msg: str) -> None:
    print(f"[{datetime.now(BJ):%H:%M:%S}] {msg}", flush=True)


def load(name: str, default):
    try:
        return json.loads((DATA / name).read_text(encoding="utf-8"))
    except Exception:
        return default


def atomic_write(name: str, payload: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    target = DATA / name
    tmp = DATA / (name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(target)


def http_get(url: str, headers: dict, timeout: int = 15) -> str:
    try:
        req = urllib.request.Request(url, headers=headers)
        return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")
    except Exception:
        # curl 的 TLS 指纹在部分网络更稳定
        return subprocess.run(["curl", "-s", "--max-time", str(timeout + 3), url],
                              capture_output=True, text=True, timeout=timeout + 5).stdout


def seal_time(v) -> str:
    s = str(v or "").strip()
    if s.isdigit():
        s = s.zfill(6)
        return f"{s[:2]}:{s[2:4]}:{s[4:]}"
    return s


def fetch_ths_reasons(date: str) -> list[dict]:
    """同花顺涨停池：按 date 取原因标签。历史日期可用，逐日缓存避免重复请求。"""
    url = ("https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool?"
           + urllib.parse.urlencode({
               "page": 1, "limit": 200, "field": THS_FIELDS,
               "filter": "HS,GEM2STAR", "order_field": "330324", "order_type": 0,
               "date": date,
           }))
    try:
        data = json.loads(http_get(url, THS_UA))
        if data.get("status_code") != 0:
            return []
        items = (data.get("data") or {}).get("info") or []
        out = []
        for item in items:
            code = str(item.get("code") or "").zfill(6)
            if not code.isdigit():
                continue
            reasons = []
            for part in str(item.get("reason_type") or "").replace("＋", "+").split("+"):
                tag = part.strip()
                if tag and tag not in reasons:
                    reasons.append(tag)
            out.append({
                "code": code,
                "name": str(item.get("name") or "").strip(),
                "reason": "、".join(reasons),
                "reasons": reasons,
                "highDays": str(item.get("high_days") or "").strip(),
            })
        return out
    except Exception as exc:  # noqa: BLE001
        log(f"  同花顺 {date} 原因抓取失败：{type(exc).__name__}")
        return []


def fetch_dt_latest() -> tuple[str, list[dict]]:
    """东财跌停池只提供近期日期（传历史 date 也返回当日），按 qdate 归属。"""
    try:
        data = json.loads(http_get(DT_URL.format(date=datetime.now(BJ).strftime("%Y%m%d")),
                                   {"User-Agent": "Mozilla/5.0"})).get("data") or {}
        day = str(data.get("qdate") or "")
        rows = []
        for x in data.get("pool") or []:
            code = str(x.get("c") or "").zfill(6)
            if not code.isdigit() or code == "000000":
                continue
            rows.append({
                "code": code,
                "name": str(x.get("n") or "").strip(),
                "industry": str(x.get("hybk") or "").strip(),
                "price": round(float(x.get("p") or 0) / 1000, 2),
                "changePct": round(float(x.get("zdp") or 0), 2),
                "reason": str(x.get("hybk") or "").strip(),  # 跌停池无原因标签，行业兜底
                "firstSeal": seal_time(x.get("fbt")),
            })
        return day, rows
    except Exception as exc:  # noqa: BLE001
        log(f"  跌停池抓取失败：{type(exc).__name__}")
        return "", []


def main() -> int:
    sector = load("sector_daily.json", {})
    history = load("history.json", {})
    days = [d for d in (sector.get("days") or history.get("days") or []) if len(d) == 8][-20:]
    if not days:
        log("没有可用的交易日列表，保留原数据")
        return 0
    trade_date = days[-1]

    reason_hist = load("zt_reason_history.json", {})
    reasons_by_day: dict[str, list[dict]] = reason_hist.get("days") or {}
    dt_by_day: dict[str, list[dict]] = reason_hist.get("dtDays") or {}

    # 逐日补抓涨停原因：只请求缺失的日期，失败下次再补，不阻断榜单生成
    missing = [d for d in days if d not in reasons_by_day]
    for i, day in enumerate(missing):
        rows = fetch_ths_reasons(day)
        if rows:
            reasons_by_day[day] = rows
            log(f"  原因 {day}: {len(rows)} 只（{i + 1}/{len(missing)}）")
        time.sleep(0.35)
    # 跌停池按实际 qdate 入库（接口本身只给近期）
    dt_day, dt_rows = fetch_dt_latest()
    if dt_day and dt_rows:
        dt_by_day[dt_day] = dt_rows
        log(f"  跌停 {dt_day}: {len(dt_rows)} 只")

    reason_hist = {
        "generatedAt": datetime.now(BJ).isoformat(timespec="seconds"),
        "source": "同花顺涨停池 reason_type（逐日） + 东财跌停股池（近期）",
        "days": {d: reasons_by_day[d] for d in sorted(set(days) | set(reasons_by_day)) if d in reasons_by_day},
        "dtDays": {d: dt_by_day[d] for d in sorted(set(days) | set(dt_by_day)) if d in dt_by_day},
    }
    atomic_write("zt_reason_history.json", reason_hist)

    zt_by_day: dict[str, list[dict]] = history.get("zt") or {}
    sector_stats: dict[str, dict] = history.get("sectorStats") or {}
    sector_boards: dict[str, dict] = sector.get("boards") or {}

    def flow_of(name: str, btype: str) -> dict:
        stat = sector_stats.get(name) or {}
        periods = stat.get("periods") or []
        p = next((x for x in periods if x.get("label") == "近20日"), None)
        if p is None and periods:
            p = periods[-1]
        daily = sector_boards.get(name) or {}
        net = daily.get("net") or []
        valid = daily.get("valid") or []
        net20 = [float(net[i]) if i < len(net) else 0.0 for i in range(len(days))]
        mask = []
        for i in range(len(days)):
            if i < len(valid):
                mask.append(bool(valid[i]))
            else:
                mask.append(i < len(net) and net20[i] != 0.0)
        return {
            "in": round(float((p or {}).get("inflow") or 0), 2),
            "out": round(float((p or {}).get("outflow") or 0), 2),
            "net": round(float((p or {}).get("net") or sum(net20)), 2),
            "chg": round(float((p or {}).get("chg") or 0), 2),
            "dailyNet": [round(v, 2) for v in net20],
            "flowMask": mask,
            "code": daily.get("code") or "",
            "type": daily.get("type") or btype,
        }

    def brief_stock(code: str, name: str, date: str, reason: str, detail: dict | None = None) -> dict:
        d = detail or {}
        return {
            "code": code, "name": name or d.get("name", ""), "date": date,
            "reason": reason, "streak": int(d.get("streak") or 1),
            "price": float(d.get("price") or 0), "amount": float(d.get("amount") or 0),
            "sealFunds": float(d.get("sealFunds") or 0), "broken": int(d.get("broken") or 0),
            "firstSeal": d.get("firstSeal") or "",
        }

    # 名称 -> (类型, 涨停个股、跌停个股)
    industry_zt: dict[str, list[dict]] = defaultdict(list)
    concept_zt: dict[str, list[dict]] = defaultdict(list)
    for day in days:
        details = {r["code"]: r for r in (zt_by_day.get(day) or [])}
        for code, r in details.items():
            industry_zt[r.get("industry") or "其他"].append(
                brief_stock(code, r.get("name", ""), day, r.get("industry") or "其他", r))
        for r in reasons_by_day.get(day, []):
            code = r["code"]
            detail = details.get(code)
            for tag in r.get("reasons") or ([r["reason"]] if r.get("reason") else []):
                concept_zt[tag].append(brief_stock(code, r.get("name", ""), day, tag, detail))

    industry_dt: dict[str, list[dict]] = defaultdict(list)
    for day, rows in dt_by_day.items():
        for r in rows:
            industry_dt[r.get("industry") or "其他"].append(
                brief_stock(r["code"], r.get("name", ""), day, r.get("reason", ""), r))

    names: set[str] = set(sector_boards) | set(sector_stats) | set(industry_zt) | set(concept_zt) | set(industry_dt)
    boards: dict[str, dict] = {}
    for name in sorted(names):
        btype = (sector_boards.get(name) or {}).get("type") or (sector_stats.get(name) or {}).get("type") or "concept"
        zt = concept_zt.get(name, []) if btype == "concept" else industry_zt.get(name, [])
        dt = [] if btype == "concept" else industry_dt.get(name, [])
        zt_by_date = defaultdict(int)
        dt_by_date = defaultdict(int)
        for r in zt:
            zt_by_date[r["date"]] += 1
        for r in dt:
            dt_by_date[r["date"]] += 1
        zt.sort(key=lambda x: (x["date"], x["streak"], x["sealFunds"]), reverse=True)
        dt.sort(key=lambda x: (x["date"], x["price"]), reverse=True)
        # 行业板的「原因」取成分股最常出现的概念标签
        reason_count: dict[str, int] = {}
        if btype == "industry":
            for day in days:
                for r in reasons_by_day.get(day, []):
                    code = r["code"]
                    if any(x["code"] == code for x in zt):
                        for tag in r.get("reasons") or []:
                            reason_count[tag] = reason_count.get(tag, 0) + 1
        top_reasons = [k for k, _ in sorted(reason_count.items(), key=lambda x: -x[1])[:5]]
        flow = flow_of(name, btype)
        flow_days = sum(1 for v in flow["flowMask"] if v)
        # 只保留有资金数据或有明显涨停/跌停聚集的板块，避免 2000+ 个仅出现 1 次的原因标签
        if flow_days == 0 and len(zt) < 3 and not dt:
            continue
        boards[name] = {
            **flow,
            "flowDays": flow_days,
            "ztTotal": len(zt),
            "dtTotal": len(dt),
            "ztByDay": [zt_by_date.get(d, 0) for d in days],
            "dtByDay": [dt_by_date.get(d, 0) for d in days],
            "ztStocks": zt[:MAX_STOCKS_PER_BOARD],
            "dtStocks": dt[:MAX_STOCKS_PER_BOARD],
            "topReasons": top_reasons,
        }

    payload = {
        "generatedAt": datetime.now(BJ).isoformat(timespec="seconds"),
        "tradeDate": trade_date,
        "days": days,
        "source": "东财板块逐日资金 + 同花顺涨停原因 + 东财跌停股池 · 近 20 交易日",
        "boardCount": len(boards),
        "reasonDays": len(reasons_by_day),
        "dtDays": len(dt_by_day),
        "coverage": sector.get("coverage") or [],
        "complete": bool(sector.get("complete")),
        "boards": boards,
    }
    atomic_write("board_20d.json", payload)
    log(f"完成 board_20d.json：{len(boards)} 个板块，20 日窗口 {days[0]}~{days[-1]}，"
        f"涨停原因覆盖 {len(reasons_by_day)} 天，跌停 {len(dt_by_day)} 天")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
