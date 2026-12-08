#!/usr/bin/env python3
"""Generate board limit-up ranking data for the App.

Data sources (verified on overseas GitHub runner):
  - ak.stock_zt_pool_em(date)  -> limit-up stocks with 所属行业 (industry)
  - ak.stock_board_concept_cons_ths(symbol) -> concept constituents (if available)
  - ak.stock_board_concept_summary_ths() -> concept board list

Output: data/boards.json consumed by the App's Board page.
行业板：直接用涨停池的「所属行业」字段聚合。
概念板：用同花顺概念板块列表反查成分股，与涨停股求交集。
"""

from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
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


def latest_trade_date() -> str:
    """回退找最近有涨停数据的交易日（周末/节假日涨停池为空）。"""
    today = datetime.now()
    for back in range(0, 8):
        day = (today - timedelta(days=back)).strftime("%Y%m%d")
        try:
            df = ak.stock_zt_pool_em(date=day)
            if df is not None and not df.empty:
                log(f"  交易日 {day}，涨停 {len(df)} 只")
                return day
        except Exception as exc:  # noqa: BLE001
            log(f"  {day} 无数据：{type(exc).__name__}")
    raise RuntimeError("近 8 天未找到有效涨停数据")


def fetch_zt_stocks(date: str) -> list[dict]:
    df = retry(lambda: ak.stock_zt_pool_em(date=date))
    if df is None or df.empty:
        raise RuntimeError("涨停池为空")
    needed = {"代码", "名称", "所属行业", "连板数", "涨停统计"}
    if not needed.issubset(set(df.columns)):
        raise RuntimeError(f"涨停池缺字段：{needed - set(df.columns)}")

    rows = []
    for _, r in df.iterrows():
        def num(key, default=0):
            try:
                v = float(r.get(key))
                return int(v) if v == v else default
            except (TypeError, ValueError):
                return default

        rows.append({
            "code": str(r["代码"]).zfill(6),
            "name": str(r["名称"]).strip(),
            "industry": str(r["所属行业"]).strip() if r.get("所属行业") == r.get("所属行业") else "其他",
            "streak": num("连板数"),
            "times": str(r.get("涨停统计", "")).strip(),
        })
    return rows


def build_industry_ranking(stocks: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for s in stocks:
        groups[s["industry"] or "其他"].append(s)
    result = []
    for name, items in groups.items():
        result.append({
            "name": name,
            "count": len(items),
            "stocks": [
                {"code": x["code"], "name": x["name"], "streak": x["streak"]}
                for x in sorted(items, key=lambda y: -y["streak"])
            ],
        })
    return sorted(result, key=lambda x: (-x["count"], x["name"]))


def build_concept_ranking(stocks: list[dict], max_boards: int = 80) -> list[dict]:
    """反查概念板块成分股，统计涨停数。同花顺接口不可用则返回空列表。"""
    try:
        summary = retry(lambda: ak.stock_board_concept_summary_ths(), times=2)
        if summary is None or summary.empty:
            return []
        name_col = "概念名称" if "概念名称" in summary.columns else summary.columns[1]
        concepts = [str(x).strip() for x in summary[name_col].tolist() if str(x).strip()][:max_boards]
    except Exception as exc:  # noqa: BLE001
        log(f"  概念板块列表获取失败：{type(exc).__name__}: {str(exc)[:80]}")
        return []

    zt_map = {s["code"]: s for s in stocks}
    ranking: list[dict] = []
    for i, concept in enumerate(concepts, 1):
        try:
            cons = ak.stock_board_concept_cons_ths(symbol=concept)
            if cons is None or cons.empty:
                continue
            code_col = "代码" if "代码" in cons.columns else cons.columns[0]
            codes = {str(x).zfill(6) for x in cons[code_col].tolist()}
            hit = [zt_map[c] for c in codes if c in zt_map]
            if hit:
                ranking.append({
                    "name": concept,
                    "count": len(hit),
                    "stocks": [
                        {"code": x["code"], "name": x["name"], "streak": x["streak"]}
                        for x in sorted(hit, key=lambda y: -y["streak"])
                    ],
                })
            if i % 10 == 0:
                log(f"  概念进度 {i}/{len(concepts)}，命中 {len(ranking)} 个板块")
            time.sleep(0.3)  # 限速，避免被同花顺封
        except Exception as exc:  # noqa: BLE001
            log(f"  概念 {concept} 跳过：{type(exc).__name__}: {str(exc)[:60]}")
    return sorted(ranking, key=lambda x: (-x["count"], x["name"]))


def atomic_write(payload: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    target = DATA_DIR / "boards.json"
    tmp = DATA_DIR / "boards.json.tmp"
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp.replace(target)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成板块涨停榜数据")
    parser.add_argument("--skip-concept", action="store_true", help="跳过概念板块反查（省时）")
    args = parser.parse_args()

    log("查找最近交易日涨停股池...")
    date = latest_trade_date()
    stocks = fetch_zt_stocks(date)
    log(f"涨停股 {len(stocks)} 只")

    industry = build_industry_ranking(stocks)
    log(f"行业榜 {len(industry)} 个板块，Top3: {[(x['name'], x['count']) for x in industry[:3]]}")

    concept = [] if args.skip_concept else build_concept_ranking(stocks)
    log(f"概念榜 {len(concept)} 个板块，Top3: {[(x['name'], x['count']) for x in concept[:3]]}")

    atomic_write({
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "tradeDate": date,
        "limitUpCount": len(stocks),
        "industry": industry,
        "concept": concept,
    })
    log(f"完成：data/boards.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
