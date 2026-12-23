"""ETL 的時間 helpers — 給 pre-scan optimization 用。

兩種 target 概念：

1. **日頻資料的 target_date**（chips / valuation）：
   從 `price_daily.MAX(date)` 推 — 那就是「系統目前已知最新交易日」。
   - 週末跑 → 回 Friday 日期
   - 國定假日跑 → 回上一個交易日
   - 正常交易日 daily 18:30 跑時（prices ETL 已先跑）→ 回今天

2. **月/季頻資料的 expected target**（fundamentals）：
   FinMind 入庫時程是 deterministic，按公告截止日 + buffer 算 hardcode 即可。
   - 月營收：每月 10 號前公告上月 → 10 號後 expect 上月已入庫
   - 季報：5/15 / 8/14 / 11/14 / 3/31 截止 → 截止後 7 天 buffer
"""
from __future__ import annotations

from datetime import date
from typing import Optional


def latest_trading_day(conn) -> Optional[str]:
    """從 price_daily 推系統最近一個交易日（ISO 字串 YYYY-MM-DD）。

    chips / valuation pre-scan 用此值當 target_date。
    若 price_daily 完全空（首次部署）回 None — caller 該 bail out 跑 prices ETL。
    """
    row = conn.execute("SELECT MAX(date) FROM price_daily").fetchone()
    return row[0] if row and row[0] else None


def trading_days(conn) -> set:
    """`price_daily` 裡實際有成交的日期集合 —— 用來擋 FinMind 的假日垃圾列。

    **為什麼需要**（2026-08 實證）：FinMind 的日頻 dataset 在國定假日會回一批
    row，數值全部錯亂。實測 2026-06-19（端午）3037 的 PER 從前一交易日 142.3
    掉到 19.1、隔一交易日又回 147.8；2454 是 70.0 → 11.3 → 71.2，全市場 548 檔
    無一倖免。而這種列**不會報錯**，靜靜落地後污染兩個地方：個股頁估值 panel 的
    min/max 區間（3037 的 6M 下緣被拉到 19.1，真實是 45.8），以及核心價值 /
    核心成長評分用的 24M PER/PBR 百分位。

    近兩年中招的日期：2025-02-28（和平紀念日）、2026-02-12~13（春節）、
    2026-06-19（端午）——三張表 per_pbr_daily / institutional_daily /
    foreign_shareholding 都有。

    判斷依據是 `price_daily`：它的 scope 是 watchlist ∪ universe ∪ 持股（~660
    檔），任何真交易日都不可能整批沒有價格，所以「price_daily 完全沒這天」
    等同「這天沒開市」。caller 應把濾掉的列數記進 log —— 若哪天 prices ETL
    自己掛掉造成中間空洞，會表現為大量列被濾掉，才不會靜默變成資料缺口。
    """
    return {r[0] for r in conn.execute("SELECT DISTINCT date FROM price_daily")}


def previous_month_yyyymm(today: Optional[date] = None) -> tuple[int, int]:
    """上個月 (year, month) — revenue-only early-bird pass 的 target。

    跟 expected_latest_revenue_yyyymm 的差別：**不等 10 號**。最早 1 號就有公司
    公佈上月營收，early-bird pass 從 1 號開始每天問「誰還缺上月」，公佈一家補一家
    （1 call/檔），10 號全到齊後 pre-scan 自然找不到缺的 → 每天 0 call 秒退。"""
    today = today or date.today()
    y, m = today.year, today.month - 1
    if m == 0:
        y, m = y - 1, 12
    return (y, m)


def previous_quarter_end(today: Optional[date] = None) -> str:
    """最近一個「已結束」的季末 (ISO YYYY-MM-DD) — quarterly-only early-bird 的 target。

    跟 expected_latest_quarter_end 的差別：**不等法定截止 + 7 天 buffer**。季結束後
    第一天（7/1、10/1、1/1、4/1）就開始期待上一季，early-bird pass 每天問「誰還缺
    上一季」，公佈一家補一家；全到齊後 pre-scan 歸零秒退（自熄滅）。"""
    today = today or date.today()
    y, m = today.year, today.month
    if m >= 10:
        return f"{y}-09-30"
    if m >= 7:
        return f"{y}-06-30"
    if m >= 4:
        return f"{y}-03-31"
    return f"{y - 1}-12-31"


def expected_latest_revenue_yyyymm(today: Optional[date] = None) -> tuple[int, int]:
    """月營收 expected target = 應該已入庫的最新 (year, month)。

    FinMind 月營收約每月 10 號前完成入庫（公開資訊觀測站 10 號公告完）。
    - 今天 day >= 10 → expect 上個月已入庫
    - 今天 day < 10 → expect 上上個月已入庫（上月還沒到公告日）
    """
    today = today or date.today()
    if today.day >= 10:
        y, m = today.year, today.month - 1
    else:
        y, m = today.year, today.month - 2
    while m <= 0:
        y -= 1
        m += 12
    return (y, m)


def expected_latest_quarter_end(today: Optional[date] = None) -> str:
    """季報 expected target = 應該已入庫的最新季末 (ISO YYYY-MM-DD)。

    FinMind 入庫時程（截止日 + 7 天 buffer）：
      Q1 (3/31) 5/15 公告截止 → 5/22 後 expect 已入庫
      Q2 (6/30) 8/14 公告截止 → 8/21 後 expect 已入庫
      Q3 (9/30) 11/14 公告截止 → 11/21 後 expect 已入庫
      Q4 (12/31) 隔年 3/31 公告截止 → 4/7 後 expect 已入庫
    """
    today = today or date.today()
    y, m, d = today.year, today.month, today.day
    md = (m, d)
    if md >= (11, 21):
        return f"{y}-09-30"
    if md >= (8, 21):
        return f"{y}-06-30"
    if md >= (5, 22):
        return f"{y}-03-31"
    if md >= (4, 7):
        return f"{y - 1}-12-31"
    return f"{y - 1}-09-30"
