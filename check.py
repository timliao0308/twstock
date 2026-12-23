from __future__ import annotations

import sys
from datetime import date

from api.services import DEFAULTS, Thresholds, analyze, load_watchlist
from etl.db import connect

STALE_DAYS_WARN = DEFAULTS["stale_days_warn"]


def fmt(row: dict) -> str:
    mark = "⚠️ " if row["signal"] else "  "
    rev = row["rev_yoy"]
    rev_s = "  n/a " if rev is None else f"{rev:+6.1f}%"
    fund_flag = "-" if rev is None else ("Y" if row["fundamentals_ok"] else "N")
    vol = row["volume_confirms"]
    vol_flag = "-" if vol is None else ("Y" if vol else "N")
    return (
        f"{mark}{row['code']:<6} "
        f"{row['last_date']}  "
        f"close={row['last_close']:>8.2f}  "
        f"support={row['support']:>8.2f}  "
        f"dist={row['distance_pct']:+6.2f}%  "
        f"rev3m={rev_s}  "
        f"near={'Y' if row['near_support'] else 'N'} "
        f"bounce={'Y' if row['bouncing'] else 'N'} "
        f"vol={vol_flag} "
        f"fund={fund_flag}"
    )


def main() -> int:
    codes = load_watchlist()
    if not codes:
        print("watchlist.txt is empty")
        return 1

    t = Thresholds()
    conn = connect()
    print(
        f"Checking {len(codes)} stocks from DB\n"
        f"  rules: near=±{t.near_support_pct}% of {t.lookback_months}M low  |  "
        f"bounce={t.bounce_lookback_days}d touch + 實體陽線 + 收盤遞增  |  "
        f"fund=avg {t.revenue_lookback_months}m revenue YoY > {t.revenue_yoy_threshold:+.1f}% "
        f"(ETF n/a → pass)  |  vol = today > {t.volume_ma_window}d avg (informational)"
    )
    print("-" * 130)

    rows = []
    for code in codes:
        try:
            r = analyze(conn, code, t)
        except Exception as e:
            print(f"  {code:<6} ERROR: {e}")
            continue
        if r is None:
            print(f"  {code:<6} not enough data in DB (run: python -m etl.update_prices --backfill)")
            continue
        rows.append(r)
        print(fmt(r))

    if not rows:
        return 1

    freshest = max(date.fromisoformat(r["last_date"]) for r in rows)
    stale = (date.today() - freshest).days
    print("-" * 130)
    hits = sum(1 for r in rows if r["signal"])
    print(f"Signals: {hits}/{len(rows)}  |  Newest price: {freshest} ({stale}d ago)")
    if stale > STALE_DAYS_WARN:
        print("⚠️  Data is stale. Run: python -m etl.update_prices")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
