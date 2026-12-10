#!/usr/bin/env python3
"""Generate limit-up next-day performance (赚钱效应 / 涨停次日表现).

抓取最近 6 个交易日的涨停池，对前 5 日的涨停股用「今日」行情计算：
  - 今日平均涨幅（打板赚钱效应核心：昨日涨停今日平均溢价）
  - 今日上涨家数占比
  - 今日仍涨停占比（晋级率）
  - 今日最强/最弱个股

数据源（海外 runner 已验证）：
  - ak.stock_zt_pool_em(date)  每日涨停池（取代码/名称）
  - data/index.json            今日全A涨跌幅映射
  - data/boards.json           今日涨停池（用于晋级率判定）

输出 data/ztperf.json 供 App 展示。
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


def trade_dates(count: int) -> list[str]:
    """从今天往前回退，找 count 个有涨停数据的交易日（含今日），由近及远。"""
    found: list[str] = []
    today = datetime.now()
    for back in range(0, 15):
        day = (today - timedelta(days=back)).strftime("%Y%m%d")
        try:
            df = ak.stock_zt_pool_em(date=day)
            if df is not None and not df.empty:
                found.append(day)
                log(f"  交易日 {day}，涨停 {len(df)} 只")
                if len(found) >= count:
                    break
        except Exception as exc:  # noqa: BLE001
            log(f"  {day} 无数据：{type(exc).__name__}")
        time.sleep(0.3)
    return found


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

    # 今日行情映射
    index_path = DATA_DIR / "index.json"
    if not index_path.exists():
        raise SystemExit("缺少 data/index.json")
    idx = json.loads(index_path.read_text(encoding="utf-8"))
    chg_map: dict[str, float] = {}
    name_map: dict[str, str] = {}
    for s in idx.get("stocks", []):
        code = str(s.get("code", "")).zfill(6)
        try:
            chg_map[code] = float(s.get("changePercent", 0) or 0)
        except (TypeError, ValueError):
            chg_map[code] = 0.0
        name_map[code] = str(s.get("name", ""))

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
    for i, day in enumerate(dates[1:], start=1):
        log(f"处理 {label_of.get(i, f'前{i}日')} {day} 涨停股...")
        pool = zt_codes(day)
        if not pool:
            log(f"  {day} 涨停池为空，跳过")
            continue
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
