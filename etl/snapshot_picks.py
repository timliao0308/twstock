"""ETL: 每日 picks 評分快照 → picks_score_history + picks_list_history。

Scope:
  - picks_score_history: 全市場 common stocks，market_cap ≥ 100 億（∪ watchlist）
  - picks_list_history: 4 模式各自 Top 30（用 picks fn 計算 rank order）

2026-05-26 從「watchlist ∪ Top 30 ∪ strong overflow ≈ 115 檔」擴成全市場
≈ 660 檔，讓使用者研究任何個股都能看到歷史評分趨勢。Watchlist 仍 union 進來
（保證使用者追蹤的票即使 market_cap < 100 億也有 history）。

snapshot_date 採用「最近交易日」(price_daily.MAX(date)) 而非 date.today()：
ETL 跨日跑時（例如昨晚因 monthly 撞檔卡到凌晨 00:57）不會把 snapshot 標到隔天；
週末手動 trigger 也會自動錨在最後一個交易日。設計來源跟 chips/valuation pre-scan
的 target_date 同一個 single source of truth。

每天 daily ETL 之後跑（snapshot 應反映「使用者當天看到的分數」）。
保留 60 天 rolling，每次跑會 prune > 60 天前的 row。

Run:
  python -m etl.snapshot_picks                    # 預設 today snapshot
  python -m etl.snapshot_picks --dry-run          # 只算 scope 不寫
  python -m etl.snapshot_picks --keep-days 90     # rolling 改 90 天
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta

from etl import run_log
from etl.db import connect

MODES = ["momentum", "core_value", "core_growth", "breakout"]
TOP_N = 30
DEFAULT_KEEP_DAYS = 60


SCOPE_MIN_CAP = 10_000_000_000  # 100 億 — 跟最寬的 picks universe (momentum / breakout) 對齊


def _resolve_universe(conn) -> tuple[set[str], dict[str, list[str]]]:
    """收集 snapshot scope（全市場 common stocks ≥ 100 億 ∪ watchlist）+ 各模式 Top 30 list。

    回傳 (scope_codes, top_lists)
      scope_codes: 全部要 snapshot 的 stock_id set（picks_score_history 用）
      top_lists:   {mode: [code in rank order]} for top 30 each mode（picks_list_history 用）
    """
    from api.services import (
        Thresholds,
        weekly_picks, weekly_core_picks, weekly_growth_picks, weekly_breakout_picks,
    )
    from etl.db import load_watchlist

    t = Thresholds()

    # Scope: 全市場 common stocks ≥ 100 億 ∪ watchlist
    # watchlist union 是為了保證使用者追蹤的票即使 market_cap < 100 億也有 history。
    scope: set[str] = {
        r[0] for r in conn.execute(
            """SELECT m.stock_id FROM market_cap_snapshot m
               JOIN stock_universe u ON u.stock_id = m.stock_id
               WHERE m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
                 AND m.market_cap >= ?
                 AND u.category = 'common'""",
            (SCOPE_MIN_CAP,),
        )
    }
    scope |= set(load_watchlist(conn))

    # Top 30 list per mode：透過 picks fn 計算 rank order（picks_list_history 用）
    top_lists: dict[str, list[str]] = {}
    fn_map = {
        "momentum": (weekly_picks, {"limit": TOP_N, "min_cap_yi": 100}),
        "core_value": (weekly_core_picks, {"limit": TOP_N, "min_cap_yi": 1000}),
        "core_growth": (weekly_growth_picks, {"limit": TOP_N, "min_cap_yi": 500}),
        "breakout": (weekly_breakout_picks, {"limit": TOP_N, "min_cap_yi": 100}),
    }
    for mode, (fn, kwargs) in fn_map.items():
        res = fn(t, **kwargs)
        top_only = (res.get("rows") or [])[:TOP_N]
        top_lists[mode] = [r["code"] for r in top_only]

    return scope, top_lists


def _snapshot_one_stock(conn, code: str, snapshot_date: str, t) -> int:
    """對單檔跑 score_stock → 寫 picks_score_history 4 row。回傳寫入 row 數。"""
    from api.services import score_stock

    try:
        s = score_stock(code, t)
    except Exception as e:
        print(f"  WARN {code} score_stock failed: {e}", file=sys.stderr)
        return 0
    if not s:
        return 0
    written = 0
    for mode in MODES:
        m = s.get(mode)
        if not m:
            continue
        sc = m.get("scores") or {}
        conn.execute(
            """INSERT OR REPLACE INTO picks_score_history
               (snapshot_date, code, mode, total, fundamental, valuation, technical,
                chips, peer_bonus, chips_bonus, tag, tag_base, in_universe)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                snapshot_date, code, mode,
                sc.get("total"),
                sc.get("fundamental"),
                sc.get("valuation"),
                sc.get("technical"),
                sc.get("chips"),
                sc.get("peer_bonus"),
                sc.get("chips_bonus"),
                m.get("tag"),
                m.get("tag_base"),
                1 if m.get("in_universe") else 0,
            ),
        )
        written += 1
    return written


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS,
                   help=f"rolling window (預設 {DEFAULT_KEEP_DAYS})")
    p.add_argument("--dry-run", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    run_id = run_log.start_run("snapshot_picks", source="internal")
    rows_written = 0
    try:
        conn = connect()
        try:
            from etl.etl_calendar import latest_trading_day
            snapshot_date_iso = latest_trading_day(conn)
            if not snapshot_date_iso:
                print("price_daily 空，無法決定 snapshot_date — 請先跑 update_prices")
                run_log.finish_run(run_id, "error", returncode=1, error_msg="price_daily empty")
                return 1
            today_iso = snapshot_date_iso  # 變數名保留，方便看 diff；語意改成「最近交易日」
            print(f"Snapshot date: {today_iso}  (latest trading day in price_daily)")

            scope, top_lists = _resolve_universe(conn)
            print(f"Scope: {len(scope)} codes (全市場 common ≥ 100 億 ∪ watchlist)")
            for mode, codes in top_lists.items():
                print(f"  {mode}: top {len(codes)} = {codes[:5]}...")

            if args.dry_run:
                print("\n[dry-run] 不寫 DB")
                run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0)
                return 0

            # 1. snapshot picks_list_history
            for mode, codes in top_lists.items():
                for rank, code in enumerate(codes, 1):
                    conn.execute(
                        "INSERT OR REPLACE INTO picks_list_history "
                        "(snapshot_date, mode, rank, code) VALUES (?,?,?,?)",
                        (today_iso, mode, rank, code),
                    )
            conn.commit()
            print(f"  picks_list_history: {sum(len(v) for v in top_lists.values())} rows")

            # 2. snapshot picks_score_history (per stock × 4 modes)
            from api.services import Thresholds
            t = Thresholds()
            stocks_done = 0
            for code in sorted(scope):
                n = _snapshot_one_stock(conn, code, today_iso, t)
                rows_written += n
                stocks_done += 1
                if stocks_done % 20 == 0:
                    print(f"  scored {stocks_done}/{len(scope)} stocks...")
                    conn.commit()
            conn.commit()
            print(f"  picks_score_history: {rows_written} rows ({stocks_done} stocks × ~4 modes)")

            # 3. prune > keep_days 前的 row
            cutoff = (date.today() - timedelta(days=args.keep_days)).isoformat()
            pruned1 = conn.execute(
                "DELETE FROM picks_score_history WHERE snapshot_date < ?", (cutoff,)
            ).rowcount
            pruned2 = conn.execute(
                "DELETE FROM picks_list_history WHERE snapshot_date < ?", (cutoff,)
            ).rowcount
            conn.commit()
            print(f"  pruned (< {cutoff}): {pruned1} score rows + {pruned2} list rows")

        finally:
            conn.close()
        run_log.finish_run(
            run_id, "success", returncode=0,
            rows_inserted=rows_written,
            codes_attempted=len(scope), codes_succeeded=stocks_done,
        )
        return 0
    except Exception as e:
        run_log.finish_run(run_id, "error", returncode=1, error_msg=str(e), rows_inserted=rows_written)
        raise


if __name__ == "__main__":
    sys.exit(main())
