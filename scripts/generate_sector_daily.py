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
import subprocess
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
BATCH = 80  # 每轮最多抓取的板块数（东财单 IP 有请求配额）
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


def parse(raw: str):
    d = json.loads(raw)
    kl = (d.get("data") or {}).get("klines") or []
    if not kl:
        return None
    rows = []
    for line in kl[-40:]:  # 只需要最近若干交易日
        p = line.split(",")
        if len(p) < 13:
            continue
        rows.append({
            "date": p[0].replace("-", ""),
            # f52 主力 / f53 小单 / f54 中单 / f55 大单 / f56 超大单 / f63 涨跌幅
            "net": r2(p[1]),
            "big": r2(p[4]),
            "super": r2(p[5]),
            "chg": _pct(p[12]),
        })
    return rows


def fetch(code: str):
    url = URL.format(code)
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=UA)
            raw = urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "replace")
            rows = parse(raw)
            if rows:
                return rows
        except Exception:
            pass
        if attempt < 1:
            time.sleep(0.8)
    # urllib 在部分网络会被东财直接断连，curl 的 TLS 指纹通常可通
    try:
        raw = subprocess.run(
            ["curl", "-s", "--max-time", "12", url],
            capture_output=True, text=True, timeout=15,
        ).stdout
        return parse(raw)
    except Exception:
        return None


def _pct(v):
    try:
        f = float(v)
        return round(f if f == f else 0.0, 2)
    except (TypeError, ValueError):
        return 0.0


def fetch_one(code: str):
    rows = fetch(code)
    time.sleep(0.25)  # 控制速率，减少东财限流概率
    return rows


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
    all_codes = json.loads(CODES.read_text(encoding="utf-8"))
    days = base_days()
    try:
        old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    except Exception:
        old = {}
    old_boards = old.get("boards") or {}
    old_days = old.get("days") or []

    # 东财对单 IP 有请求配额，一轮全量会被限流；改为每轮限量 + 轮换补齐，
    # 优先补「还没有逐日数据的板块」，其次按交易日轮换刷新已有板块。
    names = sorted(all_codes)
    start = (int(days[-1][-2:]) * 37) % max(len(names), 1)
    rotated = [names[(start + i) % len(names)] for i in range(len(names))]
    missing = [n for n in rotated if n not in old_boards]
    batch = (missing + [n for n in rotated if n in old_boards])[:BATCH]
    log(f"基准交易日 {days}，映射 {len(names)} 个板块，旧数据 {len(old_boards)} 个，本轮抓 {len(batch)} 个")

    # 低并发 + 每请求小间隔，避免触发东财限流；全局软超时兜底
    deadline = time.monotonic() + 6 * 60
    results: dict[str, list[dict]] = {}
    ex = ThreadPoolExecutor(max_workers=3)
    futs = {ex.submit(fetch_one, all_codes[n]["code"]): n for n in batch}
    try:
        done = 0
        for f in as_completed(futs, timeout=7 * 60):
            name = futs[f]
            done += 1
            try:
                rows = f.result()
            except Exception:
                rows = None
            if rows:
                results[name] = rows
            if done % 30 == 0:
                log(f"  进度 {done}/{len(batch)}，成功 {len(results)}")
            if time.monotonic() > deadline:
                log("到达 6 分钟软超时，用已抓到的数据合并出文件")
                break
    except Exception as exc:
        log(f"等待抓取超时：{type(exc).__name__}")
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    log(f"抓取完成：成功 {len(results)} / {len(batch)} 个板块")

    # 旧板块先按新交易日窗口对齐（缺的日子补 0），再用本轮结果覆盖，永不丢已有数据
    boards: dict[str, dict] = {}
    for name, b in old_boards.items():
        if name not in all_codes or not isinstance(b, dict):
            continue
        series = {}
        for key in ("net", "big", "super", "chg"):
            src = b.get(key) or []
            by_day = {d: src[i] for i, d in enumerate(old_days) if i < len(src)}
            series[key] = [by_day.get(d, 0.0) for d in days]
        boards[name] = {"code": all_codes[name]["code"], "type": all_codes[name]["type"], **series}

    # 按基准 5 个交易日对齐本轮结果
    for name, rows in results.items():
        by_date = {r["date"]: r for r in rows}
        aligned = [by_date.get(d) for d in days]
        if not any(aligned):
            continue
        boards[name] = {
            "code": all_codes[name]["code"],
            "type": all_codes[name]["type"],
            "net": [x["net"] if x else 0.0 for x in aligned],
            "big": [x["big"] if x else 0.0 for x in aligned],
            "super": [x["super"] if x else 0.0 for x in aligned],
            "chg": [x["chg"] if x else 0.0 for x in aligned],
        }
    if not boards:
        log("没有任何可用逐日数据，保留原文件")
        return 0

    # 代码去重：映射表里的模糊别名可能与精确名指向同一 BK 代码，
    # 不去重会让同一板块资金被重复计入每日汇总（如 碳中和/碳交易 → BK0966）。
    by_code: dict[str, list[tuple[str, dict]]] = {}
    for name, v in boards.items():
        by_code.setdefault(v["code"], []).append((name, v))
    deduped: dict[str, dict] = {}
    for code, group in by_code.items():
        if len(group) > 1:
            exact = [n for n, _ in group if all_codes.get(n, {}).get("exact")]
            keep = exact[0] if exact else group[0][0]
            log(f"  代码 {code} 对应多个名称 {[n for n, _ in group]}，保留 {keep}")
        else:
            keep = group[0][0]
        deduped[keep] = group[0][1] if keep == group[0][0] else next(v for n, v in group if n == keep)
    boards = deduped

    def daily_summary(items: list[dict]) -> list[dict]:
        out = []
        for i in range(len(days)):
            vals = [b["net"][i] for b in items if len(b["net"]) > i]
            inflow = round(sum(v for v in vals if v > 0), 2)
            outflow = round(-sum(v for v in vals if v < 0), 2)
            out.append({"in": inflow, "out": outflow, "net": round(inflow - outflow, 2)})
        return out

    # 按类型分别汇总：行业与概念成分股重叠，两类不可相加当作「全市场净额」。
    ind = [b for b in boards.values() if b["type"] == "industry"]
    con = [b for b in boards.values() if b["type"] == "concept"]
    market_industry, market_concept = daily_summary(ind), daily_summary(con)
    market = daily_summary(list(boards.values()))  # 兼容旧版 App，仅作板块情绪强度参考

    data = {
        "generatedAt": datetime.now(BEIJING).isoformat(timespec="seconds"),
        "tradeDate": days[-1],
        "days": days,
        "source": "东财板块历史资金流 · 主力净额（亿元，逐日真实值，非区间差分）",
        "boards": boards,
        "market": market,
        "marketIndustry": market_industry,
        "marketConcept": market_concept,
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
