#!/usr/bin/env python
"""清掉 FinMind 日頻表在**非交易日**落地的垃圾列。

背景（2026-08 實證）：FinMind 的日頻 dataset 在國定假日會回一批 row，數值全部
錯亂而且**不會報錯**。實測 2026-06-19（端午）3037 的 PER 從前一交易日 142.3 掉到
19.1、隔一交易日又回 147.8；2454 是 70.0 → 11.3 → 71.2，全市場 548 檔無一倖免。

這些列污染兩個地方：
  1. 個股頁估值 panel 的 min/max 區間（3037 的 6M 下緣被拉到 19.1，真實是 45.8）
  2. 核心價值 / 核心成長評分用的 24M PER/PBR 百分位

`etl/etl_calendar.trading_days()` 已在三支 ETL 加了寫入前防線，這支負責清存量。
判斷依據同樣是「`price_daily` 完全沒這天 = 沒開市」（price_daily scope ~660 檔，
真交易日不可能整批沒價格）。

用法：
    python scripts/purge_holiday_rows.py            # dry-run，只列出要刪什麼
    python scripts/purge_holiday_rows.py --apply    # 真的刪
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from etl.db import connect

# 三張 FinMind 日頻表。都是 (code, date) PK，都以 price_daily 的交易日為準。
TABLES = ["per_pbr_daily", "institutional_daily", "foreign_shareholding"]


def main() -> int:
    apply = "--apply" in sys.argv
    conn = connect()
    try:
        grand = 0
        for table in TABLES:
            bad = conn.execute(
                f"""SELECT date, COUNT(*) FROM {table} v
                    WHERE NOT EXISTS (SELECT 1 FROM price_daily p WHERE p.date = v.date)
                    GROUP BY date ORDER BY date"""
            ).fetchall()
            if not bad:
                print(f"{table:<22} ✓ 無非交易日資料")
                continue
            n = sum(c for _, c in bad)
            grand += n
            dates = ", ".join(f"{d}({c})" for d, c in bad)
            print(f"{table:<22} {n:>6} 列  →  {dates}")
            if apply:
                conn.execute(
                    f"""DELETE FROM {table} WHERE date IN (
                            SELECT DISTINCT date FROM {table} v
                            WHERE NOT EXISTS (
                                SELECT 1 FROM price_daily p WHERE p.date = v.date))"""
                )
        if apply:
            conn.commit()
            print(f"\n已刪除 {grand} 列。")
        elif grand:
            print(f"\n共 {grand} 列待刪（dry-run）。加 --apply 實際執行。")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
