#!/usr/bin/env python3
"""Generate limit-up next-day performance (赚钱效应 / 涨停次日表现).

抓取最近 6 个交易日的涨停池，对前 5 日的涨停股用「今日」行情计算：
  - 今日平均涨幅（打板赚钱效应核心：昨日涨停今日平均溢价）
  - 今日上涨家数占比
  - 今日仍涨停占比（晋级率）
  - 今日最强/最弱个股

数据源（海外 runner 已验证）：
  - ak.stock_zt_pool_em(date)  每日涨停池（取代码/名称）
  - qt.gtimg.cn                近 5 日涨停股今日涨跌幅映射（按代码批量直连腾讯快照，
                               不再依赖全量 index.json —— index 已停止每日全量抓取）
  - data/boards.json           今日涨停池（用于晋级率判定）

输出 data/ztperf.json 供 App 展示。
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from trade_calendar import recent_trade_dates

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


def trade_dates(count: int) -> list[str]:
    """最近 count 个交易日（含最近交易日），由近及远。

    必须用交易日历判定交易日，不能靠「涨停池接口非空」反推 —— 东财涨停池在
    周末/节假日会静默返回上一交易日数据，2026-12-12(周六) 就因此把 12-11 的
    数据写成 tradeDate=20261212，污染了 App 的新鲜度基准与情绪快照日期对齐。
    """
    dates = recent_trade_dates(count)
    for day in dates:
        log(f"  交易日 {day}")
    return dates


def zt_codes(date: str) -> list[dict]:
    """取某交易日涨停池的代码与名称。"""
    df = retry(lambda: ak.stock_zt_pool_em(date=date))
    if df is None or df.empty:
        return []
    rows = []
    for _, r in df.iterrows():
        code = str(r.get("代码", "")).zfill(6)
        name = str(r.get("名称", "")).strip()
        if code.isdigit():
            rows.append({"code": code, "name": name})
    return rows


def fetch_quotes(codes: list[str]) -> tuple[dict[str, float], dict[str, str]]:
    """直连腾讯快照批量取今日涨跌幅与名称（50 只/批，几秒完成）。

    只查近 5 日涨停股（约 200-400 只），不再依赖 1.6MB 的全量 index.json。
    """
    import urllib.request

    def symbol(code: str) -> str:
        if code.startswith(("6", "9")):
            return "sh" + code
        if code.startswith(("8", "4")) or code.startswith("920"):
            return "bj" + code
        return "sz" + code

    chg_map: dict[str, float] = {}
    name_map: dict[str, str] = {}
    for start in range(0, len(codes), 50):
        batch = codes[start:start + 50]
        query = ",".join(symbol(c) for c in batch)
        import http_guard as guard
        try:
            text = guard.http_get(
                f"https://qt.gtimg.cn/q={query}",
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"},
                timeout=20, retries=1, encoding="gbk",
            )
        except Exception as exc:  # noqa: BLE001 - 单批失败不阻塞其余批次
            log(f"  腾讯快照批次失败（{type(exc).__name__}），跳过 {len(batch)} 只")
            continue
        for seg in text.split(";"):
            if '="' not in seg:
                continue
            p = seg.split('="', 1)[1].split('"')[0].split("~")
            if len(p) < 50 or not p[2]:
                continue
            code = p[2].zfill(6)
            if p[1]:
                name_map[code] = p[1].strip()
            try:
                chg_map[code] = float(p[32] or 0)
            except (TypeError, ValueError):
                chg_map[code] = 0.0
        time.sleep(0.1)
    log(f"  腾讯快照取到 {len(chg_map)}/{len(codes)} 只今日涨跌幅")
    return chg_map, name_map


def atomic_write(payload: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    target = DATA_DIR / "ztperf.json"
    tmp = DATA_DIR / "ztperf.json.tmp"
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp.replace(target)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成涨停次日表现（赚钱效应）数据")
    parser.add_argument("--days", type=int, default=5, help="回溯交易日数量（不含今日）")
    args = parser.parse_args()

    # 今日涨停池（晋级率判定）
    today_zt: set[str] = set()
    boards_path = DATA_DIR / "boards.json"
    if boards_path.exists():
        boards = json.loads(boards_path.read_text(encoding="utf-8"))
        today_zt = {
            str(s.get("code", "")).zfill(6)
            for ind in boards.get("industry", [])
            for s in ind.get("stocks", [])
        }

    log(f"查找最近 {args.days + 1} 个交易日...")
    dates = trade_dates(args.days + 1)
    if len(dates) < 2:
        raise SystemExit("有效交易日不足 2 个，无法计算次日表现")
    today = dates[0]

    results = []
    label_of = {1: "昨日", 2: "前2日", 3: "前3日", 4: "前4日", 5: "前5日"}

    # 先取齐各日涨停池，再按这批代码直连腾讯快照取今日涨跌幅（按需，只查涨停股）
    pools: list[tuple[int, str, list[dict]]] = []
    for i, day in enumerate(dates[1:], start=1):
        log(f"处理 {label_of.get(i, f'前{i}日')} {day} 涨停股池...")
        pool = zt_codes(day)
        if not pool:
            log(f"  {day} 涨停池为空，跳过")
            continue
        pools.append((i, day, pool))
    pool_codes = sorted({it["code"] for _, _, p in pools for it in p})
    log(f"直连腾讯快照取 {len(pool_codes)} 只涨停股今日涨跌幅...")
    chg_map, name_map = fetch_quotes(pool_codes) if pool_codes else ({}, {})
    if not chg_map:
        raise SystemExit("今日涨跌幅获取失败（腾讯快照不可达），保留已有 ztperf.json")

    for i, day, pool in pools:
        changes = []
        up = 0
        down = 0
        flat = 0
        again = 0
        best = None
        worst = None
        for item in pool:
            code = item["code"]
            if code not in chg_map:
                continue  # 今日无行情（停牌/退市）
            chg = chg_map[code]
            changes.append(chg)
            if chg > 0:
                up += 1
            elif chg < 0:
                down += 1
            else:
                flat += 1
            if code in today_zt:
                again += 1
            nm = name_map.get(code) or item["name"]
            if best is None or chg > best[1]:
                best = (nm, chg, code)
            if worst is None or chg < worst[1]:
                worst = (nm, chg, code)

        n = len(changes)
        avg = round(sum(changes) / n, 2) if n else 0.0
        up_rate = round(up / n * 100, 1) if n else 0.0
        again_rate = round(again / n * 100, 1) if n else 0.0
        results.append({
            "label": label_of.get(i, f"前{i}日"),
            "date": day,
            "ztCount": len(pool),
            "validCount": n,
            "avgChange": avg,
            "upCount": up,
            "downCount": down,
            "flatCount": flat,
            "upRate": up_rate,
            "againCount": again,
            "againRate": again_rate,
            "best": {"name": best[0], "chg": round(best[1], 2), "code": best[2]} if best else None,
            "worst": {"name": worst[0], "chg": round(worst[1], 2), "code": worst[2]} if worst else None,
        })
        log(
            f"  {label_of.get(i, day)}: 涨停{len(pool)}只 有效{n}只 今日均涨{avg:+.2f}% "
            f"上涨{up_rate:.0f}% 晋级{again}({again_rate:.0f}%)"
        )
        time.sleep(0.3)

    atomic_write({
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "tradeDate": today,
        "days": results,
    })
    log(f"完成：data/ztperf.json，共 {len(results)} 组")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
