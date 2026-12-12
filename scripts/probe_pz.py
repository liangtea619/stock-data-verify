"""探查 push2 clist 在不同 pz 分页大小下的稳定性（只读）。"""
import json
import time
import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Referer": "https://data.eastmoney.com/"}
HOST = "https://push2.eastmoney.com"
UT = "b2884a393a59ad64002292a3e90d46a5"
FS = "m:0+t:6,m:0+t:13,m:0+t:80,m:1+t:2,m:1+t:23"
FIELDS = "f12,f14,f2,f3,f62,f184,f66,f69,f72,f75,f78,f81,f84,f87"

out = {}
for pz in [20, 50, 100, 200, 500]:
    url = (f"{HOST}/api/qt/clist/get?fid=f62&po=1&pz={pz}&pn=1&np=1"
           f"&fltt=2&invt=2&ut={UT}&fs={FS}&fields={FIELDS}")
    t0 = time.time()
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        j = r.json()
        d = j.get("data") or {}
        out[f"pz{pz}"] = {"http": r.status_code, "total": d.get("total"),
                          "got": len(d.get("diff") or []),
                          "rc": j.get("rc"), "elapsed": round(time.time()-t0,1)}
    except Exception as e:
        out[f"pz{pz}"] = {"error": f"{type(e).__name__}: {str(e)[:80]}"}
    time.sleep(1)
print("PROBE_PZ=" + json.dumps(out, ensure_ascii=False))
