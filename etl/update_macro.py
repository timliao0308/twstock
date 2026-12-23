"""Fetch macro indicators (currently VIX) into macro_daily.

Adds new series easily: extend SERIES_SPEC with (key, yfinance_ticker).
Re-running is safe (INSERT OR REPLACE).

CLI:
  python -m etl.update_macro                          # 增量（從 MAX(date)-5d 起）
  python -m etl.update_macro --backfill               # 回溯 BACKFILL_LOOKBACK_DAYS
  python -m etl.update_macro --backfill --lookback-days 4000
  python -m etl.update_macro --backfill --series TWII # 只回溯單一 series
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import yfinance as yf

from etl.cli import parse_bool_flag, parse_int_arg
from etl.db import connect

# (series_key_in_db, yfinance_ticker)
SERIES_SPEC: list[tuple[str, str]] = [
    ("VIX", "^VIX"),
    ("US10Y", "^TNX"),
    ("DXY", "DX-Y.NYB"),
    ("USDTWD", "TWD=X"),
    ("USDJPY", "JPY=X"),
    ("TWII", "^TWII"),   # 台股加權指數（現貨）。給期現價差 basis（TX 期貨 − TWII）+ 大盤報酬基準用
]

INITIAL_LOOKBACK_DAYS = 400  # ~13 months for the 12M chart
# --backfill 預設回溯。訊號實證（analyze_market_regime.py）需要空頭樣本才有意義：
# 400 天只涵蓋單一多頭 regime，會讓所有「逢低買」訊號看起來無敵。
BACKFILL_LOOKBACK_DAYS = 4000  # ~11 年，yfinance ^TWII 可回到 2015


def fetch_start_for(conn, series: str, backfill_days: int | None = None) -> date:
    if backfill_days:
        return date.today() - timedelta(days=backfill_days)
    row = conn.execute(
        "SELECT MAX(date) FROM macro_daily WHERE series = ?", (series,)
    ).fetchone()
    last = row[0] if row else None
    if last:
        # re-fetch the last 5 days in case of late corrections
        return date.fromisoformat(last) - timedelta(days=5)
    return date.today() - timedelta(days=INITIAL_LOOKBACK_DAYS)


def update_one(
    conn, series: str, ticker: str, backfill_days: int | None = None
) -> tuple[int, str | None, str | None]:
    start = fetch_start_for(conn, series, backfill_days)
    end = date.today() + timedelta(days=1)  # yfinance end is exclusive
    df = yf.download(
        ticker,
        start=start.isoformat(),
        end=end.isoformat(),
        progress=False,
        auto_adjust=False,
    )
    if df.empty:
        return 0, None, None

    rows: list[tuple[str, str, float]] = []
    # yfinance >=0.2 returns MultiIndex columns when ticker count is ambiguous;
    # reduce to the Close series defensively.
    closes = df["Close"]
    if hasattr(closes, "columns"):
        closes = closes.iloc[:, 0]

    for ts, val in closes.items():
        if val is None or val != val:  # NaN
            continue
        d = ts.date().isoformat() if hasattr(ts, "date") else str(ts)[:10]
        rows.append((series, d, float(val)))

    if not rows:
        return 0, None, None

    conn.executemany(
        "INSERT OR REPLACE INTO macro_daily (series, date, value) VALUES (?, ?, ?)",
        rows,
    )
    conn.commit()
    return len(rows), rows[0][1], rows[-1][1]


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("macro", source="yfinance")

    backfill = parse_bool_flag(sys.argv, "--backfill")
    backfill_days = parse_int_arg(sys.argv, "--lookback-days", BACKFILL_LOOKBACK_DAYS) if backfill else None
    only_series = None
    for i, a in enumerate(sys.argv):
        if a == "--series" and i + 1 < len(sys.argv):
            only_series = {s.strip().upper() for s in sys.argv[i + 1].split(",")}

    spec = [(k, t) for k, t in SERIES_SPEC if only_series is None or k in only_series]

    conn = connect()
    print(
        f"Updating {len(spec)} macro series -> "
        f"{Path(conn.execute('PRAGMA database_list').fetchone()[2]).name}"
        + (f"  | BACKFILL {backfill_days}d" if backfill else "")
    )
    print("-" * 80)

    total = 0
    failed_codes: list[str] = []  # series keys that failed
    succeeded = 0
    try:
        for key, ticker in spec:
            try:
                n, first, last = update_one(conn, key, ticker, backfill_days)
                total += n
                succeeded += 1
                print(f"{key:<8} ({ticker:<8}) +{n:>4} rows  range={first} ~ {last}")
            except Exception as e:
                failed_codes.append(key)
                print(f"{key:<8} ({ticker:<8}) ERROR: {e}")

        grand = conn.execute("SELECT COUNT(*) FROM macro_daily").fetchone()[0]
        print("-" * 80)
        print(f"Inserted/refreshed: {total}  |  Total rows in macro_daily: {grand}")
        run_log.finish_run(
            run_id,
            # 2026-08：原本無條件 "success"。macro 只有 6 個 series，少一個就是
            # 整條指標斷掉（風險儀表板/美元強弱都會靜默失真），更該看得見。
            "success" if not failed_codes else "partial",
            returncode=0,
            error_msg=(None if not failed_codes
                       else f"{len(failed_codes)}/{len(spec)} series failed: "
                            + ",".join(failed_codes)),
            rows_inserted=total,
            codes_attempted=len(spec),
            codes_succeeded=succeeded,
            failed_codes=failed_codes,
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error",
            returncode=1,
            error_msg=str(e),
            rows_inserted=total,
            codes_attempted=len(spec),
            codes_succeeded=succeeded,
            failed_codes=failed_codes,
        )
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
