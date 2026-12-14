#!/usr/bin/env python3
"""用腾讯快照批量接口生成全量 A 股 index.json（含成交量等行情字段）。

用法：python scripts/generate_index_tencent.py

本机无 akshare 时也能生成完整行情快照：腾讯 qt.gtimg.cn 支持一次批量 500 个
代码，枚举沪深代码段只需 ~11 批、约 3 秒。字段与 generate_data.py 的
腾讯 spot 保持一致，并额外补齐成交量/成交额/换手率/量比/振幅/开高低/昨收
供 App 条件监控与同花顺式详情页使用。

字段索引（腾讯快照 ~ 分隔）：
  1名称 2代码 3现价 4昨收 5今开 6成交量(手) 30时间 31涨跌 32涨跌%
  33最高 34最低 36成交量(手) 37成交额(万) 38换手率 39市盈率TTM 43振幅
  44流通市值(亿) 45总市值(亿) 46市净率 49量比
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
UA = {"User-Agent": "Mozilla/5.0"}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def num(v: str):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def prefixes() -> list[str]:
    """枚举沪深 A 股代码（腾讯 snapshot 全支持）。北交所接口前缀不同，单独处理。"""
    codes: list[str] = []
    # 沪市主板 600/601/603/605、科创 688/689
    for p in ("600", "601", "603", "605", "688", "689"):
        codes += [f"sh{p}{i:03d}" for i in range(1000)]
    # 深主板 000/001/002/003、创业 300/301
    for p in ("000", "001", "002", "003", "300", "301"):
        codes += [f"sz{p}{i:03d}" for i in range(1000)]
    # 北交所 43/83/87/920（bj 前缀，单独批量试）
    for p in ("430", "830", "831", "832", "833", "834", "835", "836", "837", "838",
              "870", "871", "872", "873", "874", "875", "876", "920"):
        codes += [f"bj{p}{i:03d}" for i in range(1000)]

    return codes


def fetch_batch(batch: list[str]) -> list[dict]:
    url = "https://qt.gtimg.cn/q=" + ",".join(batch)
    req = urllib.request.Request(url, headers=UA)
    text = urllib.request.urlopen(req, timeout=25).read().decode("gbk", "ignore")
    out: list[dict] = []
    for seg in text.split(";"):
        if '="' not in seg:
            continue
        p = seg.split('="', 1)[1].split('"')[0].split("~")
        if len(p) < 50:
            continue
        code = p[2]
        name = p[1].strip()
        price = num(p[3])
        if not code or not name or price is None or price <= 0:
            continue
        # 排除 ST / 退市（与 generate_data.py 口径一致）
        if "ST" in name.upper() or "退" in name:
            continue
        out.append({
            "code": code,
            "name": name,
            "price": price,
            "changePercent": num(p[32]) or 0.0,
            "changeAmount": num(p[31]) or 0.0,
            "open": num(p[5]) or 0.0,
            "prevClose": num(p[4]) or 0.0,
            "high": num(p[33]) or 0.0,
            "low": num(p[34]) or 0.0,
            "volume": num(p[36]) or 0.0,        # 成交手数
            "amount": num(p[37]) or 0.0,        # 成交额（万元）
            "turnover": num(p[38]) or 0.0,      # 换手率 %
            "pe": num(p[39]),
            "amplitude": num(p[43]) or 0.0,     # 振幅 %
            "floatCap": num(p[44]) or 0.0,      # 流通市值（亿）
            "marketCap": num(p[45]) or 0.0,     # 总市值（亿）
            "pb": num(p[46]),
            "volumeRatio": num(p[49]) or 0.0,   # 量比
        })
    return out


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    all_codes = prefixes()
    log(f"枚举代码 {len(all_codes)} 个，开始批量拉取…")
    rows: list[dict] = []
    seen: set[str] = set()
    batch_size = 450
    t0 = time.time()
    for i in range(0, len(all_codes), batch_size):
        batch = all_codes[i:i + batch_size]
        try:
            got = fetch_batch(batch)
        except Exception as exc:  # noqa: BLE001
            log(f"  批次 {i // batch_size + 1} 失败：{type(exc).__name__}，跳过")
            continue
        for r in got:
            if r["code"] not in seen:
                seen.add(r["code"])
                rows.append(r)
        if (i // batch_size + 1) % 5 == 0:
            log(f"  已处理 {min(i + batch_size, len(all_codes))}/{len(all_codes)}，累计 {len(rows)} 只")
    log(f"拉取完成：{len(rows)} 只，耗时 {time.time() - t0:.1f}s")

    if len(rows) < 3000:
        log(f"股票数异常偏少（{len(rows)}），放弃写入，避免覆盖好数据")
        return 1

    rows.sort(key=lambda r: r["code"])
    payload = {
        # 带 +08:00 后缀：本机（北京时间）生成时必须显式声明时区，否则 App 会把
        # 无后缀时间当 UTC 解析，显示成次日凌晨并误判「数据较旧」。云端 UTC runner
        # 走 generate_data.py，其无后缀值按约定即 UTC，无需改动。
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": "腾讯快照（qt.gtimg.cn）",
        "market": "A股",
        "count": len(rows),
        "readyCount": len(rows),
        "stocks": rows,
    }
    target = DATA_DIR / "index.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(target)
    log(f"已写入 {target}（{len(rows)} 只，成交量字段齐全）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
