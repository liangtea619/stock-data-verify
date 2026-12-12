"""生成龙虎榜席位解读数据 lhbseats.json。

对当日龙虎榜股票逐个抓买卖营业部明细，识别：
  - 机构专用 / 沪股通 / 深股通（北向） / 知名游资席位
  - 买一/卖一席位、净买额、席位性质标签
输出供 App 龙虎榜 Tab 展示「谁在接力」。

接口（akshare 1.20.45+，海外 runner 实测）：
  stock_lhb_detail_em(start_date, end_date) -> 当日龙虎榜个股列表
  stock_lhb_stock_detail_em(symbol="6位代码", date="YYYYMMDD") -> 个股买卖席位明细
  stock_lhb_traderstatistic_em() -> 营业部历史活跃度（识别知名游资）
失败时保留旧文件不覆盖。
"""
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from trade_calendar import latest_trade_date

import akshare as ak
import pandas as pd

OUT = Path(__file__).resolve().parent.parent / "data" / "lhbseats.json"
BEIJING = timezone(timedelta(hours=8))


def log(msg):
    print(f"[{datetime.now(BEIJING).strftime('%H:%M:%S')}] {msg}", flush=True)


def num(v, digits=2):
    if v is None:
        return 0.0
    try:
        f = float(v)
        return 0.0 if pd.isna(f) else round(f / 1e8, digits)  # 元 -> 亿
    except (ValueError, TypeError):
        return 0.0


# 知名游资席位识别（营业部名称关键词 -> 标签）
KNOWN_YOUZI = [
    ("拉萨", "拉萨天团"), ("东大名路", "华宝游资"), ("溧阳路", "章盟主"),
    ("解放路", "温州帮"), ("建国中路", "敢死队"), ("益田路", "欢乐海岸"),
    ("体育中心", "佛山系"), ("绿景路", "佛山系"), ("厦禾路", "厦门帮"),
    ("湖里大道", "厦门帮"), ("华富路", "深南哥"), ("中心路", "炒股养家"),
    ("仙岳路", "厦门帮"), ("延安路", "上海超短"), ("东方路", "上海超短"),
    ("南京太平南路", "小鳄鱼"), ("北京中关村", "北京游资"), ("顺义", "北京游资"),
    ("成都", "成都帮"), ("上海江苏路", "游资"), ("深圳益田", "益田路"),
    ("桂林", "桂林帮"), ("重庆", "重庆帮"), ("杭州", "杭州帮"),
]
INSTITUTION_KEYS = ("机构专用", "沪股通专用", "深股通专用")


def classify_seat(name: str) -> str:
    if not name:
        return ""
    if "机构专用" in name:
        return "机构"
    if "沪股通" in name:
        return "沪股通"
    if "深股通" in name:
        return "深股通"
    for key, tag in KNOWN_YOUZI:
        if key in name and tag != "/schema":
            return tag
    return ""


def fetch_seats(code: str, date: str, retries=2):
    for attempt in range(retries + 1):
        try:
            df = ak.stock_lhb_stock_detail_em(symbol=code, date=date)
            if df is None or len(df) == 0:
                return []
            rows = []
            for r in df.to_dict("records"):
                seat = str(r.get("交易营业部名称", "")).strip()
                rows.append({
                    "seat": seat,
                    "tag": classify_seat(seat),
                    "buy": num(r.get("买入金额")),
                    "sell": num(r.get("卖出金额")),
                    "net": num(r.get("净额")),
                    "type": str(r.get("类型", "")).strip()[:40],
                })
            return rows
        except Exception as e:
            log(f"  {code} 席位 attempt {attempt+1} FAIL {type(e).__name__}: {str(e)[:120]}")
            if attempt == retries:
                return []
            time.sleep(2)


def main():
    trade_date = latest_trade_date()
    log(f"trade_date={trade_date}")

    lhb = ak.stock_lhb_detail_em(start_date=trade_date, end_date=trade_date)
    if lhb is None or len(lhb) == 0:
        log("当日无龙虎榜数据，保留旧文件")
        return
    # 去重代码，保留净买额最大的一条解读
    lhb = lhb.copy()
    lhb["_net"] = pd.to_numeric(lhb.get("龙虎榜净买额"), errors="coerce").fillna(0)
    top = lhb.sort_values("_net", ascending=False).drop_duplicates("代码", keep="first")
    codes = [(str(r["代码"]).zfill(6), str(r.get("名称", "")).strip()) for _, r in top.iterrows()]
    log(f"龙虎榜 {len(codes)} 只，开始抓席位明细...")

    result = {}
    for i, (code, name) in enumerate(codes, 1):
        seats = fetch_seats(code, trade_date)
        # 买一 = 买入额最大席位；卖一 = 卖出额最大席位
        buy1 = max(seats, key=lambda x: x["buy"]) if seats else None
        sell1 = max(seats, key=lambda x: x["sell"]) if seats else None
        # 机构/北向净额合计
        inst_net = round(sum(s["net"] for s in seats if s["tag"] in ("机构", "沪股通", "深股通")), 2)
        youzi_tags = sorted({s["tag"] for s in seats if s["tag"] and s["tag"] not in ("机构", "沪股通", "深股通")})
        result[code] = {
            "name": name,
            "buy1": buy1["seat"] if buy1 else "",
            "buy1Tag": buy1["tag"] if buy1 else "",
            "buy1Net": buy1["net"] if buy1 else 0.0,
            "sell1": sell1["seat"] if sell1 else "",
            "sell1Tag": sell1["tag"] if sell1 else "",
            "sell1Net": sell1["net"] if sell1 else 0.0,
            "instNet": inst_net,          # 机构+北向净额合计（亿元）
            "youzi": youzi_tags,          # 上榜游资标签
            "seats": seats,               # 完整席位明细
        }
        if i % 10 == 0:
            log(f"  进度 {i}/{len(codes)}")
        time.sleep(0.3)

    data = {
        "generatedAt": datetime.now(BEIJING).isoformat(timespec="seconds"),
        "tradeDate": trade_date,
        "count": len(result),
        "seats": result,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(OUT)
    log(f"DONE: {OUT.name} size={OUT.stat().st_size} codes={len(result)}")


if __name__ == "__main__":
    main()
