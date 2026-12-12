"""探查 runner 上全量数据直连可行性（只读，不写 data/*.json）。

1) push2 clist 直连分页抓全市场资金流（今日 f62 / 5日 f164）
2) 对比 akshare 的 lhb_detail / industry_ths / concept_ths 是否可用
"""
import json
import time

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA, "Referer": "https://data.eastmoney.com/"}
HOST = "https://push2.eastmoney.com"
UT = "b2884a393a59ad64002292a3e90d46a5"
FS = "m:0+t:6,m:0+t:13,m:0+t:80,m:1+t:2,m:1+t:23"
FOLLOW = "m:0+t:6,m:0+t:13,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"

res = {}

# 1) push2 clist 全量分页（用 pz=500，看总页数与各页是否稳定）
for tag, fid, fields in [
    ("today", "f62", "f12,f14,f2,f3,f62,f184,f66,f69,f72,f75,f78,f81,f84,f87"),
    ("five", "f164", "f12,f14,f2,f3,f109,f164,f165"),
]:
    t0 = time.time()
    url = f"{HOST}/api/qt/clist/get?fid={fid}&po=1&pz=500&pn=1&np=1&fltt=2&invt=2&ut={UT}&fs={FS}&fields={fields}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        j = r.json()
        data = j.get("data") or {}
        total = data.get("total")
        got = len(data.get("diff") or [])
        res[f"push2_{tag}_p1"] = {
            "http": r.status_code, "total": total, "got": got,
            "json": j.get("rc") == 0, "elapsed": round(time.time() - t0, 1),
        }
    except Exception as e:
        res[f"push2_{tag}_p1"] = {"error": f"{type(e).__name__}: {str(e)[:100]}"}

# 2) akshare 其他接口
try:
    import akshare as ak
    def probe(name, fn):
        t0 = time.time()
        try:
            df = fn()
            res[name] = {"ok": df is not None and len(df) > 0,
                         "rows": 0 if df is None else len(df),
                         "elapsed": round(time.time() - t0, 1)}
        except Exception as e:
            res[name] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:100]}"}
    probe("lhb_detail", lambda: ak.stock_lhb_detail_em(start_date="20261211", end_date="20261211"))
    probe("industry_ths", lambda: ak.stock_fund_flow_industry_ths(symbol="即时"))
    probe("concept_ths", lambda: ak.stock_fund_flow_concept_ths(symbol="即时"))
except Exception as e:
    res["akshare_import"] = f"{type(e).__name__}: {str(e)[:100]}"

print("PROBE_DIRECT=" + json.dumps(res, ensure_ascii=False))
