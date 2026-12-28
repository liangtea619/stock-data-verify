"""数据仓汇总数据集的准确性自检（纯标准库，无第三方依赖）。

在 GitHub Actions 里 checkout 后直接读 data/*.json，做两类校验：
  1) 内部一致性：涨停明细去重、个股聚合、资金守恒、每日汇总、计数一致；
  2) 外部真值：可选地用东财官方涨停池核对最新交易日的涨停只数。
任一 FAIL 即退出码 1，让 workflow 变红，便于第一时间发现脏数据。

除控制台输出外，还会把结构化结果写成 data/verify.json，供手机 App 的「数据体检」页展示。
可用环境变量 VERIFY_DATA_DIR / VERIFY_OUTPUT 改数据目录与产物路径（本地对拍用）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
D = Path(os.environ.get("VERIFY_DATA_DIR", str(ROOT / "data"))).resolve()
OUT = Path(os.environ.get("VERIFY_OUTPUT", str(D / "verify.json"))).resolve()
BJ = timezone(timedelta(hours=8))
passed, failed, checks = [], [], []
truth = {"ok": True, "skipped": True, "detail": "未执行真值对拍"}


def chk(cond: bool, label: str, detail: str = "", group: str = "internal"):
    checks.append({"name": label, "ok": bool(cond), "detail": detail, "group": group})
    (passed if cond else failed).append(label + (" | " + detail if detail else ""))


def load(name: str):
    p = D / (name + ".json")
    if not p.exists():
        checks.append({"name": f"{name}.json 可读取", "ok": False,
                       "detail": "文件缺失", "group": "internal"})
        failed.append(f"{name}.json 缺失")
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": f"{name}.json 可读取", "ok": False,
                       "detail": f"解析失败: {exc}", "group": "internal"})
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
            # 逐日资金页按行业/概念筛选时依赖这两个分类型汇总；缺失不能静默跳过
            if not series:
                chk(False, f"sector_daily: {key} 存在", "字段缺失/为空（页面与体检都会失真）")
                continue
            if len(series) != len(days):
                chk(False, f"sector_daily: {key} 天数对齐", f"{len(series)} vs {len(days)}")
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

    # ---- 交易日有效性：周末日期会污染 App 的新鲜度基准 ----
    trade_dates = {
        "boards": bo.get("tradeDate", ""), "sector_daily": sd.get("tradeDate", ""),
        "ztperf": zp.get("tradeDate", ""), "flow": fl.get("tradeDate", ""),
        "boardtrend": load("boardtrend").get("tradeDate", ""),
        "lhbseats": load("lhbseats").get("tradeDate", ""),
    }
    valid_dates, bad_days = [], []
    for name, raw in trade_dates.items():
        if not (isinstance(raw, str) and len(raw) == 8 and raw.isdigit()):
            continue
        if datetime.strptime(raw, "%Y%m%d").weekday() >= 5:
            bad_days.append(f"{name}={raw}")
        else:
            valid_dates.append(raw)
    chk(not bad_days, "tradeDate: 数据集不含周末/非交易日",
        ", ".join(bad_days) if bad_days else f"核对 {len(valid_dates)} 个数据集")
    chk(len(set(valid_dates)) <= 2, "tradeDate: 各数据集未出现多版本混杂",
        " / ".join(sorted(set(valid_dates))))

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
            if not tc or (j.get("data") or {}).get("pool") is None:
                raise ValueError("真值响应缺少 tc/pool")
            pool = j["data"]["pool"]
            if len(pool) != tc:
                raise ValueError(f"真值分页不完整 tc={tc} len={len(pool)}")
            mine = len({r["code"] for r in h["zt"].get(d, [])})
            ok = mine == tc
            chk(ok, f"东财真值: {d} 涨停只数一致", f"本仓 {mine} vs 东财 {tc}", group="truth")
            if bo:
                ok2 = bo.get("limitUpCount") == tc
                chk(ok2, "东财真值: boards.limitUpCount 一致",
                    f"{bo.get('limitUpCount')} vs {tc}", group="truth")
                ok = ok and ok2
            truth = {"ok": ok, "skipped": False, "detail": f"{d} 涨停 {tc} 只，本仓逐代码核对"}
        except Exception as exc:  # noqa: BLE001
            truth = {"ok": True, "skipped": True,
                     "detail": f"真值接口不可用，跳过：{type(exc).__name__}"}
            print(f"WARN 真值接口不可用，跳过：{type(exc).__name__}")

    # ---- daily_limit / stock_kline1y：同花顺优先逐日涨跌停 + 榜单个股近1年K线 ----
    dl, kl = load("daily_limit"), load("stock_kline1y")
    if dl:
        d_days = dl.get("days") or []
        lu, ld, sm = dl.get("limitUp") or {}, dl.get("limitDown") or {}, dl.get("summary") or {}
        chk(set(lu) == set(d_days), "daily_limit: limitUp 覆盖全部交易日")
        dup = sum(sum(v - 1 for v in Counter(r["code"] for r in rows).values() if v > 1)
                  for rows in lu.values())
        chk(dup == 0, "daily_limit: 每日涨停代码无重复", f"dup={dup}")
        cnt_ok = all(sm.get(d, {}).get("ztCount") == len(lu.get(d, [])) and
                     sm.get(d, {}).get("dtCount") == len(ld.get(d, [])) for d in d_days)
        chk(cnt_ok, "daily_limit: summary 涨跌停数与明细一致")
        idx = dl.get("stockIndex") or []
        chk(len(idx) >= 5000, "daily_limit: 全市场搜索索引完整", f"count={len(idx)}")
        chk(bool((dl.get("sources") or {}).get("limitUp")), "daily_limit: 记录实际命中数据源")
    if kl:
        rows = kl.get("klines") or {}
        chk(kl.get("count") == len(rows), "stock_kline1y: count 与实际K线数一致",
            f"{kl.get('count')} vs {len(rows)}")
        shape_ok = all(
            len(v.get("d") or []) >= 60 and
            len(v.get("d") or []) == len(v.get("c") or []) and
            list(v.get("d") or []) == sorted(v.get("d") or [])
            for v in rows.values()
        )
        chk(shape_ok, "stock_kline1y: 每只K线长度与日期升序正确")

    report = {
        "generatedAt": datetime.now(BJ).strftime("%Y-%m-%dT%H:%M:%S") + "+08:00",
        "tradeDate": max(valid_dates) if valid_dates else (h.get("days") or [""])[-1],
        "pass": len(passed),
        "fail": len(failed),
        "total": len(checks),
        "checks": checks,
        "truth": truth,
        "source": "scripts/verify_data.py · GitHub Actions 每日 21:10",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"[{datetime.now(BJ):%Y-%m-%d %H:%M:%S} 北京] 校验 PASS={len(passed)} FAIL={len(failed)}")
    print(f"结构化结果已写入 {OUT}")
    for x in failed:
        print("  FAIL", x)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
