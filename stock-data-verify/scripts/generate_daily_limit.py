"""生成 daily_limit.json 与 stock_kline1y.json。

- 20 个交易日涨停/跌停逐日明细与原因（同花顺优先，东财/腾讯兜底，逐日缓存）
- 榜单个股近 1 年日 K（同花顺 → 腾讯 → 东财，列式存储省体积）
- 全市场搜索索引复用 index.json/symbols.json
用法：python scripts/generate_daily_limit.py [--deadline 15] [--workers 6]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import unified_sources as us  # noqa: E402

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CACHE = DATA / "cache"
KLINE_CACHE = CACHE / "kline_1y"
CACHE.mkdir(exist_ok=True)
KLINE_CACHE.mkdir(exist_ok=True)


def log(msg: str) -> None:
    print(f"[daily_limit] {msg}", flush=True)


def load_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def atomic_write(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def cached_day_limit(day: str) -> tuple[list[dict], str] | None:
    p = CACHE / f"limit_up_{day}.json"
    obj = load_json(p)
    if obj and obj.get("date") == day and isinstance(obj.get("rows"), list) and obj["rows"]:
        return obj["rows"], obj.get("source", "ths")
    return None


def save_day_limit(day: str, rows: list[dict], source: str) -> None:
    if rows and source != "none":
        atomic_write(CACHE / f"limit_up_{day}.json", {"date": day, "source": source, "rows": rows})


def cached_day_dt(day: str) -> tuple[list[dict], str] | None:
    p = CACHE / f"limit_down_{day}.json"
    obj = load_json(p)
    if obj and obj.get("date") == day and isinstance(obj.get("rows"), list) and obj["rows"]:
        return obj["rows"], obj.get("source", "em")
    return None


def save_day_dt(day: str, rows: list[dict], source: str) -> None:
    # 仅缓存东财实时跌停池，避免把 em_cache 兜底或空结果写成当日缓存
    if rows and source == "em":
        atomic_write(CACHE / f"limit_down_{day}.json", {"date": day, "source": source, "rows": rows})


def cached_kline(code: str, trade_date: str) -> dict | None:
    """按交易日复用近1年K线：同一交易日收盘后数据不再变化，无需重复请求。"""
    obj = load_json(KLINE_CACHE / f"{code}.json")
    if obj and obj.get("tradeDate") == trade_date and len(obj.get("d") or []) >= 60:
        return obj
    return None


def save_kline(code: str, trade_date: str, payload: dict) -> None:
    atomic_write(KLINE_CACHE / f"{code}.json", {"tradeDate": trade_date, **payload})


def build_stock_index() -> list[dict]:
    idx = load_json(DATA / "index.json", {}) or {}
    stocks = idx.get("stocks") or []
    out = []
    for s in stocks:
        code = str(s.get("code") or "").zfill(6)
        if not code.isdigit():
            continue
        out.append({
            "c": code,
            "n": str(s.get("name") or "").strip(),
            "p": round(float(s.get("price") or 0), 2),
            "chg": round(float(s.get("changePercent") or 0), 2),
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deadline", type=float, default=15.0, help="K线抓取时间预算（分钟）")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    started = time.time()
    budget = args.deadline * 60

    b20 = load_json(DATA / "board_20d.json", {}) or {}
    hist = load_json(DATA / "history.json", {}) or {}
    reason_hist = load_json(DATA / "zt_reason_history.json", {}) or {}
    base_days = list(b20.get("days") or hist.get("days") or [])
    latest = str(b20.get("tradeDate") or hist.get("tradeDate") or datetime.now(BJ).strftime("%Y%m%d"))
    # board_20d/history 未及时更新时，独立补抓仍要能覆盖当天收盘后的涨停/跌停
    now_bj = datetime.now(BJ)
    today_probe = ""
    if now_bj.weekday() < 5 and now_bj.hour >= 15:
        today_probe = now_bj.strftime("%Y%m%d")
        if today_probe > latest:
            latest = today_probe
    if latest not in base_days:
        base_days = base_days + [latest]
    days = base_days[-20:]
    log(f"交易日窗口 {days[0]} ~ {days[-1]}（{len(days)} 天）")

    limit_up: dict[str, list[dict]] = {}
    limit_down: dict[str, list[dict]] = {}
    sources: dict[str, dict[str, str]] = {"limitUp": {}, "limitDown": {}}
    summary: dict[str, dict] = {}

    for day in list(days):
        cache = cached_day_limit(day)
        if cache:
            rows, src = cache
        else:
            rows, src = us.fetch_limit_up(day)
            # 当日非交易日/数据源未出数时不写空缓存，避免后续重试被空缓存挡住
            if not (day == today_probe and not rows):
                save_day_limit(day, rows, src)
        # 历史日期若同花顺仅返回空，降级到既有涨停原因历史
        if not rows:
            for r in (reason_hist.get("days") or {}).get(day, []):
                rows.append({
                    "code": str(r.get("code") or "").zfill(6),
                    "name": r.get("name", ""),
                    "reason": r.get("reason", ""),
                    "reasons": r.get("reasons") or [],
                    "highDays": r.get("highDays", ""),
                    "streak": us._streak_of(r.get("highDays")),
                    "limitType": "", "firstSeal": "", "lastSeal": "",
                    "openNum": 0, "sealFunds": 0.0, "turnover": 0.0,
                    "floatCap": 0.0, "changePct": 0.0, "price": 0.0,
                    "source": "ths_cache",
                })
            src = "ths_cache" if rows else "none"
        limit_up[day] = rows
        sources["limitUp"][day] = src

        dcache = cached_day_dt(day)
        if dcache:
            drows, dsrc = dcache
        else:
            drows, dsrc = us.fetch_limit_down(day)
            if not (day == today_probe and not drows):
                save_day_dt(day, drows, dsrc)
        if day == today_probe and not rows and not drows:
            log(f"  {day}: 今日暂无涨跌停数据，跳过")
            days = [d for d in days if d != day]
            continue
        if not drows:
            # 东财跌停池仅当日可用，历史日沿用既有缓存
            dt_days = reason_hist.get("dtDays") or {}
            for r in dt_days.get(day, []):
                drows.append({
                    "code": str(r.get("code") or "").zfill(6),
                    "name": r.get("name", ""),
                    "reason": r.get("reason", "") or r.get("industry", ""),
                    "reasons": us._split_tags(r.get("reason") or r.get("industry")),
                    "industry": r.get("industry", ""),
                    "changePct": round(float(r.get("changePct") or 0), 2),
                    "price": round(float(r.get("price") or 0), 2),
                    "source": "em_cache",
                })
            dsrc = "em_cache" if drows else "none"
        limit_down[day] = drows
        sources["limitDown"][day] = dsrc

        reasons = Counter()
        for r in rows:
            for t in r.get("reasons") or []:
                reasons[t] += 1
        summary[day] = {
            "ztCount": len(rows),
            "dtCount": len(drows),
            "maxStreak": max((int(r.get("streak") or 0) for r in rows), default=0),
            "topReasons": [k for k, _ in reasons.most_common(8)],
        }
        log(f"  {day}: 涨停 {len(rows)}({src}) / 跌停 {len(drows)}({dsrc})")
        time.sleep(0.12)

    # 近1年K线：覆盖最新交易日榜单个股 + 近5日高频上榜个股，上限 140 只
    freq = Counter()
    for day in days[-5:]:
        for r in limit_up.get(day, []):
            freq[r["code"]] += 1
    latest_codes = {r["code"] for r in limit_up.get(days[-1], [])} | {
        r["code"] for r in limit_down.get(days[-1], [])
    }
    pick = sorted(latest_codes, key=lambda c: (-freq[c], c))
    for c, _ in freq.most_common(40):
        if c not in pick:
            pick.append(c)
    pick = pick[:140]
    log(f"近1年K线候选 {len(pick)} 只，预算 {args.deadline} 分钟")

    name_map = {}
    for day in days:
        for r in limit_up.get(day, []) + limit_down.get(day, []):
            if r.get("code") and r.get("name"):
                name_map[r["code"]] = r["name"]
    for s in load_json(DATA / "symbols.json", {}).get("stocks", []):
        name_map.setdefault(str(s["code"]).zfill(6), s.get("name", ""))

    trade_date = days[-1]
    klines: dict[str, dict] = {}
    ksources = Counter()
    timed_out = False
    pending: list[str] = []
    for code in pick:
        hit = cached_kline(code, trade_date)
        if hit:
            klines[code] = hit
            ksources["cache"] += 1
        else:
            pending.append(code)
    log(f"K线磁盘缓存命中 {len(klines)}/{len(pick)}，待抓 {len(pending)}")

    def fetch_one(code: str) -> tuple[str, dict | None]:
        rows, src = us.fetch_kline_1y(code)
        if len(rows) < 60:
            return code, None
        payload = {
            "n": name_map.get(code, ""),
            "s": src,
            "d": [r["d"] for r in rows],
            "o": [r["o"] for r in rows],
            "h": [r["h"] for r in rows],
            "l": [r["l"] for r in rows],
            "c": [r["c"] for r in rows],
            "v": [r["v"] for r in rows],
            "a": [r["a"] for r in rows],
        }
        save_kline(code, trade_date, payload)
        return code, payload

    if pending:
        workers = max(1, min(args.workers, 3))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(fetch_one, code): code for code in pending}
            for fut in as_completed(futs):
                if time.time() - started > budget:
                    timed_out = True
                    for f in futs:
                        f.cancel()
                    break
                try:
                    code, payload = fut.result()
                except Exception:  # noqa: BLE001
                    continue
                if payload:
                    ksources[payload["s"]] += 1
                    klines[code] = payload
    log(f"K线完成 {len(klines)}/{len(pick)} 只，来源 {dict(ksources)}，超时={timed_out}，"
        f"网络 {us.guard.stats_summary()}")

    now = datetime.now(BJ).isoformat(timespec="seconds")
    limit_payload = {
        "generatedAt": now,
        "tradeDate": days[-1],
        "days": days,
        "sourcePriority": ["ths", "em", "tencent", "sina"],
        "sourceLabel": us.source_label,
        "sources": sources,
        "limitUp": limit_up,
        "limitDown": limit_down,
        "summary": summary,
        "stockIndex": build_stock_index(),
    }
    # sourceLabel 是函数，替换为字典
    limit_payload["sourceLabel"] = {
        "ths": "同花顺", "em": "东方财富", "tencent": "腾讯", "sina": "新浪",
        "ths_cache": "同花顺历史缓存", "em_cache": "东方财富历史缓存", "none": "无",
    }
    kline_payload = {
        "generatedAt": now,
        "tradeDate": days[-1],
        "sourcePriority": ["tencent", "sina", "em", "ths"],
        "count": len(klines),
        "timedOut": timed_out,
        "klines": klines,
    }
    atomic_write(DATA / "daily_limit.json", limit_payload)
    atomic_write(DATA / "stock_kline1y.json", kline_payload)
    log(f"已写 daily_limit.json ({(DATA/'daily_limit.json').stat().st_size//1024}KB), "
        f"stock_kline1y.json ({(DATA/'stock_kline1y.json').stat().st_size//1024}KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
