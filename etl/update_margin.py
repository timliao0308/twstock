"""ETL: 全市場信用交易餘額 → margin_daily。

Source: FinMind `taiwan_stock_margin_purchase_short_sale_total`（免費方案可用；
**整段區間只要 1 個 call**，跟逐檔 ETL 完全不同的成本結構，回溯到 2015 也只花一次
quota）。注意跟個股級的 `taiwan_stock_margin_purchase_short_sale` 不同，本表是
市場合計。

為什麼要這支：台股「大跌又大漲」最常見的機制是融資斷頭 → 強制賣壓 → 洗乾淨 →
反彈。融資餘額單日暴減 + 指數暴跌 = 洗盤（可能結束），跟「基本面轉空的慢跌」是完全
不同的兩件事 —— 而這是美股 VIX 看不到、台股獨有的觀測點。2026-07 實證：

    7/28  -175,998 張
    7/29  -331,140 張   (單日 -3.6%)
    7/30   -63,436 張
    7/31  +442,947 張   (回補)
    7/27~7/30 累計 -653,378 張 (-7.0%)

同期 VIX 最高才 20.66，完全沒有反映這件事。

FinMind 的 name 分三類，各自一列：
  MarginPurchase      → margin_*（融資，單位張）
  MarginPurchaseMoney → margin_balance_amt（融資，單位元）
  ShortSale           → short_*（融券，單位張）

CLI:
  python -m etl.update_margin                      # 增量（從 MAX(date)+1 起）
  python -m etl.update_margin --backfill           # 回溯 BACKFILL_START
  python -m etl.update_margin --force              # 跳過 pre-scan，重抓近 LOOKBACK_DAYS
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl.cli import parse_bool_flag
from etl.db import connect
from etl.etl_calendar import latest_trading_day
from etl.finmind_throttle import fetch as throttled_fetch, make_loader

BACKFILL_START = "2015-01-01"   # FinMind 這個 dataset 的實際起點約 2015-01-05
LOOKBACK_DAYS = 30              # --force / 首次增量時往回抓多久

# FinMind name → (欄位前綴, 是否為金額列)
NAME_MAP = {
    "MarginPurchase": "margin",
    "ShortSale": "short",
    "MarginPurchaseMoney": "margin_money",
}


def _int(v) -> int | None:
    if v is None or v != v:  # NaN
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _resolve_start(conn, backfill: bool, force: bool) -> str | None:
    """回傳起抓日期；已最新則回 None。"""
    if backfill:
        return BACKFILL_START
    if force:
        return (date.today() - timedelta(days=LOOKBACK_DAYS)).isoformat()

    target = latest_trading_day(conn)
    last = conn.execute("SELECT MAX(date) FROM margin_daily").fetchone()[0]
    if last and target and last >= target:
        return None  # 已最新，pre-scan 跳過
    if last:
        return (datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
    return (date.today() - timedelta(days=LOOKBACK_DAYS)).isoformat()


def fetch_rows(start: str, end: str) -> list[tuple]:
    """打 FinMind 抓 [start, end]，long format 攤平成 1 row/day。"""
    dl = make_loader()

    df = throttled_fetch(
        dl.taiwan_stock_margin_purchase_short_sale_total,
        start_date=start,
        end_date=end,
    )
    if df is None or len(df) == 0:
        return []

    # date → {prefix: row}
    per_day: dict[str, dict] = {}
    for rec in df.to_dict("records"):
        prefix = NAME_MAP.get(rec.get("name"))
        if prefix is None:
            continue
        per_day.setdefault(rec["date"], {})[prefix] = rec

    rows: list[tuple] = []
    for d in sorted(per_day):
        g = per_day[d]
        m = g.get("margin", {})
        s = g.get("short", {})
        mm = g.get("margin_money", {})
        # 融資列缺就整天跳過（只有金額或只有融券的日子沒有分析價值）
        if not m:
            continue
        rows.append((
            d,
            _int(m.get("TodayBalance")), _int(m.get("YesBalance")),
            _int(m.get("buy")), _int(m.get("sell")), _int(m.get("Return")),
            _int(mm.get("TodayBalance")),
            _int(s.get("TodayBalance")), _int(s.get("YesBalance")),
            _int(s.get("buy")), _int(s.get("sell")), _int(s.get("Return")),
        ))
    return rows


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("margin", source="finmind")

    backfill = parse_bool_flag(sys.argv, "--backfill")
    force = parse_bool_flag(sys.argv, "--force")

    conn = connect()
    try:
        start = _resolve_start(conn, backfill, force)
        if start is None:
            print(f"margin_daily up to date (>= {latest_trading_day(conn)}), skip")
            run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0, codes_skipped=1)
            return 0

        end = date.today().isoformat()
        if start > end:
            print(f"start {start} > end {end} (no new data), skip")
            run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0, codes_skipped=1)
            return 0

        print(f"fetching margin totals {start} ~ {end}"
              + ("  | BACKFILL" if backfill else "")
              + ("  | FORCE" if force else ""))

        rows = fetch_rows(start, end)
        if not rows:
            print("nothing to insert")
            run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0,
                               codes_attempted=1, codes_succeeded=1)
            return 0

        cur = conn.executemany(
            """INSERT OR REPLACE INTO margin_daily
               (date, margin_balance, margin_balance_prev, margin_buy, margin_sell,
                margin_return, margin_balance_amt,
                short_balance, short_balance_prev, short_buy, short_sell, short_return)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM margin_daily").fetchone()[0]
        print(f"Inserted/updated: {cur.rowcount}  |  Total rows: {total}"
              f"  |  range: {rows[0][0]} ~ {rows[-1][0]}")

        run_log.finish_run(
            run_id, "success", returncode=0,
            rows_inserted=cur.rowcount,
            codes_attempted=1, codes_succeeded=1,
        )
        return 0
    except Exception as e:
        run_log.finish_run(run_id, "error", returncode=1, error_msg=str(e))
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
