"""探测云端 runner 直连东财 push2his 逐日资金流 / 搜索建议接口。"""
import json
import time
import urllib.request

UA = {"User-Agent": "Mozilla/5.0"}


def get(url, timeout=12):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def main():
    t = time.time()
    url = ("https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
           "?lmt=0&klt=101&fields1=f1,f2,f3,f7"
           "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65"
           "&secid=90.BK1036")
    try:
        txt = get(url)
        d = json.loads(txt)
        kl = (d.get("data") or {}).get("klines") or []
        print("DAYKLINE OK", (d.get("data") or {}).get("name"), "lines", len(kl), flush=True)
        print("LAST5", kl[-5:], flush=True)
    except Exception as e:
        print("DAYKLINE FAIL", type(e).__name__, str(e)[:200], flush=True)

    try:
        sug = get("https://searchapi.eastmoney.com/api/suggest/get?input=%E5%8D%8A%E5%AF%BC%E4%BD%93&type=14&token=D43BF722C8E33BDC906FB84D85E326E8&count=5")
        d = json.loads(sug)
        print("SUGGEST OK", [(x["Code"], x["Name"], x.get("SecurityTypeName")) for x in (d.get("QuotationCodeTable") or {}).get("Data") or []][:5], flush=True)
    except Exception as e:
        print("SUGGEST FAIL", type(e).__name__, str(e)[:200], flush=True)
    print("ELAPSED", round(time.time() - t, 1), flush=True)


if __name__ == "__main__":
    main()
