"""统一数据源优先级路由（限流治理版）。

- 涨停池：同花顺优先（原因/连板/封板不可替代）→ 东财；
- 跌停池：东财（同花顺无公开跌停池）；
- 近1年日K：腾讯前复权主抓 → 新浪 → 东财 → 同花顺兜底，
  把同花顺配额留给涨停原因，避免批量K线把涨停池一起打进 403/429。
所有请求统一经 http_guard 限速/限流冷却/缓存，遇 429/403 立即切源。
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import http_guard as guard

BJ = timezone(timedelta(hours=8))
# K 线抓取并发闸门：避免多线程同时打同花顺触发 403/429
_KLINE_GATE = threading.Semaphore(2)
# 历史接口内容稳定，缓存一周；当日接口只缓存 10 分钟
HISTORY_TTL = 7 * 86400
TODAY_TTL = 600

THS_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://data.10jqka.com.cn/",
}
EM_UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}
QQ_UA = {"User-Agent": "Mozilla/5.0"}
THS_FIELDS = "199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004"

THS_ZT_URL = (
    "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool?"
    + "page={page}&limit=200&field=" + THS_FIELDS
    + "&filter=HS,GEM2STAR&order_field=330324&order_type=0&date={date}"
)
EM_ZT_URL = (
    "https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
    "&dpt=wz.ztzt&Pageindex={page}&pagesize=200&sort=fbt%3Aasc&date={date}"
)
# 跌停池不支持按 fbt 升序（会返回 tc>0 但 pool=[] 的空列表），必须按 zdp 降序
EM_DT_URL = (
    "https://push2ex.eastmoney.com/getTopicDTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
    "&dpt=wz.ztzt&Pageindex={page}&pagesize=200&sort=zdp%3Adesc&date={date}"
)
THS_KLINE_URL = "https://d.10jqka.com.cn/v6/line/hs_{code}/01/last360.js"
# 腾讯前复权 K 线有 3 个等价入口，数据口径完全一致。
# stgw/WAF 会按「域名 + 出口IP + 时间」动态对某个入口返回 501 拦截页，
# 因此不固定单一 host，而是按入口健康度轮换（根治 501 的关键）。
TENCENT_KLINE_ENTRIES = (
    ("web", "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={full},day,{beg},{end},320,qfq"),
    ("proxy", "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get?param={full},day,{beg},{end},320,qfq"),
    ("ifzq", "https://ifzq.gtimg.cn/appstock/app/fqkline/get?param={full},day,{beg},{end},320,qfq"),
)
QQ_KLINE_URL = TENCENT_KLINE_ENTRIES[0][1]
EM_KLINE_URL = (
    "https://push2his.eastmoney.com/api/qt/stock/kline/get?"
    "secid={secid}&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
    "&klt=101&fqt=1&beg={beg}&end={end}"
)
SINA_KLINE_URL = (
    "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_x=/"
    "CN_MarketDataService.getKLineData?symbol={full}&scale=240&ma=no&datalen=320"
)
KLINE_DAYS = 250
MAX_PAGES = 5


def _log(msg: str) -> None:
    print(f"[sources] {msg}", flush=True)


def http_get(
    url: str,
    headers: dict | None = None,
    timeout: int = 12,
    retries: int = 1,
    cache_ttl: float = 0.0,
    cooldown: bool = True,
) -> str:
    """统一走限流防护层；保留旧签名便于其他脚本直接复用。"""
    return guard.http_get(
        url, headers=headers or QQ_UA, timeout=timeout,
        retries=retries, cache_ttl=cache_ttl, cooldown=cooldown,
    )


def _json(url: str, headers: dict | None = None, cache_ttl: float = 0.0) -> dict:
    return json.loads(http_get(url, headers, cache_ttl=cache_ttl))


def _split_tags(raw: Any) -> list[str]:
    text = str(raw or "").replace("＋", "+").replace("、", "+")
    out: list[str] = []
    for part in text.split("+"):
        tag = part.strip()
        if tag and tag not in out:
            out.append(tag)
    return out


def _ts_to_hms(ts: Any) -> str:
    try:
        n = int(float(ts))
        if n <= 0:
            return ""
        return datetime.fromtimestamp(n, BJ).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return ""


def _streak_of(high_days: Any) -> int:
    m = re.search(r"(\d+)天(\d+)板", str(high_days or ""))
    if m:
        return int(m.group(2))
    return 1 if str(high_days or "").strip() else 0


def _get_full_code(code: str) -> str:
    code = str(code).zfill(6)
    if code.startswith(("5", "6", "9")):
        return "sh" + code
    if code.startswith(("0", "2", "3")):
        return "sz" + code
    if code.startswith(("4", "8")):
        return "bj" + code
    return "sh" + code


def _secid(code: str) -> str:
    full = _get_full_code(code)
    return ("1." if full.startswith("sh") else "0.") + str(code).zfill(6)


def _ttl_for(date: str) -> float:
    """历史交易日数据不会再变，长缓存；当日数据短缓存。"""
    return TODAY_TTL if date >= datetime.now(BJ).strftime("%Y%m%d") else HISTORY_TTL


def _thk_limit_up(date: str) -> list[dict]:
    out: list[dict] = []
    ttl = _ttl_for(date)
    for page in range(1, MAX_PAGES + 1):
        data = _json(THS_ZT_URL.format(date=date, page=page), THS_UA, cache_ttl=ttl)
        if data.get("status_code") != 0:
            break
        info = (data.get("data") or {}).get("info") or []
        for r in info:
            code = str(r.get("code") or "").zfill(6)
            if not code.isdigit():
                continue
            tags = _split_tags(r.get("reason_type"))
            out.append({
                "code": code,
                "name": str(r.get("name") or "").strip(),
                "reason": "、".join(tags),
                "reasons": tags,
                "highDays": str(r.get("high_days") or "").strip(),
                "streak": _streak_of(r.get("high_days")),
                "limitType": str(r.get("limit_up_type") or "").strip(),
                "firstSeal": _ts_to_hms(r.get("first_limit_up_time")),
                "lastSeal": _ts_to_hms(r.get("last_limit_up_time")),
                "openNum": int(r.get("open_num") or 0),
                "sealFunds": round(float(r.get("order_amount") or 0) / 1e8, 3),
                "turnover": round(float(r.get("turnover_rate") or 0), 2),
                "floatCap": round(float(r.get("currency_value") or 0) / 1e8, 2),
                "changePct": round(float(r.get("change_rate") or 0), 2),
                "price": round(float(r.get("latest") or 0), 2),
                "source": "ths",
            })
        page_info = (data.get("data") or {}).get("page") or {}
        if len(info) < 200 or page >= int(page_info.get("count") or 1):
            break
    return out


def _em_limit_up(date: str) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    expected_tc = 0
    ttl = _ttl_for(date)
    for page in range(0, MAX_PAGES):
        data = _json(EM_ZT_URL.format(date=date, page=page), EM_UA, cache_ttl=ttl).get("data") or {}
        pool = data.get("pool") or []
        if page == 0:
            expected_tc = int(data.get("tc") or 0)
        for r in pool:
            code = str(r.get("c") or "").zfill(6)
            # qdate 是接口服务端当前交易日，不是 pool 的数据日期，不能据此丢弃历史结果；
            # 东财偶发重复行，按代码去重保证家数准确。
            if not code.isdigit() or code in seen:
                continue
            seen.add(code)
            fbt = str(r.get("fbt") or "").zfill(6)
            out.append({
                "code": code,
                "name": str(r.get("n") or "").strip(),
                "reason": "", "reasons": [],
                "highDays": "", "streak": int(r.get("lbc") or 1),
                "limitType": "",
                "firstSeal": f"{fbt[:2]}:{fbt[2:4]}:{fbt[4:6]}" if len(fbt) == 6 else "",
                "lastSeal": "", "openNum": int(r.get("zbc") or 0),
                "sealFunds": round(float(r.get("fund") or 0) / 1e8, 3),
                "turnover": 0.0, "floatCap": 0.0,
                "changePct": round(float(r.get("zdp") or 0), 2),
                "price": round(float(r.get("p") or 0) / 1000, 2),
                "source": "em",
            })
        if len(pool) < 200:
            break
    if expected_tc and len(out) < expected_tc:
        _log(f"涨停 {date} 东财仅返回 {len(out)}/{expected_tc} 只（去重/截断）")
    return out


def fetch_limit_up(date: str) -> tuple[list[dict], str]:
    """涨停池：同花顺优先（含原因/连板/封板），东财备选；限流立即切源。"""
    for name, fn in (("ths", _thk_limit_up), ("em", _em_limit_up)):
        try:
            rows = fn(date)
            if rows:
                return rows, name
        except guard.RateLimitedError as exc:
            _log(f"涨停 {date} {name} 限流：{exc.status}，切备选源")
        except Exception as exc:  # noqa: BLE001
            _log(f"涨停 {date} {name} 失败：{type(exc).__name__}")
    return [], "none"


def _em_limit_down(date: str) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    expected_tc = 0
    ttl = _ttl_for(date)
    for page in range(0, MAX_PAGES):
        data = _json(EM_DT_URL.format(date=date, page=page), EM_UA,
                     cache_ttl=ttl).get("data") or {}
        pool = data.get("pool") or []
        if page == 0:
            expected_tc = int(data.get("tc") or 0)
        for r in pool:
            code = str(r.get("c") or "").zfill(6)
            # 东财跌停池同样支持历史日期，qdate 仅代表服务端当日，不可用于过滤
            if not code.isdigit() or code in seen:
                continue
            seen.add(code)
            out.append({
                "code": code,
                "name": str(r.get("n") or "").strip(),
                "reason": str(r.get("hybk") or "").strip(),
                "reasons": _split_tags(r.get("hybk")),
                "industry": str(r.get("hybk") or "").strip(),
                "changePct": round(float(r.get("zdp") or 0), 2),
                "price": round(float(r.get("p") or 0) / 1000, 2),
                "source": "em",
            })
        if len(pool) < 200:
            break
    if expected_tc and len(out) < expected_tc:
        _log(f"跌停 {date} 东财仅返回 {len(out)}/{expected_tc} 只（去重/截断）")
    return out


def fetch_limit_down(date: str) -> tuple[list[dict], str]:
    """跌停池：同花顺无公开跌停池，以东财为首选，腾讯行情兜底不支持历史。"""
    try:
        rows = _em_limit_down(date)
        if rows:
            return rows, "em"
    except Exception as exc:  # noqa: BLE001
        _log(f"跌停 {date} em 失败：{type(exc).__name__}")
    return [], "none"


def _ths_kline(code: str) -> list[dict]:
    text = http_get(THS_KLINE_URL.format(code=str(code).zfill(6)), THS_UA, cache_ttl=3600)
    m = re.search(r"\(\s*(\{.*\})\s*\)", text, re.S)
    if not m:
        return []
    obj = json.loads(m.group(1))
    rows: list[dict] = []
    for line in str(obj.get("data") or "").split(";"):
        parts = line.split(",")
        if len(parts) < 7:
            continue
        d = parts[0].strip()
        if len(d) != 8 or not d.isdigit():
            continue
        try:
            rows.append({
                "d": d,
                "o": round(float(parts[1]), 2),
                "h": round(float(parts[2]), 2),
                "l": round(float(parts[3]), 2),
                "c": round(float(parts[4]), 2),
                "v": round(float(parts[5]), 2),
                "a": round(float(parts[6]), 2),
            })
        except ValueError:
            continue
    return rows[-KLINE_DAYS:]


_TENCENT_PREFERRED = 0
_TENCENT_WAF_COOLDOWN = 300.0


def _qq_kline(code: str) -> list[dict]:
    """腾讯前复权 K 线：3 个等价入口按健康度轮换，WAF 501 只冷却被拦入口。"""
    global _TENCENT_PREFERRED
    full = _get_full_code(code)
    end = datetime.now(BJ).strftime("%Y-%m-%d")
    beg = (datetime.now(BJ) - timedelta(days=400)).strftime("%Y-%m-%d")
    order = [_TENCENT_PREFERRED] + [i for i in range(len(TENCENT_KLINE_ENTRIES)) if i != _TENCENT_PREFERRED]
    for i in order:
        name, tpl = TENCENT_KLINE_ENTRIES[i]
        if not guard.domain_available(tpl):
            continue
        try:
            obj = _json(tpl.format(full=full, beg=beg, end=end), QQ_UA, cache_ttl=3600)
        except guard.WafBlockedError as exc:
            guard.cooldown_domain(exc.host, _TENCENT_WAF_COOLDOWN)
            _log(f"腾讯入口 {name} 被 WAF 拦截(501)，冷却 5 分钟并轮换")
            continue
        except Exception as exc:  # noqa: BLE001
            _log(f"腾讯入口 {name} 失败：{type(exc).__name__}")
            continue
        node = (obj.get("data") or {}).get(full) or {}
        raw = node.get("qfqday") or node.get("day") or []
        rows = []
        for r in raw:
            if len(r) < 6:
                continue
            try:
                rows.append({
                    "d": str(r[0]).replace("-", ""),
                    "o": round(float(r[1]), 2),
                    "c": round(float(r[2]), 2),
                    "h": round(float(r[3]), 2),
                    "l": round(float(r[4]), 2),
                    "v": round(float(r[5]), 2),
                    "a": 0.0,
                })
            except (TypeError, ValueError):
                continue
        if rows:
            _TENCENT_PREFERRED = i
            return rows[-KLINE_DAYS:]
    return []


def _em_kline(code: str) -> list[dict]:
    beg = (datetime.now(BJ) - timedelta(days=400)).strftime("%Y%m%d")
    end = datetime.now(BJ).strftime("%Y%m%d")
    obj = _json(EM_KLINE_URL.format(secid=_secid(code), beg=beg, end=end), EM_UA, cache_ttl=3600)
    rows = []
    for line in ((obj.get("data") or {}).get("klines") or []):
        p = line.split(",")
        if len(p) < 7:
            continue
        try:
            rows.append({
                "d": p[0].replace("-", ""),
                "o": round(float(p[1]), 2),
                "c": round(float(p[2]), 2),
                "h": round(float(p[3]), 2),
                "l": round(float(p[4]), 2),
                "v": round(float(p[5]), 2),
                "a": round(float(p[6]), 2),
            })
        except ValueError:
            continue
    return rows[-KLINE_DAYS:]


def _sina_kline(code: str) -> list[dict]:
    """新浪日K（不复权，JSONP 格式），作为腾讯/东财之后的兜底。"""
    full = _get_full_code(code)
    text = http_get(SINA_KLINE_URL.format(full=full), {
        "User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/",
    }, cache_ttl=3600)
    start = text.find("(")
    end = text.rfind(")")
    if start < 0 or end <= start:
        return []
    try:
        raw = json.loads(text[start + 1:end].strip().rstrip(";"))
    except json.JSONDecodeError:
        return []
    rows = []
    for r in raw:
        try:
            d = str(r.get("day") or "").replace("-", "")
            c = float(r.get("close") or 0)
            if len(d) != 8 or not d.isdigit() or c <= 0:
                continue
            rows.append({
                "d": d,
                "o": round(float(r.get("open") or 0), 2),
                "c": round(c, 2),
                "h": round(float(r.get("high") or 0), 2),
                "l": round(float(r.get("low") or 0), 2),
                "v": round(float(r.get("volume") or 0), 2),
                "a": 0.0,
            })
        except (TypeError, ValueError):
            continue
    return rows[-KLINE_DAYS:]


_THS_FAIL_STREAK = 0
_THS_SKIP_UNTIL = 0.0


def fetch_kline_1y(code: str) -> tuple[list[dict], str]:
    """近1年日K：腾讯前复权 → 新浪 → 东财 → 同花顺。

    同花顺_rate 配额优先留给不可替代的涨停原因池；K 线由限流更宽松且原生支持
    前复权的腾讯主抓，遇限流立即切源并冷却，避免整批任务被单一源拖垮。
    """
    global _THS_FAIL_STREAK, _THS_SKIP_UNTIL
    with _KLINE_GATE:
        for name, fn in (
            ("tencent", _qq_kline),
            ("sina", _sina_kline),
            ("em", _em_kline),
            ("ths", _ths_kline),
        ):
            if name == "ths" and time.time() < _THS_SKIP_UNTIL:
                continue
            try:
                rows = fn(code)
                if len(rows) >= 60:
                    if name == "ths":
                        _THS_FAIL_STREAK = 0
                    return rows, name
                if name == "ths":
                    raise RuntimeError("同花顺K线不足60根")
            except guard.RateLimitedError as exc:
                if name == "ths":
                    _THS_SKIP_UNTIL = time.time() + 600
                    _THS_FAIL_STREAK = 0
                    _log(f"同花顺K线限流({exc.status})，退避10分钟")
                else:
                    _log(f"K线 {code} {name} 限流({exc.status})")
            except Exception as exc:  # noqa: BLE001
                if name == "ths":
                    _THS_FAIL_STREAK += 1
                    if _THS_FAIL_STREAK >= 3:
                        _THS_SKIP_UNTIL = time.time() + 600
                        _THS_FAIL_STREAK = 0
                        _log("同花顺K线连续失败，退避10分钟")
                else:
                    _log(f"K线 {code} {name} 失败：{type(exc).__name__}")
    return [], "none"


def source_label(src: str) -> str:
    return {"ths": "同花顺", "em": "东方财富", "tencent": "腾讯", "sina": "新浪"}.get(src, "无")
