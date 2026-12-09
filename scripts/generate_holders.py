"""全市场股东户数（散户数量）→ data/holders.json

数据源：AkShare stock_zh_a_gdhs（东方财富），一次请求覆盖全 A 约 5400 只。
频率：股东户数按季度披露，无需每天重算；workflow 每天跑但数据无变化时跳过提交。
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import akshare as ak
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"


def atomic_write(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def to_num(v):
    if v is None or (isinstance(v, float) and v != v):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def latest_report() -> tuple[str | None, pd.DataFrame | None]:
    """从最近报告期往前找第一个有数据的季度。"""
    now = datetime.now(timezone.utc)
    candidates = []
    for year in (now.year, now.year - 1):
        for md in ("1231", "0930", "0630", "0331"):
            d = f"{year}{md}"
            if d <= now.strftime("%Y%m%d"):
                candidates.append(d)
    for date in candidates:
        try:
            df = ak.stock_zh_a_gdhs(symbol=date)
            if df is not None and not df.empty:
                return date, df
        except Exception as exc:
            print(f"report {date} failed: {type(exc).__name__}: {str(exc)[:120]}")
    return None, None


def main() -> None:
    report, df = latest_report()
    if df is None:
        raise SystemExit("no holder data available")

    holders = {}
    for _, row in df.iterrows():
        code = str(row.get("代码", "")).strip().zfill(6)
        if not code or len(code) != 6:
            continue
        holders[code] = {
            "name": str(row.get("名称", "")).strip(),
            "count": int(to_num(row.get("股东户数-本次")) or 0),
            "prev": int(to_num(row.get("股东户数-上次")) or 0),
            "change": int(to_num(row.get("股东户数-增减")) or 0),
            "changePct": round(to_num(row.get("股东户数-增减比例")) or 0.0, 2),
            "avgShares": round(to_num(row.get("户均持股数量")) or 0.0, 1),
            "avgValue": round(to_num(row.get("户均持股市值")) or 0.0, 1),
            "reportDate": str(row.get("股东户数统计截止日-本次", ""))[:10],
            "prevDate": str(row.get("股东户数统计截止日-上次", ""))[:10],
            "announceDate": str(row.get("公告日期", ""))[:10],
        }

    payload = {
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "report": report,
        "count": len(holders),
        "holders": holders,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write(DATA_DIR / "holders.json", payload)
    print(f"holders.json written: report={report} stocks={len(holders)}")


if __name__ == "__main__":
    main()
