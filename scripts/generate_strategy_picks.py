"""生成每日策略选股清单 data/strategy.json。

策略来自全市场 10 年回测（见 周线金叉回测报告.md 与 position_vol_sim.py）：
  入场：沪深300 在 MA20 上方 且 个股周线 MACD(12,26,9) 零轴上方金叉
  仓位：大盘 MA20+MA60 上方 → 10 成；仅 MA20 上方 → 5 成；MA20 下方 → 空仓
  波动率开关：HS300 20日年化波动率处于历史(500日)80分位以上 → 暂停开新仓
  出场：止盈 +15% / 止损 -5%，或持有 5 个交易日（快速周转）
  回撤刹车：组合净值回撤超 8% 暂停开仓，回到 4% 内恢复

数据：腾讯 kline/kline 指数日K + fqkline/get 周K(前复权, 60根)，纯标准库 + curl。
用法：python scripts/generate_strategy_picks.py [--limit N] [--workers 8]
"""
import argparse, gzip, json, statistics, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "strategy.json"
SYMBOLS = DATA / "symbols.json"
IDX_SEGS = [("2016-01-01", "2017-12-31"), ("2018-01-01", "2019-12-31"),
            ("2020-01-01", "2021-12-31"), ("2022-01-01", "2023-12-31"),
            ("2024-01-01", "2026-12-31")]


def curl_json(url, retries=4, timeout=20):
    for a in range(retries):
        r = subprocess.run(["curl", "-s", "--max-time", str(timeout), "-A", "Mozilla/5.0", url],
                           capture_output=True)
        out = r.stdout.decode("utf-8", "ignore")
        if out.strip():
            try:
                d = json.loads(out)
                if isinstance(d, dict): return d
            except Exception: pass
        time.sleep(0.4 * (a + 1))
    return None


def ema(v, n):
    m = 2.0 / (n + 1); p = v[0]; o = [p]
    for x in v[1:]: p = (x - p) * m + p; o.append(p)
    return o


def macd(c, f=12, s=26, g=9):
    ef, es = ema(c, f), ema(c, s); d = [a - b for a, b in zip(ef, es)]
    return d, ema(d, g)


def ma(v, n):
    o = []; s = 0.0
    for i, x in enumerate(v):
        s += x
        if i >= n: s -= v[i - n]
        o.append(s / n if i >= n - 1 else None)
    return o


def load_index():
    rows = {}
    for beg, end in IDX_SEGS:
        u = f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param=sh000300,day,{beg},{end},700"
        d = curl_json(u)
        if not d: continue
        node = (d.get("data") or {}).get("sh000300", {})
        arr = node.get("day", []) if isinstance(node, dict) else []
        for r in arr:
            if len(r) >= 5: rows[r[0]] = [r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4])]
    k = [rows[x] for x in sorted(rows)]
    return k


def market_state(k):
    dates = [r[0] for r in k]; closes = [r[2] for r in k]
    m20, m60 = ma(closes, 20), ma(closes, 60)
    rets = [0.0] + [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    vol20 = [None] * len(k)
    for i in range(19, len(k)):
        vol20[i] = statistics.pstdev(rets[i - 19:i + 1]) * (250 ** 0.5) * 100
    hist = []; volq = [0.5] * len(k)
    for i, v in enumerate(vol20):
        past = [x for x in hist[-500:] if x is not None]
        if v is not None and past: volq[i] = sum(1 for x in past if x <= v) / len(past)
        if v is not None: hist.append(v)
    i = len(k) - 1
    c = closes[i]; a20 = bool(m20[i] and c > m20[i]); a60 = bool(m60[i] and c > m60[i])
    v, q = vol20[i], volq[i]
    # 趋势分档仓位
    if a20 and a60: pos, label, trend = 1.0, "满仓（10成）", "多头排列"
    elif a20: pos, label, trend = 0.5, "半仓（5成）", "弱势反弹"
    else: pos, label, trend = 0.0, "空仓观望", "空头趋势"
    gate = q <= 0.80
    if not gate: reason = f"波动率处于历史 {q*100:.0f} 分位（>80%），暂停开新仓"
    elif pos == 0.0: reason = "沪深300 跌破 MA20，停止开仓"
    elif pos == 0.5: reason = "沪深300 仅站上 MA20、仍在 MA60 下方，仓位减半"
    else: reason = "大盘多头排列且波动率正常，可正常开仓"
    return {"tradeDate": dates[i], "indexClose": round(c, 2),
            "ma20": round(m20[i], 2) if m20[i] else None,
            "ma60": round(m60[i], 2) if m60[i] else None,
            "aboveMa20": a20, "aboveMa60": a60, "trend": trend,
            "vol20": round(v, 2) if v else None, "volq": round(q, 3),
            "gateOpen": gate, "suggestPosition": pos, "positionLabel": label,
            "reason": reason, "allowOpen": bool(gate and pos > 0)}


def load_universe():
    d = json.loads(SYMBOLS.read_text(encoding="utf-8"))
    out = []
    for s in d["stocks"]:
        code, name = str(s["code"]), str(s["name"])
        if code.startswith("6"): pre = "sh"
        elif code.startswith(("0", "3")): pre = "sz"
        else: continue
        up = name.upper().replace(" ", "")
        if "ST" in up or "退" in name or "PT" in up: continue
        out.append((pre + code, code, name))
    return out


def check_one(item, last_trade_date):
    full, code, name = item
    u = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={full},week,,,60,qfq"
    time.sleep(0.05)  # 请求节流：避免高并发打腾讯触发限流（GitHub 出口 IP 尤甚）
    d = curl_json(u, retries=3, timeout=15)
    if not d: return None
    node = (d.get("data") or {}).get(full, {})
    a = (node.get("qfqweek") or node.get("week")) if isinstance(node, dict) else None
    if not a or len(a) < 35: return None
    dates = [r[0] for r in a]; closes = [float(r[2]) for r in a]
    dif, dea = macd(closes)
    # 最后一根若为「本周未收盘」周K（日期==最新交易日），剔除以免信号闪烁
    confirmed = len(a) - 2 if dates[-1] == last_trade_date else len(a) - 1
    i = confirmed
    golden = dif[i - 1] <= dea[i - 1] and dif[i] > dea[i]
    above0 = dif[i] > 0
    # 本周（未收盘）参考信号
    pending = (dif[-2] <= dea[-2] and dif[-1] > dea[-1] and dif[-1] > 0) if dates[-1] == last_trade_date else False
    rec = {"code": code, "name": name, "weekClose": round(closes[-1], 2),
           "dif": round(dif[i], 4), "dea": round(dea[i], 4),
           "lastCrossDate": dates[i] if golden else "",
           "weeksAgo": confirmed - i if golden else -1,
           "difAbove0": above0, "pending": pending}
    return rec if (golden and above0) or pending or above0 else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--deadline", type=int, default=18,
                    help="扫描时间预算(分钟)，到点用已抓数据落盘，避免撞 workflow 硬超时被取消")
    args = ap.parse_args()
    print("抓取沪深300指数日K...", flush=True)
    k = load_index()
    if len(k) < 200: sys.exit("指数数据不足")
    m = market_state(k)
    print(f"大盘: {m['tradeDate']} 收盘 {m['indexClose']} MA20 {m['ma20']} MA60 {m['ma60']} "
          f"波动率 {m['vol20']}% 分位 {m['volq']} → {m['positionLabel']} / {m['reason']}", flush=True)
    uni = load_universe()
    if args.limit: uni = uni[:args.limit]
    print(f"扫描 {len(uni)} 只沪深非ST个股周K...", flush=True)
    picks, pending, bull = [], [], []
    done = 0
    deadline = time.monotonic() + args.deadline * 60
    timed_out = False
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(check_one, it, m["tradeDate"]): it for it in uni}
        pending_futs = set(futs)
        while pending_futs:
            if time.monotonic() >= deadline:
                timed_out = True
                print(f"  达到 {args.deadline} 分钟时间预算，已扫 {done}/{len(uni)}，"
                      f"取消剩余 {len(pending_futs)} 个请求并用现有数据落盘", flush=True)
                for f in pending_futs:
                    f.cancel()
                break
            done_futs, pending_futs = wait(pending_futs, timeout=10,
                                           return_when=FIRST_COMPLETED)
            for f in done_futs:
                done += 1
                r = f.result()
                if r:
                    if r["lastCrossDate"] and r["weeksAgo"] == 0: picks.append(r)
                    elif r["pending"]: pending.append(r)
                    elif r["difAbove0"]: bull.append(r)
                if done % 500 == 0: print(f"  {done}/{len(uni)} ...", flush=True)
    picks.sort(key=lambda x: -x["dif"])
    pending.sort(key=lambda x: -x["dif"])
    bull.sort(key=lambda x: -x["dif"])
    out = {
        "generatedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "market": m,
        "strategy": {
            "name": "周线金叉·趋势分仓策略",
            "entry": "沪深300 站上 MA20，且个股周线 MACD(12,26,9) 在零轴上方金叉（DIF>0 且上穿 DEA）",
            "position": "大盘 MA20+MA60 上方满仓 / 仅 MA20 上方半仓 / MA20 下方空仓；波动率历史80分位以上暂停开新仓",
            "exit": "止盈 +15% / 止损 -5%，或持有 5 个交易日；组合回撤超 8% 暂停开仓",
            "backtest": {"years": "2016-12 ~ 2026-12", "stocks": 4863,
                         "signals": 83000, "annual": 6.84, "mdd": 13.39,
                         "calmar": 0.51, "base_mdd": 19.44, "base_calmar": 0.37},
        },
        "stats": {"scanned": len(uni), "completed": done, "timedOut": timed_out,
                  "crossCount": len(picks), "pendingCount": len(pending), "bullCount": len(bull)},
        "picks": picks[:80], "pending": pending[:40], "bull": bull[:40],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"金叉(已确认) {len(picks)} 只, 本周待确认 {len(pending)} 只, 零轴上方多头 {len(bull)} 只", flush=True)
    print(f"写入 {OUT} ({OUT.stat().st_size/1024:.1f} KB)", flush=True)


if __name__ == "__main__":
    main()
