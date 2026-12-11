"""数据仓汇总数据集的准确性自检（纯标准库，无第三方依赖）。

在 GitHub Actions 里 checkout 后直接读 data/*.json，做两类校验：
  1) 内部一致性：涨停明细去重、个股聚合、资金守恒、每日汇总、计数一致；
  2) 外部真值：可选地用东财官方涨停池核对最新交易日的涨停只数。
任一 FAIL 即退出码 1，让 workflow 变红，便于第一时间发现脏数据。
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
D = ROOT / "data"
BJ = timezone(timedelta(hours=8))
passed, failed = [], []


def chk(cond: bool, label: str, detail: str = ""):
    (passed if cond else failed).append(label + (" | " + detail if detail else ""))


def load(name: str):
    p = D / (name + ".json")
    if not p.exists():
        failed.append(f"{name}.json 缺失")
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        failed.append(f"{name}.json 解析失败: {exc}")
        return {}


def main() -> int:
    h, sd, ix, bo = load("history"), load("sector_daily"), load("index"), load("boards")
    zp, fl = load("ztperf"), load("flow")

    # ---- history：涨停回溯 ----
    if h:
        days, zt = h.get("days", []), h.get("zt", {})
        chk(set(zt) == set(days), "history: zt 覆盖全部交易日")
        dup = sum(sum(v - 1 for v in Counter(r["code"] for r in rows).values() if v > 1)
                  for rows in zt.values())
        chk(dup == 0, "history: 每日涨停代码无重复", f"dup={dup}")
        chk(h.get("ztTotal") == sum(len(v) for v in zt.values()), "history: ztTotal 与明细一致")
        agg: dict[str, list[tuple[str, dict]]] = {}
        for d in days:
            for r in zt.get(d, []):
                agg.setdefault(r["code"], []).append((d, r))
        st = h.get("stockStats", {})
        chk(set(agg) == set(st), "history: stockStats 代码集合与明细一致",
            f"{len(agg)} vs {len(st)}")
        bad = 0
        for c, a in agg.items():
            s = st.get(c)
            if not s:
                continue
            if (s.get("count") != len(a) or s.get("dates") != [d for d, _ in a]
                    or s.get("name") != a[-1][1]["name"]
                    or s.get("maxStreak") != max(r["streak"] for _, r in a)):
                bad += 1
        chk(bad == 0, "history: 个股涨停次数/日期/名称/最高连板与明细一致", f"{bad} 处不符")

    # ---- sector_daily：逐日板块资金 ----
    if sd:
        b, days = sd.get("boards", {}), sd.get("days", [])
        chk(sd.get("boardCount") == len(b), "sector_daily: boardCount 与板块数一致")
        chk(len(set(v["code"] for v in b.values())) == len(b),
            "sector_daily: 板块代码无重复（防止同一板块重复计入汇总）")
        chk(sd.get("tradeDate") == (days[-1] if days else ""), "sector_daily: tradeDate 对齐")
        cons = sum(1 for v in b.values() for i in range(len(days))
                   if i < len(v["net"]) and i < len(v["big"]) and i < len(v["super"])
                   and abs(v["net"][i] - (v["big"][i] + v["super"][i])) > 0.02)
        chk(cons == 0, "sector_daily: 主力净额=大单+超大单", f"{cons} 处")
        for key, typ in (("marketIndustry", "industry"), ("marketConcept", "concept")):
            series = sd.get(key) or []
            if not series:
                continue
            err = 0
            for i in range(len(days)):
                vals = [v["net"][i] for v in b.values() if v["type"] == typ and i < len(v["net"])]
                a = round(sum(x for x in vals if x > 0), 2)
                o = round(-sum(x for x in vals if x < 0), 2)
                m = series[i]
                if abs(m["in"] - a) > 0.02 or abs(m["out"] - o) > 0.02 or abs(m["net"] - (a - o)) > 0.02:
                    err += 1
            chk(err == 0, f"sector_daily: {key} 与对应类型板块一致", f"{err} 天不符")

    # ---- 行情与其他数据集 ----
    if ix:
        chk(ix.get("count") == len(ix.get("stocks", [])), "index: count 与股票数一致")
    if bo:
        chk(all(x["count"] == len(x["stocks"]) for x in bo.get("industry", [])),
            "boards: 行业涨停数与明细一致")
    if zp:
        for row in zp.get("days", []):
            chk(row["upCount"] + row["downCount"] + row["flatCount"] == row["validCount"],
                f"ztperf: {row['label']} 涨跌平合计")
    if fl:
        chk(fl.get("count") == len(fl.get("stocks", {})), "flow: count 与个股数一致")

    # ---- 外部真值：最新交易日涨停只数 ----
    if h and h.get("days"):
        d = h["days"][-1]
        url = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
               "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt%3Aasc&date=" + d)
        try:
            p = subprocess.run(["curl", "-s", "--max-time", "20", url],
                               capture_output=True, text=True, timeout=25)
            j = json.loads(p.stdout)
            tc = (j.get("data") or {}).get("tc")
            if tc:
                mine = len({r["code"] for r in h["zt"].get(d, [])})
                chk(mine == tc, f"东财真值: {d} 涨停只数一致", f"本仓 {mine} vs 东财 {tc}")
                if bo:
                    chk(bo.get("limitUpCount") == tc, f"东财真值: boards.limitUpCount 一致",
                        f"{bo.get('limitUpCount')} vs {tc}")
        except Exception as exc:  # noqa: BLE001
            print(f"WARN 真值接口不可用，跳过：{type(exc).__name__}")

    print(f"[{datetime.now(BJ):%Y-%m-%d %H:%M:%S} 北京] 校验 PASS={len(passed)} FAIL={len(failed)}")
    for x in failed:
        print("  FAIL", x)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
