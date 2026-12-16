"""统一的「最近交易日」判定，供各 generate_*.py 复用。

背景（2026-12-12 周六踩过的坑）：
    东财/同花顺的行情、涨停池、资金流接口在周末与节假日会「静默返回上一交易日
    的数据」。若脚本用 `datetime.now()` 当 tradeDate，或「接口非空即认为是交易日」，
    就会把周六/节假日写成 tradeDate —— 进而污染 App 的数据新鲜度基准、情绪快照
    日期对齐（ztPerf.takeIf{it.tradeDate == boards.tradeDate}），体检也会报「非交易日」。

判定口径（按优先级）：
    1. AkShare 官方交易日历 tool_trade_date_hist_sina() —— 权威，含节假日；
       进程内缓存，失败不抛异常。
    2. 降级：跳过周末的工作日（无法识别节假日，但至少不会写周末）。

时间基准：北京时间。17:00 前视为「当日数据尚未生成」，向前取一个交易日。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable

BEIJING = timezone(timedelta(hours=8))

# 收盘批次落地时刻（北京时间）。在此之前跑，只能拿到上一交易日的数据。
PUBLISH_HOUR = 17
PUBLISH_MINUTE = 0

_calendar_cache: frozenset[str] | None = None


def _load_calendar() -> frozenset[str]:
    """返回形如 {'2026-12-11', ...} 的交易日集合；拿不到返回空集合。"""
    global _calendar_cache
    if _calendar_cache is not None:
        return _calendar_cache
    days: set[str] = set()
    try:
        import akshare as ak  # 延迟导入：纯逻辑单测/无 akshare 环境也能用降级分支
        df = ak.tool_trade_date_hist_sina()
        for value in df["trade_date"].tolist():
            text = str(value)
            # 兼容 datetime.date / pandas.Timestamp / '2026-12-11'
            if len(text) >= 10 and text[4] == "-":
                days.add(text[:10])
            elif len(text) >= 8 and text.isdigit():
                days.add(f"{text[:4]}-{text[4:6]}-{text[6:8]}")
    except Exception:  # noqa: BLE001 —— 日历接口不可用时降级，绝不让数据脚本崩
        days = set()
    _calendar_cache = frozenset(days)
    return _calendar_cache


def _is_trade_day(day: datetime) -> bool:
    if day.weekday() >= 5:  # 周六/周日必不是交易日
        return False
    cal = _load_calendar()
    if cal:
        return day.strftime("%Y-%m-%d") in cal
    return True  # 降级：只挡周末


def _effective_now(now: datetime | None) -> datetime:
    base = now or datetime.now(BEIJING)
    if base.tzinfo is None:
        base = base.replace(tzinfo=BEIJING)
    return base.astimezone(BEIJING)


def latest_trade_date(now: datetime | None = None, *, after_publish: bool = True) -> str:
    """返回最近的交易日 YYYYMMDD（北京时间口径）。

    after_publish=True 时，若当前时刻早于 17:00，先回退一天再找，
    避免在收盘批次生成前把「今天」当交易日。
    """
    cur = _effective_now(now)
    if after_publish and (cur.hour * 60 + cur.minute) < PUBLISH_HOUR * 60 + PUBLISH_MINUTE:
        cur = cur - timedelta(days=1)
    for _ in range(15):
        if _is_trade_day(cur):
            return cur.strftime("%Y%m%d")
        cur = cur - timedelta(days=1)
    raise RuntimeError("向前回退 15 天仍未找到交易日，交易日历可能异常")


def recent_trade_dates(count: int, now: datetime | None = None) -> list[str]:
    """由近及远返回 count 个交易日 YYYYMMDD（含最近交易日）。"""
    cur = _effective_now(now)
    if (cur.hour * 60 + cur.minute) < PUBLISH_HOUR * 60 + PUBLISH_MINUTE:
        cur = cur - timedelta(days=1)
    out: list[str] = []
    for _ in range(60):
        if _is_trade_day(cur):
            out.append(cur.strftime("%Y%m%d"))
            if len(out) >= count:
                break
        cur = cur - timedelta(days=1)
    return out


def is_trade_date(raw: str) -> bool:
    """校验 8 位日期是否为交易日（体检脚本用）。"""
    if len(raw) != 8 or not raw.isdigit():
        return False
    try:
        day = datetime.strptime(raw, "%Y%m%d").replace(tzinfo=BEIJING)
    except ValueError:
        return False
    return _is_trade_day(day)


def filter_trade_dates(dates: Iterable[str]) -> list[str]:
    """过滤出交易日，保持原顺序。"""
    return [d for d in dates if is_trade_date(d)]
