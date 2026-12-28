"""统一 HTTP 限流防护层。

解决的问题：多个抓取脚本 / 多线程并发直接打同花顺、东财等数据源，
遇到 429/403 时只做 0.4s 固定重试，导致越重试越被限流、整批任务失败。

核心机制：
1. 域名级最小请求间隔（令牌节奏器）：线程安全，限制单进程内对同一域名的 QPS。
2. 限流感知：429 / 403 / 503 抛 RateLimitedError，尊重 Retry-After，
   其余 5xx / 网络异常按指数退避 + 随机抖动重试。
3. 域名级冷却：某域名被限流后暂停一段时间，上层立即切备选源，
   不再对同一坏源反复重试（既省请求，又缩短总耗时）。
4. 可选 URL 级磁盘缓存（按 TTL 命中），避免重复抓取同一历史接口。
5. 请求统计：便于在日志中观察限流次数与缓存命中率。

用法：
    from http_guard import http_get, RateLimitedError, stats_summary
    text = http_get(url, headers, timeout=12, retries=1, cache_ttl=3600)
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import random
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

ROOT = Path(__file__).resolve().parent.parent
HTTP_CACHE = ROOT / "data" / "cache" / "http"

# 各域名最小请求间隔（秒）。同花顺最严格，腾讯/东财稍宽松。
DOMAIN_INTERVAL = {
    "d.10jqka.com.cn": 0.32,
    "data.10jqka.com.cn": 0.32,
    "push2ex.eastmoney.com": 0.22,
    "push2his.eastmoney.com": 0.22,
    "push2.eastmoney.com": 0.22,
    "datacenter.eastmoney.com": 0.22,
    "web.ifzq.gtimg.cn": 0.18,
    "ifzq.gtimg.cn": 0.18,
    "proxy.finance.qq.com": 0.18,
    "qt.gtimg.cn": 0.18,
    "quotes.sina.cn": 0.28,
    "finance.sina.com.cn": 0.28,
}
DEFAULT_INTERVAL = 0.25

# 被限流后域名冷却秒数（429 较轻，403 通常是短时封禁，冷却更久）
COOLDOWN_ON_429 = 90.0
COOLDOWN_ON_403 = 180.0
MAX_Retry_After = 30.0


class RateLimitedError(RuntimeError):
    """数据源触发限流/封禁，调用方应立即切换备选源。"""

    def __init__(self, status: int, url: str, message: str = ""):
        super().__init__(f"HTTP {status} rate limited: {message or url[:120]}")
        self.status = status
        self.url = url


class WafBlockedError(RateLimitedError):
    """腾讯 stgw/WAF 返回 501 拦截页：仅该入口被拦，需按入口冷却并轮换。"""

    def __init__(self, url: str, host: str):
        super().__init__(501, url, f"WAF 拦截入口 {host}")
        self.host = host


class _DomainGate:
    """线程安全的域名节奏器 + 冷却状态。"""

    def __init__(self, interval: float):
        self.interval = interval
        self.lock = threading.Lock()
        self.next_at = 0.0
        self.cooldown_until = 0.0

    def wait(self) -> None:
        """按节奏放行；若处于冷却期则直接抛 RateLimitedError。"""
        with self.lock:
            now = time.time()
            if now < self.cooldown_until:
                raise RateLimitedError(429, "", f"域名冷却中，剩余 {self.cooldown_until - now:.0f}s")
            start = max(now, self.next_at)
            self.next_at = start + self.interval
            delay = start - now
        if delay > 0:
            time.sleep(delay)

    def mark_limited(self, seconds: float) -> None:
        with self.lock:
            self.cooldown_until = max(self.cooldown_until, time.time() + seconds)

    def reset(self) -> None:
        with self.lock:
            self.cooldown_until = 0.0


_GATES_LOCK = threading.Lock()
_GATES: dict[str, _DomainGate] = {}
_STATS_LOCK = threading.Lock()
_STATS = {"requests": 0, "cache_hits": 0, "rate_limited": 0, "retries": 0, "errors": 0}


def _domain_of(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""


def _gate(domain: str) -> _DomainGate:
    with _GATES_LOCK:
        g = _GATES.get(domain)
        if g is None:
            g = _DomainGate(DOMAIN_INTERVAL.get(domain, DEFAULT_INTERVAL))
            _GATES[domain] = g
        return g


def _bump(key: str, n: int = 1) -> None:
    with _STATS_LOCK:
        _STATS[key] = _STATS.get(key, 0) + n


def stats_summary() -> str:
    with _STATS_LOCK:
        s = dict(_STATS)
    return (f"req={s['requests']} cache={s['cache_hits']} "
            f"limited={s['rate_limited']} retry={s['retries']} err={s['errors']}")


def reset_stats() -> None:
    with _STATS_LOCK:
        for k in _STATS:
            _STATS[k] = 0
    with _GATES_LOCK:
        _GATES.clear()


def _print_stats_on_exit() -> None:
    """进程退出时自动输出限流统计，便于 CI 日志汇总（接入本模块的脚本均生效）。"""
    with _STATS_LOCK:
        total = _STATS.get("requests", 0) + _STATS.get("cache_hits", 0)
    if total > 0:
        print(f"[http_guard] stats: {stats_summary()}", flush=True)


atexit.register(_print_stats_on_exit)


def _cache_path(url: str) -> Path:
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    return HTTP_CACHE / f"{key}.txt"


def _cache_read(url: str, ttl: float) -> str | None:
    if ttl <= 0:
        return None
    p = _cache_path(url)
    try:
        if time.time() - p.stat().st_mtime <= ttl:
            return p.read_text(encoding="utf-8")
    except OSError:
        return None
    return None


def _cache_write(url: str, text: str) -> None:
    try:
        HTTP_CACHE.mkdir(parents=True, exist_ok=True)
        p = _cache_path(url)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def _retry_after_seconds(header: str | None) -> float:
    if not header:
        return 0.0
    try:
        return min(max(float(header.strip()), 0.0), MAX_Retry_After)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(header)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return min(max(dt.timestamp() - time.time(), 0.0), MAX_Retry_After)
    except Exception:  # noqa: BLE001
        return 0.0


def _is_rate_limit_body(status: int, body: str) -> bool:
    """部分站点返回 200 但内容是限流提示，识别出来避免把错误内容当数据。"""
    if status != 200:
        return False
    head = body[:300].lower()
    return any(k in head for k in ("too many requests", "request limit", "访问过于频繁", "频繁访问"))


def wait_domain(url_or_host: str) -> None:
    """仅对某个域名执行节奏等待（供 requests/akshare 等第三方客户端复用）。"""
    host = url_or_host if "." in url_or_host and "/" not in url_or_host else _domain_of(url_or_host)
    _gate(host).wait()


def cooldown_domain(url_or_host: str, seconds: float = COOLDOWN_ON_429) -> None:
    """标记某域名进入冷却（供第三方客户端遇到 429/403 时调用）。"""
    host = url_or_host if "." in url_or_host and "/" not in url_or_host else _domain_of(url_or_host)
    _gate(host).mark_limited(seconds)


def domain_available(url_or_host: str) -> bool:
    """某域名是否不在冷却期。"""
    host = url_or_host if "." in url_or_host and "/" not in url_or_host else _domain_of(url_or_host)
    return time.time() >= _gate(host).cooldown_until


def http_get(
    url: str,
    headers: dict | None = None,
    timeout: int = 12,
    retries: int = 2,
    cache_ttl: float = 0.0,
    cooldown: bool = True,
    encoding: str = "utf-8",
) -> str:
    """带域名限速 + 限流冷却 + 指数退避的 GET。

    Args:
        url: 请求地址
        headers: 请求头
        timeout: 单次超时秒数
        retries: 非限流类错误的重试次数
        cache_ttl: >0 时启用磁盘缓存（秒）
        cooldown: 429/403 时是否触发域名冷却（历史补数批量循环可设 False）
    Raises:
        RateLimitedError: 触发 429/403/503，调用方应切备选源
    """
    if cache_ttl > 0:
        hit = _cache_read(url, cache_ttl)
        if hit is not None:
            _bump("cache_hits")
            return hit

    domain = _domain_of(url)
    gate = _gate(domain)
    last_exc: Exception | None = None

    for attempt in range(retries + 1):
        gate.wait()
        _bump("requests")
        try:
            req = urllib.request.Request(url, headers=headers or {"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as resp:
                body = resp.read().decode(encoding, "ignore")
            if _is_rate_limit_body(resp.status, body):
                raise RateLimitedError(429, url, "限流提示内容")
            if cache_ttl > 0:
                _cache_write(url, body)
            return body
        except urllib.error.HTTPError as exc:
            code = exc.code
            if code == 501:
                detail = exc.read().decode("utf-8", "ignore")[:600].lower()
                if "waf.tencent.com" in detail or "501page.html" in detail:
                    raise WafBlockedError(url, domain) from exc
                raise RuntimeError("HTTP 501 source unavailable") from exc
            if code in (429, 403, 503):
                _bump("rate_limited")
                if cooldown:
                    base = COOLDOWN_ON_403 if code == 403 else COOLDOWN_ON_429
                    wait = _retry_after_seconds(exc.headers.get("Retry-After")) if code != 403 else 0.0
                    gate.mark_limited(max(wait, base))
                err = RateLimitedError(code, url, str(exc.reason))
                # 限流不在同一源上死磕，直接交上层切源
                raise err from exc
            last_exc = exc
            if attempt < retries:
                _bump("retries")
                time.sleep((0.6 * (attempt + 1)) + random.uniform(0, 0.3))
        except RateLimitedError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < retries:
                _bump("retries")
                time.sleep((0.5 * (attempt + 1)) + random.uniform(0, 0.3))

    _bump("errors")
    raise last_exc or RuntimeError("http_get failed")
