"""逐日盯市组合模拟 + 仓位管理 / 大盘波动率过滤网格。

为什么要重写：
  portfolio_sim.py 只在【平仓日】结算收益，持仓期间浮亏不进净值曲线，
  导致最大回撤被系统性低估（只统计已实现盈亏的回撤）。
  本引擎改为 mark-to-market：每个交易日按活跃持仓的当日涨跌结算净值，
  这样"压回撤"的对比才在同一口径上。

仓位/过滤维度（全部只用【前一日】指数信息决定当日仓位，无前视偏差）：
  仓位方案 pos_mode:
    full          固定满仓（每槽 1/max_pos）
    voltarget15/20/25  波动率目标：expo = clip(target/vol20, 0.2, 1.0)
    trend_tier    大盘 MA20+MA60 上方满仓 / 仅MA20 半仓 / 否则空仓
    volq_tier     波动率历史分位分档：<50% 满仓 / 50-80% 六成 / >80% 三成
    combo         voltarget20 与 trend_tier 取小（双保险）
  波动率开关 vol_gate（触发时不开新仓，已有持仓继续）：
    none / q70 / q80 / q90（滚动500日分位） / abs20 / abs25（年化波动绝对值%）
  组合回撤刹车 brake（净值从峰值回撤超阈值暂停开新仓，回到半阈值恢复）：
    none / 8 / 12(%)

指标：期末净值、年化、盯市最大回撤、卡玛、分年度收益、平均仓位、交易数。
"""
import gzip, json, bisect, statistics, itertools
from pathlib import Path
from collections import defaultdict

ROOT = Path(__file__).resolve().parent.parent
DAILY = ROOT / "data" / "daily_hfq.json.gz"
WEEKLY = ROOT / "data" / "weekly_hfq.json.gz"
INDEX = ROOT / "data" / "index_hs300.json.gz"
OUT = ROOT / "data" / "position_vol_sim.json"
START = "2016-12-16"
MAX_HOLD = 120
MAX_POS = 10


def ema(v, n):
    m = 2.0 / (n + 1); p = v[0]; o = [p]
    for x in v[1:]: p = (x - p) * m + p; o.append(p)
    return o


def macd(c, f=12, s=26, g=9):
    ef, es = ema(c, f), ema(c, s); d = [a - b for a, b in zip(ef, es)]
    return d, ema(d, g)


# ---------------- 指数特征（含滚动波动率分位，无前视） ----------------
def build_index_features(idx):
    dates = [x["d"] for x in idx]
    closes = [x["c"] for x in idx]
    rets = [0.0] + [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    vol20 = [None] * len(idx)
    for i in range(19, len(idx)):
        vol20[i] = statistics.pstdev(rets[i - 19:i + 1]) * (250 ** 0.5) * 100
    # 当前 vol20 在【过去】500 日 vol20 中的分位（严格不含当日）
    volq = [0.5] * len(idx)
    hist = []
    for i, v in enumerate(vol20):
        past = [x for x in hist[-500:] if x is not None]
        if v is not None and past:
            volq[i] = sum(1 for x in past if x <= v) / len(past)
        if v is not None: hist.append(v)
    out = {}
    for i, d in enumerate(dates):
        x = idx[i]
        out[d] = {"d": d, "c": closes[i], "ma20": x["ma20"], "ma60": x["ma60"],
                  "vol20": vol20[i], "volq": volq[i]}
    return dates, out


# ---------------- 交易构建（带每日盯市收益路径） ----------------
def build_trades(weekly, daily, idx_dates, rule, filter_keys):
    """返回 [(buy_date, sell_date, ret%, hold_days, {date: daily_ret})]"""
    trades = []
    for code, wobj in weekly.items():
        if code not in daily: continue
        wk = wobj["k"]; dk = daily[code]["k"]
        if len(wk) < 40 or len(dk) < 60: continue
        wd = [r[0] for r in wk]; wc = [float(r[2]) for r in wk]
        wh = [float(r[3]) for r in wk]; wl = [float(r[4]) for r in wk]
        dif, dea = macd(wc)
        dd = [r[0] for r in dk]
        opens = [float(r[1]) for r in dk]; closes = [float(r[2]) for r in dk]
        highs = [float(r[3]) for r in dk]; lows = [float(r[4]) for r in dk]
        # 指数过滤索引（按信号周最后交易日定位）
        for i in range(30, len(wk)):
            sd = wd[i]
            if sd < START: continue
            if not (dif[i - 1] <= dea[i - 1] and dif[i] > dea[i]): continue
            if wh[i] == wl[i]: continue
            bi = bisect.bisect_right(dd, sd)
            if bi >= len(dk) or bi < 60: continue
            j = bisect.bisect_right(idx_dates, sd) - 1
            im = None  # 由调用方注入
            if filter_keys:
                # 延迟到 simulate 阶段不合适，这里用闭包外的全局特征
                if "mkt_ma20" in filter_keys and not mkt_ok(sd, "mkt_ma20"): continue
                if "dif0" in filter_keys and not (dif[i] > 0): continue
            entry = opens[bi]
            if entry <= 0: continue
            last = min(bi + MAX_HOLD, len(dk) - 1)
            sell_i = last; px = closes[last]
            if rule[0] == "hold":
                sell_i = min(bi + rule[1], len(dk) - 1)
                px = closes[sell_i]
            elif rule[0] == "tp_sl":
                for t in range(bi + 1, last + 1):
                    c, h, l = closes[t], highs[t], lows[t]
                    if (l / entry - 1) * 100 <= rule[2]:
                        sell_i, px = t, entry * (1 + rule[2] / 100); break
                    if (h / entry - 1) * 100 >= rule[1]:
                        sell_i, px = t, entry * (1 + rule[1] / 100); break
            # 每日盯市收益序列：首日用开盘价买入，末日用实际卖出价
            path = {}
            prev = entry
            for t in range(bi, sell_i + 1):
                cur = px if t == sell_i else closes[t]
                path[dd[t]] = cur / prev - 1
                prev = cur
            trades.append((dd[bi], dd[sell_i], (px / entry - 1) * 100, sell_i - bi, path))
    return trades


# 全局指数特征（build_trades 内 mkt_ok 使用）
IDXF = {}


def mkt_ok(date, key):
    d = IDXF.get(date)
    if d is None: return False
    if key == "mkt_ma20":
        return bool(d["ma20"] and d["c"] > d["ma20"])
    return True


# ---------------- 仓位与开关 ----------------
def exposure(prev_f, pos_mode):
    if prev_f is None: return 1.0
    v = prev_f["vol20"]; q = prev_f["volq"]
    above20 = bool(prev_f["ma20"] and prev_f["c"] > prev_f["ma20"])
    above60 = bool(prev_f["ma60"] and prev_f["c"] > prev_f["ma60"])
    if pos_mode == "full": return 1.0
    if pos_mode.startswith("voltarget"):
        tgt = float(pos_mode.replace("voltarget", ""))
        if not v or v <= 0: return 1.0
        return max(0.2, min(1.0, tgt / v))
    if pos_mode == "trend_tier":
        return 1.0 if (above20 and above60) else (0.5 if above20 else 0.0)
    if pos_mode == "volq_tier":
        return 1.0 if q < 0.5 else (0.6 if q < 0.8 else 0.3)
    if pos_mode == "combo":
        vt = max(0.2, min(1.0, 20.0 / v)) if v and v > 0 else 1.0
        tt = 1.0 if (above20 and above60) else (0.5 if above20 else 0.0)
        return min(vt, tt)
    return 1.0


def gate_open(prev_f, vol_gate):
    """True=允许开新仓"""
    if vol_gate == "none" or prev_f is None: return True
    v = prev_f["vol20"]; q = prev_f["volq"]
    if vol_gate.startswith("q"):
        return q <= int(vol_gate[1:]) / 100.0
    if vol_gate.startswith("abs"):
        return (v or 0) <= float(vol_gate[3:])
    return True


# ---------------- 交易路径对齐到指数交易日轴 ----------------
def align_trades(trades, dates):
    """个股停牌日/分段抓取可能使个股交易日 != 指数交易日。
    把每笔的每日收益重采样到指数日期轴（挂到 >= 该日 的第一个指数日，连乘合并），
    避免：① 买入日不在轴上导致信号永不触发；② 卖出日不在轴上留下僵尸持仓占槽。"""
    out = []
    for bd, sd, ret, hd, path in trades:
        mult = defaultdict(float)
        for k in sorted(path):
            j = bisect.bisect_left(dates, k)
            if j >= len(dates): continue
            d = dates[j]
            mult[d] = (1 + mult[d]) * (1 + path[k]) - 1
        jb = bisect.bisect_left(dates, bd); js = bisect.bisect_left(dates, sd)
        if jb >= len(dates) or js >= len(dates): continue
        out.append((dates[jb], dates[js], ret, hd, dict(mult)))
    return out


# ---------------- 逐日盯市组合模拟 ----------------
def simulate(trades, dates, feats, pos_mode, vol_gate, brake, cost):
    pending = defaultdict(list)
    for t in trades: pending[t[0]].append(t)
    date_set = set(dates)
    slots = []  # (sell_date, path, cost_flag)
    eq = 1.0; peak = 1.0; curve = []; expos = []
    brake_on = False
    brake_days = 0  # 冷静期计数：暂停开仓最多 20 个交易日强制恢复，避免净值冻结导致永久死锁
    taken = 0
    prev_f = None
    for d in dates:
        f = feats[d]
        expo = exposure(prev_f, pos_mode)
        # 回撤刹车（用昨日净值状态）
        dd = (peak - eq) / peak * 100 if peak > 0 else 0
        if brake != "none":
            th = float(brake)
            if brake_on:
                brake_days += 1
                # 净值回撤回到半阈值，或冷静期满 20 日 → 恢复开仓
                if dd <= th / 2 or brake_days >= 20:
                    brake_on = False; brake_days = 0
                    peak = eq  # 以当前净值为新基准，防止恢复当天立刻再触发
            else:
                if dd > th: brake_on = True; brake_days = 0
        allow = gate_open(prev_f, vol_gate) and not brake_on
        # 1) 先开仓（新仓当日就要参与盯市，否则漏掉买入首日收益）
        if allow:
            for t in pending.get(d, []):
                if len(slots) < MAX_POS:
                    slots.append((t[1], t[4], None)); taken += 1
        # 2) 当日盯市结算（含平仓日的最后一段收益与成本）
        day_ret = 0.0
        still = []
        for sd, path, _ in slots:
            r = path.get(d, 0.0)
            w = expo / MAX_POS
            day_ret += w * r
            if sd <= d: day_ret -= w * cost / 100
            else: still.append((sd, path, None))
        eq *= (1 + day_ret)
        slots = still
        if eq > peak: peak = eq
        curve.append((d, eq)); expos.append(expo)
        prev_f = f
    if len(curve) < 2: return None
    years = len(dates) / 250
    annual = (curve[-1][1] ** (1 / years) - 1) * 100 if years > 0 and curve[-1][1] > 0 else -100
    pk = curve[0][1]; mdd = 0
    for _, e in curve:
        if e > pk: pk = e
        mdd = max(mdd, (pk - e) / pk * 100)
    yr = defaultdict(lambda: 1.0)
    for d, e in curve: yr[d[:4]] = e
    ys = sorted(yr); prev = 1.0; yret = {}
    for y in ys:
        yret[y] = round((yr[y] / prev - 1) * 100, 2); prev = yr[y]
    return {"final": round(eq, 3), "annual": round(annual, 2), "mdd": round(mdd, 2),
            "calmar": round(annual / mdd, 2) if mdd > 0 else 0,
            "avg_expo": round(sum(expos) / len(expos), 3),
            "taken": taken, "years": yret,
            "curve": [(d, round(e, 4)) for d, e in curve]}


POS_MODES = ["full", "voltarget15", "voltarget20", "voltarget25", "trend_tier", "volq_tier", "combo"]
VOL_GATES = ["none", "q70", "q80", "q90", "abs20", "abs25"]
BRAKES = ["none", "8", "12"]
STRATEGIES = [
    ("C 效率最优:大盘MA20+零轴上方+持有5日", ("hold", 5), ["mkt_ma20", "dif0"]),
    ("D 折中:大盘MA20+零轴上方+止盈15/止损-5", ("tp_sl", 15, -5), ["mkt_ma20", "dif0"]),
]


def main():
    global IDXF
    with gzip.open(WEEKLY, "rt", encoding="utf-8") as f: weekly = json.load(f)
    with gzip.open(DAILY, "rt", encoding="utf-8") as f: daily = json.load(f)
    with gzip.open(INDEX, "rt", encoding="utf-8") as f: idx = json.load(f)
    all_dates, feats = build_index_features(idx)
    IDXF = feats
    dates = [d for d in all_dates if d >= START]
    print(f"交易日 {len(dates)} 天, 指数特征就绪", flush=True)
    # 波动率概况
    vs = [feats[d]["vol20"] for d in dates if feats[d]["vol20"]]
    print(f"HS300 20日年化波动率: 中位 {statistics.median(vs):.1f}% "
          f"25分位 {sorted(vs)[len(vs)//4]:.1f}% 75分位 {sorted(vs)[len(vs)*3//4]:.1f}% "
          f"最高 {max(vs):.1f}%", flush=True)

    out = {"meta": {"start": START, "days": len(dates), "max_pos": MAX_POS,
                    "vol_median": round(statistics.median(vs), 2)}, "grid": {}, "top": []}
    for nm, rule, fk in STRATEGIES:
        tr = align_trades(build_trades(weekly, daily, all_dates, rule, fk), dates)
        print(f"\n{nm}: {len(tr)} 笔信号(已对齐指数日期轴)", flush=True)
        rows = []
        for pm, vg, bk in itertools.product(POS_MODES, VOL_GATES, BRAKES):
            r = simulate(tr, dates, feats, pm, vg, bk, 0.15)
            if not r: continue
            key = f"{nm}|{pm}|{vg}|{bk}"
            out["grid"][key] = {k: v for k, v in r.items() if k != "curve"}
            rows.append((key, pm, vg, bk, r))
        # 按卡玛排序输出该策略前 12
        rows.sort(key=lambda x: x[4]["calmar"], reverse=True)
        print(f"{'仓位方案':<16}{'波动开关':<8}{'刹车':<6}{'年化':>8}{'回撤':>8}{'卡玛':>7}{'平均仓位':>9}")
        for key, pm, vg, bk, r in rows[:12]:
            print(f"{pm:<16}{vg:<8}{bk:<6}{r['annual']:>7.2f}%{r['mdd']:>7.2f}%{r['calmar']:>7.2f}{r['avg_expo']:>9.2f}")
        # 基准 full/none/none
        base = simulate(tr, dates, feats, "full", "none", "none", 0.15)
        print(f">>> 盯市基准(full/none/none): 年化 {base['annual']:.2f}% 回撤 {base['mdd']:.2f}% 卡玛 {base['calmar']:.2f}", flush=True)
        out["grid"][f"{nm}|__base__"] = {k: v for k, v in base.items() if k != "curve"}
        out["top"].extend([{"strategy": nm, **{k: v for k, v in r.items() if k != "curve"},
                            "pos": pm, "gate": vg, "brake": bk} for key, pm, vg, bk, r in rows[:10]])
        # 保存最优方案净值曲线（供图表）
        if rows: out.setdefault("curves", {})[nm] = {
            "base": [(d, e) for d, e in base["curve"]],
            "best": [(d, e) for d, e in rows[0][4]["curve"]],
            "best_cfg": f"{rows[0][1]}/{rows[0][2]}/{rows[0][3]}"}
    # 全局按卡玛排序
    out["top"].sort(key=lambda x: x["calmar"], reverse=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"\n写入 {OUT} ({len(out['grid'])} 组)", flush=True)


if __name__ == "__main__":
    main()
