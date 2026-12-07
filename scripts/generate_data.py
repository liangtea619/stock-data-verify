#!/usr/bin/env python3
"""生成 Flutter 应用所需的静态 JSON 数据。

用法：
    python scripts/generate_data.py [--limit 40] [--days 120]

数据源：行情/估值用腾讯 spot（ak.stock_zh_a_spot_tx，含 PE-TTM/PB/市值），
K 线用新浪（ak.stock_zh_a_hist_sina），财务用 AkShare 摘要接口。
东方财富 push2 常被限流，因此不用 EM 接口。
网络失败时保留已有数据，不让工程进入不可用状态。

代理环境注意：若 pip/请求走代理导致失败，用 env -u HTTP_PROXY -u HTTPS_PROXY
              -u http_proxy -u https_proxy 前缀运行。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import akshare as ak
except ImportError:
    sys.exit("缺少 akshare，请先执行：python -m pip install akshare")

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"  # 公开目录，供 jsDelivr CDN 拉取


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def retry(fn, times: int = 3, wait: float = 1.5):
    last = None
    for i in range(times):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - 外部接口异常类型不稳定
            last = exc
            if i < times - 1:
                log(f"  第 {i + 1} 次失败：{type(exc).__name__}: {str(exc)[:80]}，重试中")
                time.sleep(wait)
    raise last


def to_num(value) -> float | None:
    if value is None:
        return None
    try:
        if value != value:
            return None
        result = float(value)
        return result if result == result else None
    except (TypeError, ValueError):
        return None


def to_text(value) -> str:
    return "" if value is None else str(value)


def sina_symbol(code: str) -> str:
    """A 股代码转新浪前缀格式（新浪不支持北交所，仅沪深）。"""
    if code.startswith(("6", "9")):
        return f"sh{code}"
    return f"sz{code}"


# 沪深蓝筹白名单：保证展示的是有代表性的标的，且新浪 K 线接口都支持
BLUECHIPS = [
    "600519", "601318", "600036", "601899", "600030",
    "000858", "000333", "000651", "002594", "300750",
    "601012", "600900", "601288", "601398", "600276",
    "002415", "600887", "601668", "600309", "000001",
    "601857", "600028", "601088", "600050", "601766",
    "600000", "601601", "601628", "000002", "002027",
    "600104", "000725", "002230", "603259", "300059",
    "002714", "600438", "601138", "603501", "688981",
]


def fetch_stock_list(limit: int) -> list[dict]:
    """腾讯 spot 一次拿全价格/涨跌幅/PE-TTM/PB/市值，比新浪源字段更全。"""
    log("拉取 A 股行情快照（腾讯源，含 PE/PB/市值）...")
    df = retry(ak.stock_zh_a_spot_tx)
    if df is None or df.empty:
        raise RuntimeError("股票列表为空")

    needed = {"code", "name", "zxj", "zdf", "pe_ttm", "pn", "zsz"}
    missing = needed - set(df.columns)
    if missing:
        raise RuntimeError(f"股票列表缺少字段：{missing}")

    df = df.copy()
    # 腾讯代码带 sh/sz/bj 前缀，剥离为 6 位；北交所新浪 K 线不支持
    df["code"] = df["code"].astype(str).str.replace(r"^(sh|sz|bj)", "", regex=True)
    df = df[df["code"].str.startswith(("0", "2", "3", "6", "9"))]
    df = df[~df["name"].astype(str).str.contains("ST", na=False)]

    if limit <= len(BLUECHIPS):
        whitelist = BLUECHIPS[:limit]
    else:
        whitelist = BLUECHIPS + [c for c in df["code"] if c not in BLUECHIPS][: limit - len(BLUECHIPS)]
    df = df[df["code"].isin(whitelist)].drop_duplicates(subset=["code"]).head(limit)

    rows = []
    for _, r in df.iterrows():
        rows.append(
            {
                "code": to_text(r["code"]),
                "name": to_text(r["name"]).strip(),
                "price": to_num(r["zxj"]),
                "changePercent": to_num(r["zdf"]),
                "pe": to_num(r["pe_ttm"]),
                "pb": to_num(r["pn"]),
                "marketCap": to_num(r["zsz"]),  # 总市值，单位亿元
            }
        )
    log(f"  股票列表 {len(rows)} 条（PE 有效 {sum(x['pe'] is not None for x in rows)} 条）")
    return rows


def fetch_kline(code: str, days: int) -> list[dict]:
    symbol = sina_symbol(code)
    df = retry(lambda: ak.stock_zh_a_hist_sina(symbol=symbol))
    if df is None or df.empty:
        return []

    mapping = {
        "date": "date",
        "open": "open",
        "close": "close",
        "high": "high",
        "low": "low",
        "volume": "volume",
        "amount": "amount",
    }
    df = df[list(mapping.keys())].tail(days)

    rows = []
    for _, r in df.iterrows():
        item = {}
        for en in mapping:
            value = r[en]
            item[en] = to_text(value)[:10] if en == "date" else to_num(value)
        if all(item.get(k) is not None for k in ("date", "open", "close", "high", "low")):
            rows.append(item)
    return rows


def fetch_finance(code: str) -> dict | None:
    try:
        df = retry(lambda: ak.stock_financial_abstract(symbol=code), times=2, wait=1.0)
        if df is None or df.empty or "指标" not in df.columns:
            return None

        # 接口返回：第一列「选项」，第二列「指标」，后续列为报告期
        periods = [c for c in df.columns if c not in {"选项", "指标"}][:8]
        result: dict[str, list] = {}
        for _, row in df.iterrows():
            key = to_text(row["指标"]).strip()
            if not key:
                continue
            values = [
                {"period": to_text(p), "value": to_num(row[p])}
                for p in periods
            ]
            result[key] = values
        return result or None
    except Exception as exc:  # noqa: BLE001 - 单只失败不影响整体
        log(f"  财务数据跳过（{type(exc).__name__}: {str(exc)[:60]}）")
        return None


def atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成股票分析 App 静态数据")
    parser.add_argument("--limit", type=int, default=40, help="股票数量，默认 40")
    parser.add_argument("--days", type=int, default=120, help="K 线天数，默认 120")
    args = parser.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now().isoformat(timespec="seconds")

    try:
        stocks = fetch_stock_list(args.limit)
    except Exception as exc:  # noqa: BLE001
        if (DATA_DIR / "index.json").exists():
            log(f"列表更新失败（{str(exc)[:80]}），保留已有数据")
            return 0
        log(f"列表更新失败且无历史数据：{exc}")
        return 1

    ok = 0
    failed = 0
    for i, stock in enumerate(stocks, 1):
        code = stock["code"]
        log(f"[{i}/{len(stocks)}] {code} {stock['name']}")
        try:
            kline = fetch_kline(code, args.days)
            if not kline:
                failed += 1
                log("  K 线为空，跳过")
                continue
            finance = fetch_finance(code)
            atomic_write(
                DATA_DIR / f"{code}.json",
                {
                    "code": code,
                    "name": stock["name"],
                    "generatedAt": generated_at,
                    "kline": kline,
                    "finance": finance,
                },
            )
            ok += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            log(f"  跳过（{type(exc).__name__}: {str(exc)[:80]}）")

    atomic_write(
        DATA_DIR / "index.json",
        {
            "generatedAt": generated_at,
            "source": "AkShare/新浪",
            "market": "A股",
            "count": len(stocks),
            "stocks": stocks,
        },
    )
    log(f"完成：{ok} 只成功，{failed} 只失败，数据目录 {DATA_DIR}")
    return 0 if ok > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
