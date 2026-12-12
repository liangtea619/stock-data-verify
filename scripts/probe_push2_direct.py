"""探查海外 runner 能否直连 push2 各数字子域拿到原始 JSON。

用于判断：当 akshare.stock_fund_flow_individual_rank_em 被反爬（JSONDecodeError）时，
是否可以用 requests 直连 push2 clist 接口作为兜底数据源。
只读探查，不写任何 data/*.json。
"""
import json
import time

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
HOSTS = [
    "push2.eastmoney.com",
    "82.push2.eastmoney.com",
    "48.push2.eastmoney.com",
    "push2delay.eastmoney.com",
]
PATH = (
    "/api/qt/clist/get?fid=f62&po=1&pz=3&pn=1&np=1&fltt=2&invt=2"
    "&ut=b2884a393a59ad64002292a3e90d46a5"
    "&fs=m:0+t:6,m:0+t:13,m:0+t:80,m:1+t:2,m:1+t:23"
    "&fields=f12,f14,f2,f3,f62,f184,f66,f69,f72,f75,f78,f81,f84,f87"
)


def probe(host):
    url = "https://" + host + PATH
    headers = {"User-Agent": UA, "Referer": "https://data.eastmoney.com/"}
    t0 = time.time()
    rec = {"host": host}
    try:
        r = requests.get(url, headers=headers, timeout=15)
        body = r.text
        rec["status"] = r.status_code
        rec["len"] = len(body)
        rec["head"] = body[:120]
        try:
            j = r.json()
            rec["json"] = j.get("rc") == 0 and bool((j.get("data") or {}).get("diff"))
            rec["total"] = (j.get("data") or {}).get("total")
        except Exception as e:
            rec["json"] = False
            rec["json_err"] = type(e).__name__
        rec["elapsed"] = round(time.time() - t0, 1)
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        rec["elapsed"] = round(time.time() - t0, 1)
    return rec


results = [probe(h) for h in HOSTS]
print("PROBE_PUSH2=" + json.dumps(results, ensure_ascii=False))
