#!/usr/bin/env python3
"""生成股票分析 App 所需的静态 JSON 数据（全 A 股分片轮转）。

用法：
    python scripts/generate_data.py [--shard N] [--shards 10] [--days 120]

分片策略：
    index.json 每次运行都写全量行情快照（腾讯 spot 一次拿 5500+ 只，约 25s）；
    K 线/财务详情按 int(code) % shards == shard 分片抓取，每周轮转一遍；
    未轮到的分片保留旧详情文件，App 端始终能看到全部股票。
    **每次运行额外强制刷新当日涨停股详情**（涨停池 stock_zt_pool_em），
    确保涨停股天天最新，不受分片轮转影响。涨停股排到抓取队首，失败不影响常规分片。
    定时 workflow 双时间点各跑一片：UTC 09:30 跑 0-4，UTC 12:00 跑 5-9（按星期）。
    首次初始化：手动触发 10 次，shard=0..9（或用 all_shards 一次跑完）。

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


def fetch_stock_list() -> list[dict]:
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


def enrich_quote_tencent(stocks: list[dict]) -> None:
    """用腾讯快照批量接口就地补齐行情字段（成交量/成交额/换手/量比/振幅/开高低/昨收）。

    akshare 腾讯 spot 不含这些字段，而同花顺式详情页与个股条件监控都依赖它们。
    腾讯 qt.gtimg.cn 一次批量 500 个代码、0.2s，全量 5000+ 只约 10 批完成。
    失败时保留原字段（值为 0），不影响 index.json 生成与 App 兼容。
    """
    import urllib.request

    def to_symbol(code: str) -> str:
        return ("sh" if code.startswith(("6", "9")) else "sz") + code

    enriched = 0
    try:
        for start in range(0, len(stocks), 450):
            batch = stocks[start:start + 450]
            symbols = ",".join(to_symbol(s["code"]) for s in batch)
            req = urllib.request.Request(
                f"https://qt.gtimg.cn/q={symbols}",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            text = urllib.request.urlopen(req, timeout=25).read().decode("gbk", "ignore")
            quote_by_code: dict[str, list[str]] = {}
            for seg in text.split(";"):
                if '="' not in seg:
                    continue
                p = seg.split('="', 1)[1].split('"')[0].split("~")
                if len(p) >= 50 and p[2]:
                    quote_by_code[p[2]] = p
            for s in batch:
                p = quote_by_code.get(s["code"])
                if not p:
                    continue
                s.update({
                    "changeAmount": to_num(p[31]) or 0.0,
                    "open": to_num(p[5]) or 0.0,
                    "prevClose": to_num(p[4]) or 0.0,
                    "high": to_num(p[33]) or 0.0,
                    "low": to_num(p[34]) or 0.0,
                    "volume": to_num(p[36]) or 0.0,
                    "amount": to_num(p[37]) or 0.0,
                    "turnover": to_num(p[38]) or 0.0,
                    "amplitude": to_num(p[43]) or 0.0,
                    "floatCap": to_num(p[44]) or 0.0,
                    "volumeRatio": to_num(p[49]) or 0.0,
                })
                enriched += 1
        log(f"  腾讯快照补齐行情字段 {enriched}/{len(stocks)} 只")
    except Exception as exc:  # noqa: BLE001 - 补字段失败不影响主流程
        log(f"  腾讯快照补字段失败（{type(exc).__name__}），保留 spot 基础字段")


def fetch_limit_up_codes() -> list[str]:
    """取最近交易日涨停股代码，用于强制刷新（涨停优先）。失败返回空列表不影响主流程。"""
    from datetime import timedelta
    log("拉取涨停池（涨停股强制刷新）...")
    today = datetime.now()
    for back in range(0, 8):
        day = (today - timedelta(days=back)).strftime("%Y%m%d")
        try:
            df = retry(lambda d=day: ak.stock_zt_pool_em(date=d), times=2, wait=1.0)
            if df is not None and not df.empty and "代码" in df.columns:
                codes = [str(x).zfill(6) for x in df["代码"].tolist()]
                log(f"  交易日 {day}，涨停 {len(codes)} 只")
                return codes
        except Exception as exc:  # noqa: BLE001
            log(f"  {day} 涨停池不可用：{type(exc).__name__}")
    log("  涨停池近 8 日无数据，跳过涨停强制刷新")
    return []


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


def calc_signals(kline: list[dict]) -> dict:
    """基于日线计算可解释的技术信号，写入详情/index 供 App 端选股筛选（零额外网络开销）。

    信号定义（全部基于截至最新交易日的收盘数据）：
      maBull         MA5 > MA10 > MA20，多头排列
      macdGolden     MACD DIF 上穿 DEA（近 3 日内金叉且当前 DIF>DEA）
      volumeBreakout 当日量 > 近 20 日均量 1.5 倍且收阳
      breakout20     收盘价创近 20 日新高（突破平台）
      pullbackMa20   回踩 MA20±2% 且收阳（低吸位）
    """
    empty = {
        "maBull": False, "macdGolden": False, "volumeBreakout": False,
        "breakout20": False, "pullbackMa20": False,
    }
    closes = [to_num(c.get("close")) for c in kline]
    closes = [c for c in closes if c is not None]
    if len(closes) < 21:
        return empty

    def sma(period: int) -> float:
        return sum(closes[-period:]) / period

    ma5, ma10, ma20 = sma(5), sma(10), sma(20)

    def ema(vals: list[float], period: int) -> list[float]:
        k = 2.0 / (period + 1)
        out = [vals[0]]
        for v in vals[1:]:
            out.append((v - out[-1]) * k + out[-1])
        return out

    ef, es = ema(closes, 12), ema(closes, 26)
    dif = [f - s for f, s in zip(ef, es)]
    dea = ema(dif, 9)
    golden = dif[-1] > dea[-1] and any(dif[i] <= dea[i] for i in range(-3, 0))

    vols = [to_num(c.get("volume")) or 0.0 for c in kline]
    vol20 = sum(vols[-21:-1]) / 20 if len(vols) >= 21 else 1.0
    vol_break = vols[-1] > vol20 * 1.5 and closes[-1] > closes[-2]
    high20 = max(closes[-21:-1]) if len(closes) >= 21 else closes[-1]
    breakout = closes[-1] >= high20
    pullback = abs(closes[-1] - ma20) / ma20 < 0.02 and closes[-1] > closes[-2]

    return {
        "maBull": ma5 > ma10 > ma20,
        "macdGolden": bool(golden),
        "volumeBreakout": bool(vol_break),
        "breakout20": bool(breakout),
        "pullbackMa20": bool(pullback),
    }


def atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成股票分析 App 静态数据（全 A 股分片）")
    parser.add_argument("--days", type=int, default=120, help="K 线天数，默认 120")
    parser.add_argument(
        "--shard", type=int, default=-1,
        help="分片编号 0..shards-1；-1 表示处理全部（首次初始化用，耗时长）",
    )
    parser.add_argument("--shards", type=int, default=10, help="分片总数，默认 10")
    args = parser.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now().isoformat(timespec="seconds")

    try:
        stocks = fetch_stock_list()
    except Exception as exc:  # noqa: BLE001
        if (DATA_DIR / "index.json").exists():
            log(f"列表更新失败（{str(exc)[:80]}），保留已有数据")
            return 0
        log(f"列表更新失败且无历史数据：{exc}")
        return 1

    # 补齐同花顺式详情页与条件监控所需行情字段
    enrich_quote_tencent(stocks)

    # 标记已有详情的股票（App 可据此判断能否进详情页）
    # 同时带上已算好的技术信号：未轮到的分片保留旧详情里的信号，不丢数据
    empty_signals = {
        "maBull": False, "macdGolden": False, "volumeBreakout": False,
        "breakout20": False, "pullbackMa20": False,
    }
    for stock in stocks:
        detail_file = DATA_DIR / f"{stock['code']}.json"
        stock["ready"] = detail_file.exists()
        signals = empty_signals.copy()
        if stock["ready"]:
            try:
                cached = json.loads(detail_file.read_text(encoding="utf-8"))
                signals = cached.get("signals") or empty_signals.copy()
            except Exception:  # noqa: BLE001 - 缓存损坏则按无信号处理
                pass
        stock["signals"] = signals

    if args.shard >= 0:
        shard_stocks = [s for s in stocks if int(s["code"]) % args.shards == args.shard]
        log(f"分片 {args.shard}/{args.shards}：本片 {len(shard_stocks)} 只，全量 {len(stocks)} 只")
    else:
        shard_stocks = stocks
        log(f"全量模式：{len(shard_stocks)} 只")

    # 涨停股强制刷新：排到队首，与本片去重（涨停股可能不在本片）
    limit_codes = set(fetch_limit_up_codes())
    code_index = {s["code"]: s for s in stocks}
    priority = [code_index[c] for c in limit_codes if c in code_index]
    seen: set[str] = set()
    targets: list[dict] = []
    for s in priority + shard_stocks:  # 涨停股在前
        if s["code"] not in seen:
            seen.add(s["code"])
            targets.append(s)
    log(f"本轮共抓 {len(targets)} 只（分片 {len(shard_stocks)} + 涨停优先 {len(priority)}，去重后）")

    ok = 0
    failed = 0
    for i, stock in enumerate(targets, 1):
        code = stock["code"]
        log(f"[{i}/{len(targets)}] {code} {stock['name']}")
        try:
            kline = fetch_kline(code, args.days)
            if not kline:
                failed += 1
                log("  K 线为空，跳过")
                continue
            finance = fetch_finance(code)
            signals = calc_signals(kline)
            atomic_write(
                DATA_DIR / f"{code}.json",
                {
                    "code": code,
                    "name": stock["name"],
                    "generatedAt": generated_at,
                    "kline": kline,
                    "finance": finance,
                    "signals": signals,
                },
            )
            stock["ready"] = True
            stock["signals"] = signals
            ok += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            log(f"  跳过（{type(exc).__name__}: {str(exc)[:80]}）")

    atomic_write(
        DATA_DIR / "index.json",
        {
            "generatedAt": generated_at,
            "source": "AkShare/腾讯+新浪",
            "market": "A股",
            "count": len(stocks),
            "readyCount": sum(1 for s in stocks if s["ready"]),
            "shard": args.shard,
            "shards": args.shards,
            "stocks": stocks,
        },
    )
    log(f"完成：本片 {ok} 只成功，{failed} 只失败；全量 {len(stocks)} 只，"
        f"已就绪 {sum(1 for s in stocks if s['ready'])} 只")
    return 0 if ok > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
