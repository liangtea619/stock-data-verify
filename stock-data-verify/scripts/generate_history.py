"""生成近 N 交易日历史统计 history.json（供 App「近10日统计」页使用）。

三项能力：
  1) 近几日涨停个股：逐日回溯 ak.stock_zt_pool_em(date)，保留精简涨停明细；
  2) 个股最近涨停时间与次数：对逐日明细按代码聚合出 stockStats；
  3) 近日板块流入流出资金：ak.stock_fund_flow_{industry,concept}_ths 的
     即时 / 3日 / 5日 / 10日 / 20日 累计「流入资金·流出资金·净额」，
     并把每日「即时」快照累积进 sector / sectorConcept 形成逐日净额序列。

所有资金单位均为「亿元」（同花顺接口列名即「XX(亿)」，不可再 /1e8）。
失败时保留已有数据：任何单项接口挂了都只跳过该项，不覆盖掉已有完整文件。
"""
from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from trade_calendar import latest_trade_date

try:
    import akshare as ak
except ImportError:  # 直连东财接口为主，AkShare 仅作可选兜底
    ak = None

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "history.json"
BEIJING = timezone(timedelta(hours=8))
MAX_DAYS = 20
MAX_SNAPSHOT_DAYS = 20
YI = 1e8

# (展示标签, 同花顺 symbol, 天数) —— 行业全量，概念略少（接口 387 行较慢）
PERIODS = [
    ("今日", "即时", 1),
    ("近3日", "3日排行", 3),
    ("近5日", "5日排行", 5),
    ("近10日", "10日排行", 10),
    ("近20日", "20日排行", 20),
]
CONCEPT_PERIODS = [p for p in PERIODS if p[2] <= 10]


def log(msg: str) -> None:
    print(f"[{datetime.now(BEIJING):%H:%M:%S}] {msg}", flush=True)


def retry(fn, times=3, wait=2.0):
    last = None
    for i in range(times):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i < times - 1:
                log(f"  第 {i+1} 次失败 {type(exc).__name__}: {str(exc)[:80]}，重试")
                time.sleep(wait)
    raise last


def fnum(v, digits=2):
    try:
        f = float(v)
        return round(f if f == f else 0.0, digits)
    except (TypeError, ValueError):
        return 0.0


def fpct(v):
    """「14.50%」/ 14.5 / nan -> 14.5"""
    if isinstance(v, str):
        v = v.strip().rstrip("%").strip()
    return fnum(v)


def seal_time(v) -> str:
    s = str(v).strip()
    if len(s) == 6 and s.isdigit():
        return f"{s[:2]}:{s[2:4]}:{s[4:]}"
    return s


# ---------- 1. 逐日涨停回溯 ----------

ZT_EM_URL = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
             "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt%3Aasc&date={date}")
THS_ZT_URL = ("https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool?page=1&limit=200"
              "&field=199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004"
              "&filter=HS,GEM2STAR&order_field=330324&order_type=0&date={date}")
THS_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://data.10jqka.com.cn/"}


def dedup_rows(rows: list[dict]) -> list[dict]:
    """按代码去重：分页/重试拼接时东财偶发重复行与代码-名称错位，保留连板数更高的一条。"""
    best: dict[str, dict] = {}
    for r in rows:
        c = r["code"]
        if c not in best or r["streak"] > best[c]["streak"]:
            best[c] = r
    return sorted(best.values(), key=lambda x: x["firstSeal"])


def zt_rows_em(date: str) -> list[dict]:
    """直连东财涨停池（不经过 AkShare 分页），作为权威真值。失败返回 []。"""
    try:
        p = subprocess.run(["curl", "-s", "--max-time", "20", ZT_EM_URL.format(date=date)],
                           capture_output=True, text=True, timeout=25)
        j = json.loads(p.stdout)
        data = j.get("data") or {}
        pool = data.get("pool") or []
        tc = int(data.get("tc") or 0)
        if not pool or (tc and len(pool) < tc):
            return []
    except Exception as exc:  # noqa: BLE001
        log(f"  {date} 直连涨停池失败：{type(exc).__name__}")
        return []
    rows = []
    for x in pool:
        c = str(x.get("c", "")).strip().zfill(6)
        if len(c) != 6 or not c.isdigit() or c == "000000":
            continue
        zt = x.get("zttj") or {}
        fbt = str(int(x.get("fbt") or 0)).zfill(6)
        rows.append({
            "code": c,
            "name": str(x.get("n", "")).strip(),
            "industry": str(x.get("hybk", "")).strip(),
            "streak": int(x.get("lbc") or 1) or 1,
            "times": f"{zt.get('days', '')}/{zt.get('ct', '')}".strip("/"),
            "firstSeal": seal_time(fbt),
            "price": round(fnum(x.get("p")) / 1000, 2),   # 东财为价格×1000
            "amount": round(fnum(x.get("amount")) / YI, 2),
            "sealFunds": round(fnum(x.get("fund")) / YI, 2),
            "broken": int(fnum(x.get("zbc"), 0)),
        })
    dedup = dedup_rows(rows)
    # 东财偶发重复行，去重后少于官方 tc 即视为不完整，转 AkShare/同花顺兜底
    if tc and len(dedup) < tc:
        log(f"  {date} 东财涨停去重 {len(dedup)} < tc {tc}，转兜底源")
        return []
    return dedup


def zt_rows_ak(date: str) -> list[dict]:
    if ak is None:
        return []
    df = retry(lambda: ak.stock_zt_pool_em(date=date), times=2, wait=1.5)
    if df is None or df.empty or "代码" not in df.columns:
        return []
    rows = []
    for r in df.to_dict("records"):
        code = str(r.get("代码", "")).strip().zfill(6)
        if not code or code == "000000":
            continue
        rows.append({
            "code": code,
            "name": str(r.get("名称", "")).strip(),
            "industry": str(r.get("所属行业", "")).strip(),
            "streak": int(fnum(r.get("连板数"), 0)) or 1,
            "times": str(r.get("涨停统计", "")).strip(),
            "firstSeal": seal_time(r.get("首次封板时间", "")),
            "price": fnum(r.get("最新价")),
            "amount": round(fnum(r.get("成交额")) / YI, 2),
            "sealFunds": round(fnum(r.get("封板资金")) / YI, 2),
            "broken": int(fnum(r.get("炸板次数"), 0)),
        })
    return dedup_rows(rows)


def zt_rows_ths(date: str) -> list[dict]:
    """东财只留近约 14 天涨停池；更早日期用同花顺涨停池兜底（含涨停原因标签）。"""
    try:
        import http_guard as guard
        raw = guard.http_get(THS_ZT_URL.format(date=date), headers=THS_HEADERS,
                             timeout=12, retries=1, cache_ttl=7 * 86400)
        data = json.loads(raw)
        if data.get("status_code") != 0:
            return []
        rows = []
        for item in (data.get("data") or {}).get("info") or []:
            code = str(item.get("code") or "").zfill(6)
            if not code.isdigit() or code == "000000":
                continue
            high = str(item.get("high_days") or "")
            m = re.search(r"(\d+)\s*天\s*(\d+)\s*板", high)
            streak = int(m.group(2)) if m else 1
            seal = ""
            try:
                ts = int(float(item.get("first_limit_up_time") or 0))
                if ts > 0:
                    seal = datetime.fromtimestamp(ts, BEIJING).strftime("%H:%M:%S")
            except (TypeError, ValueError, OSError, OverflowError):
                pass
            rows.append({
                "code": code, "name": str(item.get("name") or "").strip(),
                "industry": "", "streak": streak,
                "times": high, "firstSeal": seal,
                "price": fnum(item.get("latest")),
                "amount": 0.0, "sealFunds": 0.0, "broken": 0,
            })
        return dedup_rows(rows)
    except Exception as exc:  # noqa: BLE001
        log(f"  {date} 同花顺涨停池失败：{type(exc).__name__}: {str(exc)[:70]}")
        return []


def zt_rows(date: str) -> list[dict]:
    """直连真值优先；AkShare / 同花顺兜底。全部做代码去重，杜绝重复行。"""
    em = zt_rows_em(date)
    if em:
        log(f"  {date}: 直连涨停池 {len(em)} 只（权威真值）")
        return em
    ak_rows = zt_rows_ak(date)
    if ak_rows:
        log(f"  {date}: AkShare 兜底 {len(ak_rows)} 只")
        return ak_rows
    ths_rows = zt_rows_ths(date)
    log(f"  {date}: 同花顺兜底 {len(ths_rows)} 只")
    return ths_rows


def build_zt_history() -> tuple[list[str], dict, dict]:
    """从最近交易日回溯，取有涨停池数据的最多 MAX_DAYS 个交易日。"""
    today = datetime.strptime(latest_trade_date(), "%Y%m%d").replace(tzinfo=BEIJING)
    zt: dict[str, list[dict]] = {}
    for back in range(0, 45):  # 覆盖春节等长假期，确保能凑够 20 个交易日
        day = today - timedelta(days=back)
        if day.weekday() >= 5:  # 周末不请求
            continue
        d = day.strftime("%Y%m%d")
        try:
            rows = zt_rows(d)
        except Exception as exc:  # noqa: BLE001
            log(f"  {d} 涨停池失败：{type(exc).__name__}: {str(exc)[:80]}")
            continue
        if rows:
            zt[d] = rows
            log(f"  {d}: 涨停 {len(rows)} 只")
        if len(zt) >= MAX_DAYS:
            break
    days = sorted(zt.keys())

    stats: dict[str, dict] = {}
    for d in days:
        for r in zt[d]:
            s = stats.setdefault(r["code"], {
                "name": r["name"], "industry": r["industry"], "count": 0,
                "lastDate": "", "lastSeal": "", "maxStreak": 0,
                "dates": [], "seals": [],
            })
            s["count"] += 1
            s["dates"].append(d)
            s["seals"].append(r["firstSeal"])
            s["lastDate"] = d
            s["lastSeal"] = r["firstSeal"]
            s["maxStreak"] = max(s["maxStreak"], r["streak"])
            # 名称/行业以最近一次为准
            s["name"] = r["name"]
            s["industry"] = r["industry"]
    log(f"涨停回溯：{len(days)} 个交易日，{sum(len(v) for v in zt.values())} 次涨停，{len(stats)} 只个股")
    return days, zt, stats


# ---------- 2. 板块资金多周期 ----------

def fetch_periods(func, periods) -> dict[str, dict[str, dict]]:
    """返回 {periodLabel: {板块名: {in,out,net,chg}}}"""
    out: dict[str, dict[str, dict]] = {}
    for label, symbol, _ in periods:
        try:
            df = retry(lambda: func(symbol=symbol), times=2, wait=3.0)
        except Exception as exc:  # noqa: BLE001
            log(f"  {label} 失败：{type(exc).__name__}: {str(exc)[:80]}")
            continue
        if df is None or df.empty or "行业" not in df.columns:
            log(f"  {label} 无数据")
            continue
        chg_key = "行业-涨跌幅" if "行业-涨跌幅" in df.columns else "阶段涨跌幅"
        items = {}
        for r in df.to_dict("records"):
            name = str(r.get("行业", "")).strip()
            if not name:
                continue
            items[name] = {
                "inflow": fnum(r.get("流入资金")),
                "outflow": fnum(r.get("流出资金")),
                "net": fnum(r.get("净额")),
                "chg": fpct(r.get(chg_key)),
            }
        out[label] = items
        log(f"  {label}: {len(items)} 个板块")
        time.sleep(0.6)
    return out


def instant_snapshot(items: dict[str, dict] | None) -> list[dict]:
    return [
        {"name": name, "in": v["inflow"], "out": v["outflow"], "net": v["net"], "chg": v["chg"]}
        for name, v in (items or {}).items()
    ]


def merge_sectors(kind: str, periods_data: dict, prev: dict, trade_date: str):
    """合并多周期统计 + 逐日即时快照，产出 sectorStats 条目与新的逐日快照。"""
    # 今日快照累积（只留最近 MAX_SNAPSHOT_DAYS 天）
    prev = prev if isinstance(prev, dict) else {}
    snapshot = {k: v for k, v in prev.items() if isinstance(v, list)}
    today_items = periods_data.get("今日")
    if today_items:
        snap = instant_snapshot(today_items)
        if kind == "concept":  # 概念 387 个，只留净额绝对值最大的 60 个，控制文件体积
            snap.sort(key=lambda x: -abs(x["net"]))
            snap = snap[:60]
        snapshot[trade_date] = snap
    snapshot = dict(sorted(snapshot.items())[-MAX_SNAPSHOT_DAYS:])
    snap_days = sorted(snapshot.keys())

    all_names = set()
    for items in periods_data.values():
        all_names.update(items.keys())
    for day in snap_days:
        all_names.update(x["name"] for x in snapshot[day])

    result = {}
    for name in all_names:
        period_list = []
        for label, _, _ in PERIODS:
            v = periods_data.get(label, {}).get(name)
            if v:
                period_list.append({
                    "label": label, "inflow": v["inflow"], "outflow": v["outflow"],
                    "net": v["net"], "chg": v["chg"],
                })
        if not period_list:
            continue
        # 总览口径：优先近10日累计，否则取最长周期
        base = next((p for p in period_list if p["label"] == "近10日"), period_list[-1])
        series = [
            next((x["net"] for x in snapshot[d] if x["name"] == name), 0.0)
            for d in snap_days
        ]
        # 概念快照只保留 |net| Top60，未入选板块当天快照是 0.0 占位；
        # 用同花顺「今日」区间的真实净额补齐，避免「最近一日 +0.0 亿」的误导。
        today = periods_data.get("今日", {}).get(name)
        if series and series[-1] == 0.0 and today:
            series[-1] = today["net"]
        result[name] = {
            "name": name,
            "type": kind,
            "inflow": base["inflow"],
            "outflow": base["outflow"],
            "net": base["net"],
            "days": len(series),
            "posDays": sum(1 for v in series if v > 0),
            "lastNet": series[-1] if series else 0.0,
            "series": series,
            "periods": period_list,
        }
    return result, snapshot, snap_days


# ---------- 3. 组装 ----------

def main() -> int:
    trade_date = latest_trade_date()
    try:
        old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    except Exception:  # noqa: BLE001
        old = {}
    if not isinstance(old, dict):
        old = {}

    log("1/3 回溯近 20 个交易日涨停池 ...")
    try:
        days, zt, stock_stats = build_zt_history()
    except Exception as exc:  # noqa: BLE001
        log(f"涨停回溯整体失败：{exc}，沿用旧涨停数据")
        days, zt, stock_stats = old.get("days", []), old.get("zt", {}), old.get("stockStats", {})
    if not days:
        days, zt, stock_stats = old.get("days", []), old.get("zt", {}), old.get("stockStats", {})
    # 同花顺兜底行没有行业字段：用近期统计里的已知行业回填，避免行业榜被归入「其他」
    known_industry = {code: (s.get("industry") or "") for code, s in (old.get("stockStats") or {}).items()}
    for rows in zt.values():
        for r in rows:
            if not r.get("industry"):
                r["industry"] = known_industry.get(r["code"]) or "其他"

    log("2/3 抓取行业 / 概念板块多周期资金流 ...")
    if ak is None:
        log("  本机未安装 AkShare，沿用已有板块区间资金快照（涨停池仍按直连更新）")
        industry_periods, concept_periods = {}, {}
    else:
        industry_periods = fetch_periods(ak.stock_fund_flow_industry_ths, PERIODS)
        concept_periods = fetch_periods(ak.stock_fund_flow_concept_ths, CONCEPT_PERIODS)

    log("3/3 合并统计并写入 ...")
    ind_stats, sector, snap_days = merge_sectors("industry", industry_periods, old.get("sector", {}), trade_date)
    con_stats, sector_concept, _ = merge_sectors("concept", concept_periods, old.get("sectorConcept", {}), trade_date)
    all_stats = {**con_stats, **ind_stats}  # 同名时行业优先（type 字段已区分）

    # 若本次板块资金全挂，沿用旧统计，避免把好数据清成空
    if not all_stats and old.get("sectorStats"):
        all_stats = old["sectorStats"]
        sector = old.get("sector", sector)
        sector_concept = old.get("sectorConcept", sector_concept)

    source = "同花顺行业/概念资金流 · 即时/3/5/10/20日区间口径（非逐日累加）"
    data = {
        "generatedAt": datetime.now(BEIJING).isoformat(timespec="seconds"),
        "tradeDate": trade_date,
        "days": days,
        "zt": zt,
        "stockStats": stock_stats,
        "sector": sector,
        "sectorConcept": sector_concept,
        "sectorStats": all_stats,
        "ztTotal": sum(len(v) for v in zt.values()),
        "sectorSource": source,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(OUT)
    log(f"DONE: {OUT.name} size={OUT.stat().st_size} days={len(days)} "
        f"stocks={len(stock_stats)} sectors={len(all_stats)} snapshots={len(snap_days)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
