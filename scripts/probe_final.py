"""决定性探查：pz=100 + 浏览器 headers 连续翻页是否稳定（只读）。"""
import json
import time
import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Referer": "https://data.eastmoney.com/"}
HOST = "https://push2.eastmoney.com"
UT = "b2884a393a59ad64002292a3e90d46a5"
FS = ("m:0+t:6+f:!2,m:0+t:13+f:!2,m:0+t:80+f:!2,"
      "m:1+t:2+f:!2,m:1+t:23+f:!2,m:0+t:7+f:!2,m:1+t:3+f:!2")
FIELDS = "f12,f14,f2,f3,f62,f184,f66,f69,f72,f75,f78,f81,f84,f87"

out = {"with_headers": [], "no_headers": None}

# A) 带 headers，pz=100，连续 3 页，间隔 3 秒
for pn in [1, 2, 3]:
    url = (f"{HOST}/api/qt/clist/get?fid=f62&po=1&pz=100&pn={pn}&np=1"
           f"&fltt=2&invt=2&ut={UT}&fs={FS}&fields={FIELDS}")
    t0 = time.time()
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        j = r.json()
        d = j.get("data") or {}
        out["with_headers"].append({"pn": pn, "ok": j.get("rc") == 0,
                                    "got": len(d.get("diff") or []),
                                    "elapsed": round(time.time()-t0, 1)})
    except Exception as e:
        out["with_headers"].append({"pn": pn, "ok": False,
                                    "err": f"{type(e).__name__}: {str(e)[:60]}"})
    time.sleep(3)

# B) 无 headers，pz=100，单页（对比 akshare 行为）
url = (f"{HOST}/api/qt/clist/get?fid=f62&po=1&pz=100&pn=1&np=1"
       f"&fltt=2&invt=2&ut={UT}&fs={FS}&fields={FIELDS}")
try:
    r = requests.get(url, timeout=20)  # no headers
    j = r.json()
    out["no_headers"] = {"ok": j.get("rc") == 0, "got": len((j.get("data") or {}).get("diff") or [])}
except Exception as e:
    out["no_headers"] = {"ok": False, "err": f"{type(e).__name__}: {str(e)[:60]}"}

print("PROBE_FINAL=" + json.dumps(out, ensure_ascii=False))
