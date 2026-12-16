#!/usr/bin/env python3
"""Generate board limit-up ranking data for the App.

Data sources (verified on overseas GitHub runner + local):
  - ak.stock_zt_pool_em(date)  -> limit-up stocks with 所属行业 + 详细字段
  - 同花顺涨停池 dataapi/limit_up/limit_up_pool -> 每只涨停股的 reason_type（涨停原因概念标签）

Output: data/boards.json consumed by the App's Board page.
行业板：用东财涨停池的「所属行业」聚合，count = 涨停数。
概念板：用同花顺涨停池的「涨停原因」标签聚合，count = 该概念当日涨停数，按涨停数降序；
        stocks 填入该概念下的涨停股明细（东财详情优先，同花顺字段兜底）。
        不再用「成分股数量」当 count——那不是涨停数，App 文案也因此误导成“X 只成分”。

同花顺涨停池接口字段（每只涨停股）：
  code / name / reason_type(涨停原因, 用 + 分隔多个概念) / high_days(如 4天3板)
  change_rate / latest / currency_value(流通市值) / order_amount(封单额)
  turnover_rate / open_num(炸板次数) / first_limit_up_time / last_limit_up_time
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import akshare as ak
except ImportError:
    raise SystemExit("缺少 akshare，请先执行：python -m pip install akshare")

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

BJ = timezone(timedelta(hours=8))
THS_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://data.10jqka.com.cn/",
}
THS_FIELDS = "199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004"


def log(msg: str) -> None:
    print(f"[{datetime.now(BJ):%H:%M:%S}] {msg}", flush=True)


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
    """回退找最近有涨停数据的交易日。

    坑：东财涨停池对周末/节假日会「静默返回上一交易日的数据」，不能用接口非空
    反推传入日期就是交易日（2026-12-12 周六早上就把 12-11 的 57 只标成了 12-12，
    进而让 App 的新鲜度基准错乱）。这里先按北京时间枚举工作日（收盘 17:00 前
    不算当日）作为候选，再验证涨停池是否有数据，绝不会把周末写成 tradeDate。
    """
    now = datetime.now(BJ)
    cur = now if (now.hour * 60 + now.minute) >= 17 * 60 else now - timedelta(days=1)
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
    """把 092500 / 94554 转成 09:25:00 / 09:45:54；已是 HH:MM:SS 原样返回。"""
    s = str(value).strip()
    if s.isdigit():
        s = s.zfill(6)
        return f"{s[:2]}:{s[2:4]}:{s[4:]}"
    return s


# ---------------- 同花顺涨停池：涨停原因概念标签 ----------------

def _http_get(url: str, headers: dict, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")


def fetch_ths_limit_pool(date: str) -> list[dict]:
    """直连同花顺涨停池，返回当日涨停股（含 reason_type 涨停原因概念标签）。

    每页上限 200，分页拉全（涨停一般 < 200 只，通常一页即够）。
    """
    out: list[dict] = []
    page = 1
    while page <= 5:
        url = (
            "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool"
            f"?page={page}&limit=200&field={THS_FIELDS}"
            "&filter=HS,GEM2STAR&order_field=330324&order_type=0"
            f"&date={date}"
        )
        raw = retry(lambda: _http_get(url, THS_UA))
        data = json.loads(raw)
        if data.get("status_code") != 0:
            raise RuntimeError(f"THS status={data.get('status_code')} msg={data.get('status_msg')}")
        payload = data.get("data") or {}
        info = payload.get("info") or []
        out.extend(info)
        page_info = payload.get("page") or {}
        pages = int(page_info.get("count") or 1)
        log(f"  同花顺涨停池第 {page}/{pages} 页：{len(info)} 只，累计 {len(out)} 只")
        if page >= pages or not info:
            break
        page += 1
        time.sleep(0.4)
    return out


def _num(v, default=0.0) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _streak(high_days: str) -> int:
    """从「4天3板」「2天2板」「首板」解析连板数。"""
    s = str(high_days or "").strip()
    m = re.search(r"(\d+)\s*天\s*(\d+)\s*板", s)
    if m:
        return int(m.group(2))
    if "首板" in s:
        return 1
    return 1


def _unix_hms(v) -> str:
    try:
        ts = int(float(v))
        if ts <= 0:
            return ""
        return datetime.fromtimestamp(ts, BJ).strftime("%H:%M:%S")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def parse_ths_reasons(item: dict) -> list[str]:
    """把 reason_type 按 +／＋ 拆成概念标签，去重保序。"""
    rt = str(item.get("reason_type") or "").strip()
    seen: set[str] = set()
    out: list[str] = []
    for part in re.split(r"[+＋]", rt):
        tag = part.strip()
        if tag and tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out


def _ths_stock(item: dict) -> dict:
    """同花顺字段兜底转换成 App BoardStock 结构。"""
    return {
        "code": str(item.get("code") or "").zfill(6),
        "name": str(item.get("name") or "").strip(),
        "industry": "",
        "streak": _streak(item.get("high_days")),
        "times": str(item.get("high_days") or "").strip(),
        "changePct": round(_num(item.get("change_rate")), 2),
        "price": round(_num(item.get("latest")), 2),
        "amount": 0.0,
        "floatCap": round(_num(item.get("currency_value")) / 1e8, 1),
        "totalCap": 0.0,
        "turnover": round(_num(item.get("turnover_rate")), 2),
        "sealFunds": round(_num(item.get("order_amount")) / 1e8, 2),
        "firstSeal": _unix_hms(item.get("first_limit_up_time")),
        "lastSeal": _unix_hms(item.get("last_limit_up_time")),
        "broken": int(_num(item.get("open_num"))),
    }


def build_concept_ranking(ths_items: list[dict], em_by_code: dict[str, dict]) -> list[dict]:
    """按同花顺涨停原因标签聚合，count = 该概念当日涨停数，按涨停数降序。

    - ths_items 来自同花顺涨停池（含 reason_type）。
    - em_by_code 是东财涨停池 code->详情 映射；命中则用完整详情（成交额/总市值等），
      未命中则用同花顺字段兜底，保证每只概念涨停股都有明细可点。
    """
    groups: dict[str, dict[str, dict]] = defaultdict(dict)
    for item in ths_items:
        code = str(item.get("code") or "").zfill(6)
        if not code.isdigit():
            continue
        for concept in parse_ths_reasons(item):
            groups[concept][code] = item

    ranking: list[dict] = []
    for name, code_map in groups.items():
        stocks = []
        for code, item in code_map.items():
            stocks.append(em_by_code.get(code) or _ths_stock(item))
        stocks.sort(key=lambda y: (-y["streak"], -y["sealFunds"]))
        ranking.append({
            "name": name,
            "count": len(stocks),
            "stocks": stocks,
            "event": "",
        })
    return sorted(ranking, key=lambda x: (-x["count"], x["name"]))[:40]


def load_old_concept() -> list[dict]:
    """同花顺抓取失败时保留上一版概念榜，绝不写空榜单。"""
    try:
        old = json.loads((DATA_DIR / "boards.json").read_text(encoding="utf-8"))
        return old.get("concept") or []
    except Exception:  # noqa: BLE001
        return []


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
    parser.add_argument("--skip-concept", action="store_true", help="跳过概念板块抓取（省时）")
    args = parser.parse_args()

    log("查找最近交易日涨停股池...")
    date = latest_trade_date()
    stocks = fetch_zt_stocks(date)
    log(f"涨停股 {len(stocks)} 只（东财涨停池）")

    industry = build_industry_ranking(stocks)
    log(f"行业榜 {len(industry)} 个板块，Top3: {[(x['name'], x['count']) for x in industry[:3]]}")

    if args.skip_concept:
        concept = load_old_concept()
        log(f"跳过概念抓取，沿用已有概念榜 {len(concept)} 个板块")
    else:
        try:
            ths_items = fetch_ths_limit_pool(date)
            if not ths_items:
                raise RuntimeError("同花顺涨停池为空")
            log(f"同花顺涨停池 {len(ths_items)} 只，按涨停原因聚合概念...")
            em_by_code = {s["code"]: s for s in stocks}
            concept = build_concept_ranking(ths_items, em_by_code)
            if not concept:
                raise RuntimeError("概念榜聚合结果为空")
            log(f"概念榜 {len(concept)} 个板块，Top5: {[(x['name'], x['count']) for x in concept[:5]]}")
        except Exception as exc:  # noqa: BLE001
            log(f"  同花顺涨停池抓取失败：{type(exc).__name__}: {str(exc)[:100]}，保留已有概念榜")
            concept = load_old_concept()

    atomic_write({
        "generatedAt": datetime.now(BJ).isoformat(timespec="seconds"),
        "tradeDate": date,
        "limitUpCount": len(stocks),
        "industry": industry,
        "concept": concept,
        "conceptSource": "同花顺涨停池涨停原因标签 · count=涨停数",
    })
    log("完成：data/boards.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
