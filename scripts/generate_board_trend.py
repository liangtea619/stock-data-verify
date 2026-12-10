#!/usr/bin/env python3
"""Generate Top board trend (Top板块走势 / 主线持续性判断).

对当日资金榜净流入 Top 的板块，拉近 15 个交易日板块指数，计算：
  - 5日/10日涨幅（趋势强度）
  - 走势形态：主升 / 走强 / 震荡 / 退潮（按近5日涨幅 + 均线斜率）
  - 今日涨跌
  - 近15日收盘价序列（App 画迷你走势线）

数据源（海外 runner 已验证可达）：
  - data/flow.json        资金榜（取净流入 Top 板块名，同花顺口径）
  - ak.stock_board_industry_index_ths(symbol)  行业板块指数历史
  - ak.stock_board_concept_index_ths(symbol)   概念板块指数历史

输出 data/boardtrend.json 供 App 展示。
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

try:
    import akshare as ak
except ImportError:
    raise SystemExit("缺少 akshare，请先执行：python -m pip install akshare")

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def retry(fn, times: int = 3, wait: float = 2.0):
    last = None
    for i in range(times):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i < times - 1:
                log(f"  第 {i + 1} 次失败：{type(exc).__name__}: {str(exc)[:70]}，重试")
                time.sleep(wait)
    raise last


def num(v) -> float:
    try:
        f = float(v)
        return 0.0 if f != f else f
    except (TypeError, ValueError):
        return 0.0


def shape_of(closes: list[float]) -> str:
    """走势形态：近5日涨幅 + 后半段斜率。"""
    if len(closes) < 5:
        return "数据不足"
    last = closes[-1]
    c5 = closes[-6] if len(closes) >= 6 else closes[0]
    c10 = closes[-11] if len(closes) >= 11 else closes[0]
    r5 = (last / c5 - 1) * 100 if c5 else 0
    r10 = (last / c10 - 1) * 100 if c10 else 0
    # 近5日斜率：最后3根相对前段
    seg = closes[-5:]
    slope = (seg[-1] - seg[0]) / seg[0] * 100 if seg[0] else 0
    if r5 >= 5 and slope >= 2:
        return "主升"
    if r5 >= 2 and slope >= 0:
        return "走强"
    if r5 <= -5 or slope <= -4:
        return "退潮"
    if r10 >= 3:
        return "震荡走高"
    return "震荡"


def trend_for(name: str, is_concept: bool) -> dict | None:
    fn = ak.stock_board_concept_index_ths if is_concept else ak.stock_board_industry_index_ths
    end = datetime.now()
    start = end - timedelta(days=40)
    try:
        df = retry(
            lambda: fn(
                symbol=name,
                start_date=start.strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"),
            ),
            times=2,
            wait=1.5,
        )
    except Exception as exc:  # noqa: BLE001
        log(f"  {name} 走势获取失败：{type(exc).__name__}: {str(exc)[:70]}")
        return None
    if df is None or df.empty or "收盘价" not in df.columns:
        return None
    closes = [round(num(v), 2) for v in df["收盘价"].tolist()]
    dates = [str(v) for v in df["日期"].tolist()]
    if len(closes) < 3:
        return None
    closes = closes[-15:]
    dates = dates[-15:]
    last = closes[-1]
    def chg(base: float) -> float:
        return round((last / base - 1) * 100, 2) if base else 0.0
    r5 = chg(closes[-6]) if len(closes) >= 6 else 0.0
    r10 = chg(closes[-11]) if len(closes) >= 11 else 0.0
    r1 = chg(closes[-2]) if len(closes) >= 2 else 0.0
    # 归一化到 0-100 便于 App 画折线（以区间最低为 0，最高为 100）
    lo, hi = min(closes), max(closes)
    span = hi - lo
    norm = [round((c - lo) / span * 100, 1) if span else 50.0 for c in closes]
    return {
        "name": name,
        "chg1": r1,
        "chg5": r5,
        "chg10": r10,
        "shape": shape_of(closes),
        "dates": dates,
        "closes": closes,
        "norm": norm,
    }


def atomic_write(payload: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    target = DATA_DIR / "boardtrend.json"
    tmp = DATA_DIR / "boardtrend.json.tmp"
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp.replace(target)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成Top板块走势数据")
    parser.add_argument("--industry", type=int, default=12, help="行业Top数量")
    parser.add_argument("--concept", type=int, default=8, help="概念Top数量")
    args = parser.parse_args()

    flow_path = DATA_DIR / "flow.json"
    if not flow_path.exists():
        raise SystemExit("缺少 data/flow.json（需先运行资金榜）")
    flow = json.loads(flow_path.read_text(encoding="utf-8"))

    ind_top = sorted(flow.get("industry", []), key=lambda x: -num(x.get("net")))[:args.industry]
    con_top = sorted(flow.get("concept", []), key=lambda x: -num(x.get("net")))[:args.concept]

    industry = []
    for s in ind_top:
        name = s.get("name", "").strip()
        if not name:
            continue
        log(f"行业 {name} ...")
        t = trend_for(name, is_concept=False)
        if t:
            t["net"] = round(num(s.get("net")), 2)
            t["leader"] = s.get("leader", "")
            industry.append(t)
            log(f"  5日 {t['chg5']:+.2f}% 10日 {t['chg10']:+.2f}% 形态 {t['shape']}")
        time.sleep(0.3)

    concept = []
    for s in con_top:
        name = s.get("name", "").strip()
        if not name:
            continue
        log(f"概念 {name} ...")
        t = trend_for(name, is_concept=True)
        if t:
            t["net"] = round(num(s.get("net")), 2)
            t["leader"] = s.get("leader", "")
            concept.append(t)
            log(f"  5日 {t['chg5']:+.2f}% 10日 {t['chg10']:+.2f}% 形态 {t['shape']}")
        time.sleep(0.3)

    atomic_write({
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "tradeDate": flow.get("tradeDate", ""),
        "industry": industry,
        "concept": concept,
    })
    log(f"完成：行业 {len(industry)} / 概念 {len(concept)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
