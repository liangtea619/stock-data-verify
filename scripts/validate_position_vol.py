"""仓位/波动率方案的稳健性验证：样本内外、分年度、成本敏感性。

结论口径：盯市(mark-to-market)净值曲线，与 position_vol_sim.py 完全一致。
"""
import gzip, json
from pathlib import Path
from collections import defaultdict
from position_vol_sim import (build_trades, align_trades, build_index_features,
                              simulate, STRATEGIES, MAX_POS)

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "position_vol_validate.json"

# 代表方案：(标签, pos, gate, brake)
CONFIGS = [
    ("基准:满仓无过滤", "full", "none", "none"),
    ("趋势分档仓位", "trend_tier", "none", "none"),
    ("趋势分档+波动分位80", "trend_tier", "q80", "none"),
    ("趋势分档+波动分位90", "trend_tier", "q90", "none"),
    ("趋势分档+8%回撤刹车", "trend_tier", "none", "8"),
    ("波动目标+分位80", "volltarget15", "q80", "none"),  # 修正为合法值由下方 map
    ("双保险combo+分位90", "combo", "q90", "none"),
]
CONFIGS[5] = ("波动目标15+分位80", "voltarget15", "q80", "none")


def slice_stats(curve, start=None, end=None):
    pts = [(d, e) for d, e in curve if (start is None or d >= start) and (end is None or d <= end)]
    if len(pts) < 2: return None
    eq0, eq1 = pts[0][1], pts[-1][1]
    years = len(pts) / 250
    ann = (eq1 / eq0) ** (1 / years) * 100 - 100 if years > 0 and eq1 > 0 else -100
    pk = eq0; mdd = 0
    for _, e in pts:
        if e > pk: pk = e
        mdd = max(mdd, (pk - e) / pk * 100)
    return {"annual": round(ann, 2), "mdd": round(mdd, 2),
            "calmar": round(ann / mdd, 2) if mdd > 0 else 0,
            "final": round(eq1 / eq0, 3)}


def year_returns(curve):
    yr = defaultdict(lambda: 1.0)
    for d, e in curve: yr[d[:4]] = e
    ys = sorted(yr); prev = 1.0; out = {}
    for y in ys:
        out[y] = round((yr[y] / prev - 1) * 100, 2); prev = yr[y]
    return out


def main():
    import position_vol_sim as pv
    with gzip.open(pv.WEEKLY, "rt", encoding="utf-8") as f: weekly = json.load(f)
    with gzip.open(pv.DAILY, "rt", encoding="utf-8") as f: daily = json.load(f)
    with gzip.open(pv.INDEX, "rt", encoding="utf-8") as f: idx = json.load(f)
    all_dates, feats = build_index_features(idx)
    pv.IDXF = feats
    dates = [d for d in all_dates if d >= pv.START]
    out = {"cost": {}, "cases": {}}
    for nm, rule, fk in STRATEGIES:
        tr = align_trades(build_trades(weekly, daily, all_dates, rule, fk), dates)
        for cost, cs in ((0.15, "0.15"), (0.30, "0.30")):
            for label, pm, vg, bk in CONFIGS:
                r = simulate(tr, dates, feats, pm, vg, bk, cost)
                if not r: continue
                curve = r["curve"]
                case = {
                    "annual": r["annual"], "mdd": r["mdd"], "calmar": r["calmar"],
                    "avg_expo": r["avg_expo"],
                    "in_sample": slice_stats(curve, None, "2021-12-31"),
                    "out_sample": slice_stats(curve, "2022-01-01", None),
                    "years": year_returns(curve),
                }
                out["cases"][f"{nm}|{label}|cost{cs}"] = case
        print(f"\n=== {nm} (成本0.15%) ===", flush=True)
        print(f"{'方案':<30}{'年化':>8}{'回撤':>8}{'卡玛':>7}{'仓位':>7}{'样本内年化':>11}{'样本外年化':>11}{'样本外回撤':>11}")
        for label, pm, vg, bk in CONFIGS:
            c = out["cases"].get(f"{nm}|{label}|cost0.15")
            if not c: continue
            ins, ous = c["in_sample"], c["out_sample"]
            print(f"{label:<30}{c['annual']:>7.2f}%{c['mdd']:>7.2f}%{c['calmar']:>7.2f}"
                  f"{c['avg_expo']:>7.2f}{ins['annual']:>10.2f}%{ous['annual']:>10.2f}%{ous['mdd']:>10.2f}%")
    # 成本敏感性摘要（取 D 策略的推荐方案）
    dnm = STRATEGIES[1][0]
    out["recommend"] = {"strategy": dnm, "configs": {}}
    for label, pm, vg, bk in CONFIGS:
        a = out["cases"].get(f"{dnm}|{label}|cost0.15")
        b = out["cases"].get(f"{dnm}|{label}|cost0.30")
        if a and b:
            out["recommend"]["configs"][label] = {"cost0.15": a, "cost0.30": b}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"\n写入 {OUT}", flush=True)


if __name__ == "__main__":
    main()
