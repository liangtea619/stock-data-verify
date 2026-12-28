"""生成「近 20 交易日逐日板块资金流动」sector_daily.json。

背景：同花顺多周期接口（即时/3日/5日/10日/20日）返回的是各自**独立区间口径**，
不是逐日累加（实测今日流入可能大于近3日流入），因此**不能用区间差分反推逐日**。
本脚本改用东方财富板块历史资金流 daykline 接口，直接取逐日主力净额，再按日汇总出
「当日净流入板块合计 / 当日净流出板块合计 / 全市场净额」，实现真正的每日资金流动统计。

东财 push2.eastmoney.com 的 clist 接口在海外 runner 上被 502 限流，AkShare 新版
stock_fund_flow_sector_hist_em 会先走 clist 拿板块代码因而不可用；故这里直连
push2his.eastmoney.com 的 daykline，并用本地静态映射 scripts/em_board_codes.json 查 BK 代码。

20 日窗口的关键设计：daykline 一次返回该板块**全历史**（本脚本取最近 60 个交易日），
所以新增 data/board_flow_history.json 把每次成功抓取的真实逐日值按 BK 代码永久入库。
生成 sector_daily.json 时直接从这个历史库按交易日窗口取值，而不是靠每日快照慢慢累积，
也不会出现「窗口前半段被补 0」的假数据。每轮优先抓历史库里缺日期的板块，多轮即可补齐。

单位：接口返回「元」，统一 /1e8 转成「亿元」。
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "sector_daily.json"
HIST = ROOT / "data" / "board_flow_history.json"
CODES = ROOT / "scripts" / "em_board_codes.json"
HISTORY = ROOT / "data" / "history.json"
BEIJING = timezone(timedelta(hours=8))
YI = 1e8
DAYS = 20
# 东财单 IP 配额约 30-40 次请求就会耗尽，且短时间内不恢复；实测同一 workflow 跑第二轮
# 会 0/80 全废。改为每次 workflow 只抓一小批，靠多次 dispatch 拿到不同 runner 出口 IP。
BATCH = int(os.environ.get("SECTOR_BATCH", "60"))
ROUNDS = int(os.environ.get("SECTOR_ROUNDS", "1"))
SOFT_LIMIT = int(os.environ.get("SECTOR_SOFT_LIMIT", "300"))
WORKERS = int(os.environ.get("SECTOR_WORKERS", "3"))  # 限流严重时设 1，成功率更高
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
URL = ("https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
       "?lmt=0&klt=101&fields1=f1,f2,f3,f7"
       "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65&secid=90.{}")
# 东财实时排行接口单次返回全部板块当日主力净额（概念 t:3 / 行业 t:2），
# 一次请求即可补齐所有板块「当日」逐日资金，避免逐板块 daykline 被限流时当天全员缺数。
CLIST_URL = ("https://push2.eastmoney.com/api/qt/clist/get"
             "?pn=1&pz=6000&po=1&np=1&fltt=2&invt=2&fid=f62&fs=m:90+t:{}"
             "&fields=f12,f14,f3,f62,f66,f72")


def log(msg: str) -> None:
    print(f"[{datetime.now(BEIJING):%H:%M:%S}] {msg}", flush=True)


_DIAG = [0]


def diag(msg: str) -> None:
    """只打印前若干条失败样本，便于在 Actions 日志里定位是「连不上」还是「校验拒绝」。"""
    if _DIAG[0] < 8:
        _DIAG[0] += 1
        log("  DIAG " + msg)


def r2(v):
    try:
        f = float(v) / YI
        return round(f if f == f else 0.0, 2)
    except (TypeError, ValueError):
        return 0.0


def _pct(v):
    try:
        f = float(v)
        return round(f if f == f else 0.0, 2)
    except (TypeError, ValueError):
        return 0.0


def parse(raw: str):
    d = json.loads(raw)
    kl = (d.get("data") or {}).get("klines") or []
    if not kl:
        return None
    rows = []
    for line in kl[-60:]:  # 最近 60 个交易日，足够覆盖任意 20 日窗口
        p = line.split(",")
        if len(p) < 13:
            continue
        rows.append({
            "date": p[0].replace("-", ""),
            # f52 主力 / f53 小单 / f54 中单 / f55 大单 / f56 超大单 / f63 涨跌幅
            "net": r2(p[1]),
            "big": r2(p[4]),
            "super": r2(p[5]),
            "chg": _pct(p[12]),
        })
    return rows or None


def valid_rows(rows) -> bool:
    """限流时东财会返回截断/重复的池数据；入库前做自洽校验，宁可下轮重抓也不污染历史库。"""
    if not rows or len(rows) < DAYS:
        return False
    dates = [r["date"] for r in rows]
    if len(set(dates)) != len(dates) or dates != sorted(dates):
        return False
    # 主力净额 = 大单 + 超大单，允许四舍五入误差
    return all(abs(r["net"] - r["big"] - r["super"]) <= 0.06 for r in rows)


def fetch(code: str):
    url = URL.format(code)
    for attempt in range(2):
        try:
            import http_guard as guard
            raw = guard.http_get(url, headers=UA, timeout=10, retries=1, cache_ttl=600,
                                 encoding="utf-8")
            rows = parse(raw)
            if rows:
                return rows
            diag(f"urllib {code}: empty body {raw[:80]!r}")
        except Exception as exc:
            diag(f"urllib {code}: {type(exc).__name__} {str(exc)[:90]}")
        if attempt < 1:
            time.sleep(0.8)
    # urllib 在部分网络会被东财直接断连，curl 的 TLS 指纹通常可通
    try:
        raw = subprocess.run(
            ["curl", "-s", "--max-time", "12", url],
            capture_output=True, text=True, timeout=15,
        ).stdout
        diag(f"curl {code}: raw={(raw[:120] if raw else 'EMPTY')!r}")
        return parse(raw)
    except Exception as exc:
        diag(f"curl {code}: {type(exc).__name__}")
        return None


def fetch_one(code: str):
    rows = fetch(code)
    time.sleep(0.25)  # 控制速率，减少东财限流概率
    return rows


def base_days() -> list[str]:
    """优先用 history.json 的真实交易日；没有时按自然日剔除周末兜底。"""
    try:
        d = json.loads(HISTORY.read_text(encoding="utf-8"))
        days = [x for x in d.get("days", []) if isinstance(x, str) and len(x) == 8]
        if len(days) >= DAYS:
            return days[-DAYS:]
    except Exception:
        pass
    out = []
    cur = datetime.now(BEIJING)
    while len(out) < DAYS:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y%m%d"))
        cur -= timedelta(days=1)
    return sorted(out)


def load_hist(all_codes: dict) -> dict:
    """历史库 + 旧 sector_daily.json 迁移。结构：code -> {name,type,series:{date:[net,big,super,chg]}}。"""
    hist: dict[str, dict] = {}
    known = {v["code"] for v in all_codes.values()}
    try:
        raw = json.loads(HIST.read_text(encoding="utf-8"))
        for code, item in (raw.get("boards") or {}).items():
            series = item.get("series") or {}
            if isinstance(series, dict) and series:
                hist[code] = {
                    "name": item.get("name") or code,
                    "type": item.get("type") or "concept",
                    "series": {d: v for d, v in series.items() if isinstance(v, list) and len(v) == 4},
                }
    except Exception:
        pass

    # 旧 5 日版数据迁移：避免已抓过的板块重头再抓，也保住云端升级当天就有部分 10 日窗口
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))
        old_days = old.get("days") or []
        for name, b in (old.get("boards") or {}).items():
            code = b.get("code")
            if not code or code not in known:
                continue
            entry = hist.setdefault(code, {"name": name, "type": b.get("type") or "concept", "series": {}})
            for i, d in enumerate(old_days):
                vals = [b.get(k) or [] for k in ("net", "big", "super", "chg")]
                if all(i < len(v) for v in vals):
                    quad = [float(v[i]) for v in vals]
                    # 旧文件里四项全 0 是「窗口占位」，绝不能写入历史库：
                    # 占位 key 会让 pick_batch 误判「该日已抓过」而永久跳过，正是前 5 天补不齐的根因。
                    if any(quad):
                        entry["series"].setdefault(d, quad)
    except Exception:
        pass
    return hist


def write_hist(hist: dict) -> None:
    payload = {
        "generatedAt": datetime.now(BEIJING).isoformat(timespec="seconds"),
        "source": "东财板块 daykline 逐日真实值缓存（亿元）· 用于生成近 20 交易日窗口",
        "boards": {
            code: {"name": v["name"], "type": v["type"], "series": v["series"]}
            for code, v in hist.items()
        },
    }
    HIST.parent.mkdir(parents=True, exist_ok=True)
    tmp = HIST.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(HIST)


def pick_batch(all_codes: dict, hist: dict, days: list[str], round_idx: int) -> list[tuple[str, str]]:
    """优先补「缺得少」的板块（一次抓取即可让整段窗口变完整），其余按交易日轮换刷新。"""
    by_code: dict[str, str] = {}
    for name, info in sorted(all_codes.items()):
        if info["code"] not in by_code or info.get("exact"):
            by_code[info["code"]] = name
    scored = []
    for code, name in by_code.items():
        series = hist.get(code, {}).get("series") or {}
        # 值为空 / 全 0 占位都算「缺失」，否则迁移遗留的 0 占位会让补抓永远跳过该板块
        miss = sum(1 for d in days if not any(series.get(d) or []))
        scored.append((miss, code, name))
    need = [(m, c, n) for m, c, n in scored if m > 0]
    need.sort(key=lambda x: (x[0], x[1]))  # 旧板块只缺 5 天，优先补齐
    fresh = [(m, c, n) for m, c, n in scored if m == 0]
    start = (int(days[-1][-2:]) * 37 + round_idx * 53) % max(len(fresh), 1)
    rotated = fresh[start:] + fresh[:start]
    return [(c, n) for _, c, n in (need + rotated)[:BATCH]]


def emit(hist: dict, all_codes: dict, days: list[str]) -> dict:
    """按 20 日窗口从历史库生成 sector_daily.json；每轮抓取后都调用，防超时丢结果。"""
    boards: dict[str, dict] = {}
    type_by_code = {v["code"]: v.get("type", "concept") for v in all_codes.values()}
    for code, entry in hist.items():
        series = entry["series"]
        aligned = [series.get(d) for d in days]
        if not any(aligned):
            continue
        boards[entry.get("name") or code] = {
            "code": code,
            "type": type_by_code.get(code, entry.get("type") or "concept"),
            "net": [x[0] if x else 0.0 for x in aligned],
            "big": [x[1] if x else 0.0 for x in aligned],
            "super": [x[2] if x else 0.0 for x in aligned],
            "chg": [x[3] if x else 0.0 for x in aligned],
            # 明确标记哪些交易日有真实数据，避免把缺失占位的 0 当成「零流入」
            "valid": [bool(x and any(x)) for x in aligned],
        }
    if not boards:
        return {}

    # 代码去重：映射表里的模糊别名可能与精确名指向同一 BK 代码，
    # 不去重会让同一板块资金被重复计入每日汇总（如 碳中和/碳交易 → BK0966）。
    by_code: dict[str, list[tuple[str, dict]]] = {}
    for name, v in boards.items():
        by_code.setdefault(v["code"], []).append((name, v))
    deduped: dict[str, dict] = {}
    for code, group in by_code.items():
        if len(group) > 1:
            exact = [n for n, _ in group if all_codes.get(n, {}).get("exact")]
            keep = exact[0] if exact else group[0][0]
        else:
            keep = group[0][0]
        deduped[keep] = next(v for n, v in group if n == keep)
    boards = deduped

    coverage = [
        sum(1 for b in boards.values()
            if any(b[k][i] != 0.0 for k in ("net", "big", "super", "chg")))
        for i in range(len(days))
    ]

    def daily_summary(items: list[dict]) -> list[dict]:
        out = []
        for i in range(len(days)):
            vals = [b["net"][i] for b in items if len(b["net"]) > i]
            inflow = round(sum(v for v in vals if v > 0), 2)
            outflow = round(-sum(v for v in vals if v < 0), 2)
            out.append({"in": inflow, "out": outflow, "net": round(inflow - outflow, 2)})
        return out

    # 按类型分别汇总：行业与概念成分股重叠，两类不可相加当作「全市场净额」。
    ind = [b for b in boards.values() if b["type"] == "industry"]
    con = [b for b in boards.values() if b["type"] == "concept"]
    market_industry, market_concept = daily_summary(ind), daily_summary(con)
    market = daily_summary(list(boards.values()))  # 兼容旧版 App，仅作板块情绪强度参考
    full = len(boards)
    complete = all(c >= full * 0.9 for c in coverage)

    data = {
        "generatedAt": datetime.now(BEIJING).isoformat(timespec="seconds"),
        "tradeDate": days[-1],
        "days": days,
        "source": "东财板块历史资金流 · 主力净额（亿元，逐日真实值，非区间差分）· 近 20 交易日",
        "boards": boards,
        "market": market,
        "marketIndustry": market_industry,
        "marketConcept": market_concept,
        "boardCount": len(boards),
        "coverage": coverage,
        "complete": complete,
        "historyBoards": len(hist),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(OUT)
    return data


def snapshot_today(hist: dict, all_codes: dict, days: list[str]) -> int:
    """用东财 clist 排行一次性写入全部板块「最新交易日」的主力净额快照。"""
    today = days[-1]
    code_meta = {}
    for name, info in all_codes.items():
        c = info.get("code")
        if c and (c not in code_meta or info.get("exact")):
            code_meta[c] = (name, info.get("type") or "concept")
    added = 0
    for t in (3, 2):
        try:
            import http_guard as guard
            raw = guard.http_get(CLIST_URL.format(t), headers=UA, timeout=12, retries=1,
                                 cache_ttl=600, encoding="utf-8")
            diff = ((json.loads(raw).get("data") or {}).get("diff")) or []
        except Exception as exc:  # noqa: BLE001
            log(f"  快照 t:{t} 失败：{type(exc).__name__}")
            continue
        for item in diff:
            code = str(item.get("f12") or "")
            if not code.startswith("BK"):
                continue
            try:
                net = round(float(item.get("f62") or 0) / YI, 2)
                super_net = round(float(item.get("f66") or 0) / YI, 2)
                big = round(float(item.get("f72") or 0) / YI, 2)
                chg = round(float(item.get("f3") or 0), 2)
            except (TypeError, ValueError):
                continue
            if abs(net - big - super_net) > 0.1:
                continue
            name, btype = code_meta.get(code, (str(item.get("f14") or code), "concept" if t == 3 else "industry"))
            entry = hist.setdefault(code, {"name": name, "type": btype, "series": {}})
            if today not in entry["series"]:
                entry["series"][today] = [net, big, super_net, chg]
                added += 1
        time.sleep(0.4)
    log(f"当日快照（{today}）新增/补齐 {added} 个板块")
    return added


def main() -> int:
    all_codes = json.loads(CODES.read_text(encoding="utf-8"))
    days = base_days()
    hist = load_hist(all_codes)
    log(f"基准交易日 {days}，映射 {len(all_codes)} 个名称，历史库 {len(hist)} 个 BK 代码")
    try:
        snapshot_today(hist, all_codes, days)
        write_hist(hist)
        emit(hist, all_codes, days)
    except Exception as exc:  # noqa: BLE001
        log(f"当日快照异常（忽略，继续逐板块抓取）：{type(exc).__name__}")

    deadline = time.monotonic() + SOFT_LIMIT
    total_ok = 0
    data: dict = {}
    for round_idx in range(ROUNDS):
        batch = pick_batch(all_codes, hist, days, round_idx)
        if not batch:
            log("历史库已覆盖全部板块，本轮无需抓取")
            break
        log(f"第 {round_idx + 1}/{ROUNDS} 轮：待抓 {len(batch)} 个板块")
        ex = ThreadPoolExecutor(max_workers=WORKERS)
        futs = {ex.submit(fetch_one, code): (code, name) for code, name in batch}
        got = 0
        try:
            done = 0
            for f in as_completed(futs, timeout=SOFT_LIMIT):
                code, name = futs[f]
                done += 1
                try:
                    rows = f.result()
                except Exception:
                    rows = None
                if valid_rows(rows):
                    entry = hist.setdefault(
                        code, {"name": name, "type": all_codes.get(name, {}).get("type", "concept"), "series": {}}
                    )
                    for r in rows:
                        entry["series"][r["date"]] = [r["net"], r["big"], r["super"], r["chg"]]
                    got += 1
                elif rows:
                    worst = max(abs(r["net"] - r["big"] - r["super"]) for r in rows)
                    diag(f"REJECT {code}: rows={len(rows)} {rows[0]['date']}..{rows[-1]['date']} maxCons={worst:.3f}")
                else:
                    diag(f"REJECT {code}: no rows")
                if done % 30 == 0:
                    log(f"  进度 {done}/{len(batch)}，有效入库 {got}")
                if time.monotonic() > deadline:
                    log("到达软超时，用已抓到的数据继续生成")
                    break
        except Exception as exc:
            log(f"等待抓取超时：{type(exc).__name__}")
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        total_ok += got
        # 每轮都落盘（历史库 + 汇总文件），workflow 即使后续超时也不会丢进度
        write_hist(hist)
        data = emit(hist, all_codes, days)
        log(f"第 {round_idx + 1} 轮完成：有效 {got}/{len(batch)}，历史库累计 {len(hist)} 个代码，"
            f"覆盖 {data.get('coverage')}")
        if time.monotonic() > deadline:
            break
        if round_idx + 1 < ROUNDS:
            time.sleep(15)  # 轮间冷却，降低单 IP 触发限流的概率

    if not data:
        data = emit(hist, all_codes, days)
    if not data:
        log("没有任何可用逐日数据，保留原文件")
        return 0
    write_hist(hist)
    log(f"DONE: {OUT.name} size={OUT.stat().st_size} boards={data['boardCount']} "
        f"有效抓取 {total_ok} 次 · 覆盖 {data['coverage']} · complete={data['complete']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
