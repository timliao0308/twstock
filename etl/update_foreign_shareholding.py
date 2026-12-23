"""FinMind 外資持股比率 ETL → foreign_shareholding（每日，逐檔，pre-scan 增量）。

跟 update_chips（三大法人每日買賣超 = 流量）不同：這支抓「外資累計持股佔股本 %」=
存量。Source: FinMind TaiwanStockShareholding（DataLoader.taiwan_stock_shareholding）。

欄位對應（FinMind → DB）：
  ForeignInvestmentSharesRatio      → foreign_ratio (%)
  ForeignInvestmentShares           → foreign_shares (股)
  ForeignInvestmentUpperLimitRatio  → upper_limit_ratio (%)
  NumberOfSharesIssued              → shares_issued (股)

結構完全比照 update_chips：pre-scan（per-code MAX(date) vs latest_trading_day）只打缺資料
的代碼、從 last_date+1 增量；--force 跳 pre-scan；--codes / --from-universe / watchlist scope。
FinMind 全市場一次抓不到（需 data_id），所以逐檔 — 走共用 finmind_throttle 限流。
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from FinMind.data import DataLoader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl import finmind_throttle
from etl.cli import parse_bool_flag, parse_int_arg, resolve_codes
from etl.db import connect
from etl import market_bulk
from etl.etl_calendar import latest_trading_day, trading_days

DEFAULT_LOOKBACK_MONTHS = 7
# make_loader 收斂到 etl/finmind_throttle.py（2026-09 多帳號 token pool）——
# 各模組自建 DataLoader 會讓所有呼叫壓在同一把 token 上，pool 形同虛設。
make_loader = finmind_throttle.make_loader


def parse_codes_arg(argv: list[str]) -> list[str] | None:
    for i, a in enumerate(argv):
        if a == "--codes" and i + 1 < len(argv):
            return [c.strip() for c in argv[i + 1].split(",") if c.strip()]
        if a.startswith("--codes="):
            return [c.strip() for c in a.split("=", 1)[1].split(",") if c.strip()]
    return None


def _num(v):
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def update_one(
    conn, dl: DataLoader, code: str, start: str, valid_days: set | None = None
) -> tuple[int, int]:
    """回 (寫入列數, 被假日濾掉的列數)。`valid_days` 見 etl_calendar.trading_days。"""
    df = finmind_throttle.fetch(
        dl.taiwan_stock_shareholding, stock_id=code, start_date=start
    )
    if df is None or df.empty:
        return 0, 0
    rows = []
    for _, r in df.iterrows():
        d = r.get("date")
        if not d:
            continue
        ratio = _num(r.get("ForeignInvestmentSharesRatio"))
        shares = _num(r.get("ForeignInvestmentShares"))
        upper = _num(r.get("ForeignInvestmentUpperLimitRatio"))
        issued = _num(r.get("NumberOfSharesIssued"))
        rows.append((
            code, d, ratio,
            int(shares) if shares is not None else None,
            upper,
            int(issued) if issued is not None else None,
        ))
    dropped = 0
    if valid_days is not None:
        kept = [r for r in rows if r[1] in valid_days]
        dropped = len(rows) - len(kept)
        rows = kept
    if not rows:
        return 0, dropped
    cur = conn.executemany(
        """INSERT OR REPLACE INTO foreign_shareholding
           (code, date, foreign_ratio, foreign_shares, upper_limit_ratio, shares_issued)
           VALUES (?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    return cur.rowcount, dropped


def _fallback_start_str(today: date, lookback_months: int) -> str:
    y, m = today.year, today.month
    for _ in range(lookback_months):
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    return f"{y:04d}-{m:02d}-01"


def _resolve_per_code_start(conn, codes, target_date, fallback_start, force):
    if not codes:
        return []
    placeholders = ",".join("?" * len(codes))
    rows = conn.execute(
        f"SELECT code, MAX(date) FROM foreign_shareholding "
        f"WHERE code IN ({placeholders}) GROUP BY code",
        codes,
    ).fetchall()
    last_by_code = {r[0]: r[1] for r in rows}
    work = []
    for code in codes:
        last = last_by_code.get(code)
        if not force and last and last >= target_date:
            continue
        if last:
            nxt = (datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
            work.append((code, nxt))
        else:
            work.append((code, fallback_start))
    return work



def _bulk_write(conn, date_str: str, items: list) -> int:
    """market_bulk.foreign_by_date 的結果 → foreign_shareholding。"""
    rows = [(code, date_str, ratio, shares, upper, issued)
            for code, (ratio, shares, upper, issued) in items]
    cur = conn.executemany(
        """INSERT OR REPLACE INTO foreign_shareholding
           (code, date, foreign_ratio, foreign_shares, upper_limit_ratio, shares_issued)
           VALUES (?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    return cur.rowcount


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("foreign_shareholding", source="finmind")

    codes = resolve_codes(sys.argv, parse_codes_arg)
    if not codes:
        print("no codes to update")
        run_log.finish_run(run_id, "error", returncode=1, error_msg="no codes")
        return 1

    lookback_months = parse_int_arg(sys.argv, "--lookback-months", DEFAULT_LOOKBACK_MONTHS)
    force = parse_bool_flag(sys.argv, "--force")
    today = date.today()
    fallback_start = _fallback_start_str(today, lookback_months)

    conn = connect()
    target_date = latest_trading_day(conn)
    if not target_date:
        print("price_daily 空，無法決定 target_date — 請先跑 update_prices")
        run_log.finish_run(run_id, "error", returncode=1, error_msg="price_daily empty")
        conn.close()
        return 1

    work = _resolve_per_code_start(conn, codes, target_date, fallback_start, force)
    skipped = len(codes) - len(work)

    # ---- Bulk 快速路徑（2026-09）------------------------------------------
    # TWSE/TPEx 官方「一天一次全市場」端點，取代逐檔 FinMind。動機見
    # etl/market_bulk.py 的 docstring：這支 90%+ 的執行時間是躺在 FinMind
    # 限流器裡睡覺（額度綁 IP、全域 600/hr，而 scope ~660 檔就是 660 次呼叫）。
    # bulk 補完後**重跑一次 pre-scan**，剩下的（TPEx 非最新日的估值、下市股、
    # 官方站當下掛掉）自然落回下面的 FinMind 迴圈 —— bulk 只是快速路徑，
    # FinMind 永遠是安全網。
    # --force 時跳過：那是「無視新鮮度強制重抓」的除錯路徑，bulk 補了也不會讓
    # pre-scan 縮短 work，只是白打官方站。
    if work and not force:
        market_bulk.prefill(
            conn,
            work=work,
            target_date=target_date,
            valid_days=trading_days(conn),
            fetch=lambda d, _latest: market_bulk.foreign_by_date(d),
            write=_bulk_write,
            label="foreign_shareholding",
        )
        work = _resolve_per_code_start(conn, codes, target_date, fallback_start, force)
        skipped = len(codes) - len(work)
    # -----------------------------------------------------------------------

    dl = make_loader()
    auth = finmind_throttle.auth_label()
    print(f"FinMind: {auth} | scope={len(codes)} need_update={len(work)} skipped={skipped} target={target_date}"
          + ("  | FORCE" if force else ""))

    if not work:
        print(f"All {len(codes)} up-to-date. Skipping FinMind.")
        run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0,
                           codes_attempted=0, codes_succeeded=0, codes_skipped=skipped,
                           finmind_calls=0, finmind_waits=0)
        conn.close()
        return 0

    print("-" * 80)
    grand_total = 0
    failed_codes = []
    succeeded = 0
    # 假日垃圾列防線（見 etl_calendar.trading_days）。一次撈起來給整輪共用。
    valid_days = trading_days(conn)
    dropped_total = 0
    try:
        for i, (code, start_str) in enumerate(work, 1):
            try:
                n, dropped = update_one(conn, dl, code, start_str, valid_days)
                dropped_total += dropped
                suffix = f"  (holiday rows dropped: {dropped})" if dropped else ""
                print(f"[{i}/{len(work)}] {code:<6} foreign_holding + {n:>4}  (from {start_str}){suffix}")
                grand_total += n
                succeeded += 1
            except Exception as e:
                failed_codes.append(code)
                print(f"[{i}/{len(work)}] {code:<6} ERROR: {e}")
        print("-" * 80)
        total = conn.execute("SELECT COUNT(*) FROM foreign_shareholding").fetchone()[0]
        print(f"Inserted: {grand_total} | attempted={len(work)} ok={succeeded} skipped={skipped} | total rows={total}")
        if dropped_total:
            print(f"Holiday rows dropped this run: {dropped_total}")
        # 2026-08：原本無條件 "success"（同批修正，見 update_prices）
        run_log.finish_run(run_id,
                           "success" if not failed_codes else "partial",
                           returncode=0, rows_inserted=grand_total,
                           error_msg=(None if not failed_codes
                                      else f"{len(failed_codes)}/{len(work)} codes failed"),
                           codes_attempted=len(work), codes_succeeded=succeeded, codes_skipped=skipped,
                           failed_codes=failed_codes, finmind_calls=finmind_throttle.session_calls(),
                           finmind_waits=finmind_throttle.session_wait_sec())
        return 0
    except Exception as e:
        run_log.finish_run(run_id, "error", returncode=1, error_msg=str(e),
                           rows_inserted=grand_total, codes_attempted=len(work),
                           codes_succeeded=succeeded, codes_skipped=skipped, failed_codes=failed_codes,
                           finmind_calls=finmind_throttle.session_calls(),
                           finmind_waits=finmind_throttle.session_wait_sec())
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
