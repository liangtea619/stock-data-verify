"""http_guard 限流治理自测：纯本地 HTTP 服务，不访问外网。

运行：python scripts/test_http_guard.py
"""
from __future__ import annotations

import http.server
import socketserver
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import http_guard as guard

HITS = {"429": 0, "403": 0, "200": 0}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        kind = self.path.strip("/")
        HITS[kind] = HITS.get(kind, 0) + 1
        if kind == "429":
            self.send_response(429)
            self.send_header("Retry-After", "1")
            self.end_headers()
        elif kind == "403":
            self.send_response(403)
            self.end_headers()
        elif kind == "501":
            self.send_response(501)
            self.end_headers()
            self.wfile.write(b"<!DOCTYPE html><script>location.href='https://waf.tencent.com/501page.html'</script>")
        elif kind == "501plain":
            self.send_response(501)
            self.end_headers()
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok:" + str(time.time_ns()).encode())
        return

    def log_message(self, fmt, *args):
        pass


def main() -> int:
    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    guard.reset_stats()

    # 1) 429 立即抛 RateLimitedError，不重试；域名进入冷却
    try:
        guard.http_get(base + "/429", retries=3, cooldown=True)
        raise AssertionError("429 should raise RateLimitedError")
    except guard.RateLimitedError as e:
        assert e.status == 429
    assert HITS["429"] == 1, "429 不应在同一源上反复重试"
    try:
        guard.http_get(base + "/429", retries=1, cooldown=True)
        raise AssertionError("cooldown should block")
    except guard.RateLimitedError as e:
        assert "冷却" in str(e)
    assert HITS["429"] == 1, "冷却期内不应发出网络请求"

    guard.reset_stats()

    # 2) 403 冷却更长，同样立即切源
    try:
        guard.http_get(base + "/403", retries=3, cooldown=True)
        raise AssertionError("403 should raise RateLimitedError")
    except guard.RateLimitedError as e:
        assert e.status == 403
    assert HITS["403"] == 1

    guard.reset_stats()  # 清除 429/403 造成的域名冷却，继续验证其他机制

    # 3) WAF 501 识别为 WafBlockedError（带 host）；普通 501 不重试
    try:
        guard.http_get(base + "/501", retries=3, cooldown=False)
        raise AssertionError("WAF 501 should raise WafBlockedError")
    except guard.WafBlockedError as e:
        assert e.status == 501 and e.host == "127.0.0.1"
    guard.cooldown_domain("localhost", 300)
    assert not guard.domain_available("localhost") and guard.domain_available("127.0.0.1"), \
        "WAF 冷却应只影响被拦入口，不影响其他等价入口"
    try:
        guard.http_get(base + "/501plain", retries=3, cooldown=False)
        raise AssertionError("501 should raise")
    except RuntimeError as e:
        assert "501" in str(e) and not isinstance(e, guard.WafBlockedError)

    # 4) 磁盘缓存命中，不重复请求
    guard.reset_stats()
    url = base + "/200"
    first = guard.http_get(url, cache_ttl=60)
    second = guard.http_get(url, cache_ttl=60)
    assert first == second and HITS["200"] == 1, "TTL 内应命中缓存"
    assert guard.stats_summary().startswith("req=1 cache=1")

    # 5) Retry-After 解析
    assert abs(guard._retry_after_seconds("2") - 2.0) < 0.01
    assert guard._retry_after_seconds("bad") == 0.0

    httpd.shutdown()
    print("PASS: 429/403 立即切源+冷却、501 不重试、URL 缓存、Retry-After 解析")
    print("stats:", guard.stats_summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
