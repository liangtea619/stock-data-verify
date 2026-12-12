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
from datetime import datetime, timedelta, timezone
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


BJ = timezone(timedelta(hours=8))


def latest_trade_date() -> str:
    """回退找最近有涨停数据的交易日。

    坑：东财涨停池对周末/节假日会「静默返回上一交易日的数据」，不能用接口非空
    反推传入日期就是交易日（2026-12-12 周六早上就把 12-11 的 57 只标成了 12-12，
    进而让 App 的新鲜度基准错乱）。这里先按北京时间枚举工作日（收盘 15:30 前
    不算当日）作为候选，再验证涨停池是否有数据，绝不会把周末写成 tradeDate。
    """
    now = datetime.now(BJ)
    cur = now if (now.hour * 60 + now.minute) >= 15 * 60 + 30 else now - timedelta(days=1)
    candidates = []
    for _ in range(8):
        if cur.weekday() < 5:
            candidates.append(cur.strftime("%Y%m%d"))
        cur -= timedelta(days=1)
    for day in candidates:
        try:
            df = ak.stock_zt_pool_em(date=day)
            if df is not None and not df.empty:
                log(f"  交易日 {day}，涨停 {len(df)} 只")
                return day
        except Exception as exc:  # noqa: BLE001
            log(f"  {day} 无数据：{type(exc).__name__}")
    raise RuntimeError("近 8 个工作日未找到有效涨停数据")


def fetch_zt_stocks(date: str) -> list[dict]:
    df = retry(lambda: ak.stock_zt_pool_em(date=date))
    if df is None or df.empty:
        raise RuntimeError("涨停池为空")
    needed = {"代码", "名称", "所属行业", "连板数", "涨停统计"}
    if not needed.issubset(set(df.columns)):
        raise RuntimeError(f"涨停池缺字段：{needed - set(df.columns)}")

    def num(key, default=0.0):
        try:
            v = float(r.get(key))
            return v if v == v else default
        except (TypeError, ValueError):
            return default

    defYi = 1e8  # 元 -> 亿元
    rows = []
    for _, r in df.iterrows():
        rows.append({
            "code": str(r["代码"]).zfill(6),
            "name": str(r["名称"]).strip(),
            "industry": str(r["所属行业"]).strip() if r.get("所属行业") == r.get("所属行业") else "其他",
            "streak": int(num("连板数")),
            "times": str(r.get("涨停统计", "")).strip(),
            "changePct": round(num("涨跌幅"), 2),
            "price": round(num("最新价"), 2),
            "amount": round(num("成交额") / defYi, 2),       # 成交额（亿元）
            "floatCap": round(num("流通市值") / defYi, 1),   # 流通市值（亿元）
            "totalCap": round(num("总市值") / defYi, 1),     # 总市值（亿元）
            "turnover": round(num("换手率"), 2),              # 换手率（%）
            "sealFunds": round(num("封板资金") / defYi, 2),  # 封板资金（亿元）
            "firstSeal": _seal_time(r.get("首次封板时间")),
            "lastSeal": _seal_time(r.get("最后封板时间")),
            "broken": int(num("炸板次数")),                   # 炸板次数
        })
    return rows


def _seal_time(value) -> str:
    """把 092500 转成 09:25:00；异常值原样返回。"""
    s = str(value).strip()
    if len(s) == 6 and s.isdigit():
        return f"{s[:2]}:{s[2:4]}:{s[4:]}"
    return s


def build_industry_ranking(stocks: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for s in stocks:
        groups[s["industry"] or "其他"].append(s)
    result = []
    for name, items in groups.items():
        result.append({
            "name": name,
            "count": len(items),
            "stocks": sorted(items, key=lambda y: (-y["streak"], -y["sealFunds"])),
        })
    return sorted(result, key=lambda x: (-x["count"], x["name"]))


def build_concept_ranking(stocks: list[dict]) -> list[dict]:
    """概念榜：同花顺概念板块的题材热度（驱动事件 + 成分股数量）。

    海外 runner 上东财概念成分接口被限流/502，同花顺龙头股字段是 `--` 占位符，
    无法算「概念涨停数」。因此退而求其次：展示按成分股数量排序的活跃概念，
    count 字段复用为成分股数量，App 端标注为「题材热度」而非涨停数。
    """
    try:
        summary = retry(lambda: ak.stock_board_concept_summary_ths(), times=2)
        if summary is None or summary.empty:
            return []
    except Exception as exc:  # noqa: BLE001
        log(f"  概念板块列表获取失败：{type(exc).__name__}: {str(exc)[:80]}")
        return []

    ranking: list[dict] = []
    for _, row in summary.iterrows():
        concept = str(row.get("概念名称", "")).strip()
        if not concept:
            continue
        try:
            members = int(float(row.get("成分股数量", 0)))
        except (TypeError, ValueError):
            members = 0
        ranking.append({
            "name": concept,
            "count": members,
            "stocks": [],
            "event": str(row.get("驱动事件", "")).strip()[:80],
        })
    return sorted(ranking, key=lambda x: -x["count"])[:30]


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
