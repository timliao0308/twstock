from __future__ import annotations

import sys
from datetime import date, timedelta

import numpy as np

from etl.db import connect

LOOKBACK_MONTHS = 6
TREND_WINDOW = 10
RECENT_PRICE_DAYS = 10
RECENT_REVENUE_MONTHS = 12
RECENT_QUARTERS = 6

KEY_METRICS = [
    ("Revenue", "營收"),
    ("GrossProfit", "毛利"),
    ("OperatingIncome", "營業利益"),
    ("IncomeAfterTaxes", "稅後淨利"),
    ("EPS", "EPS"),
]


def fmt_money(v: float | None, scale: float = 1e9, suffix: str = "B") -> str:
    if v is None:
        return "    n/a"
    return f"{v / scale:>8.2f}{suffix}"


def fmt_pct(v: float | None) -> str:
    if v is None:
        return "   n/a"
    return f"{v:+6.1f}%"


def slope_per_day(values: list[float]) -> float:
    y = np.array(values, dtype=float)
    x = np.arange(len(y), dtype=float)
    slope, _ = np.polyfit(x, y, 1)
    return float(slope)


def section(title: str) -> None:
    print()
    print(f"── {title} " + "─" * (80 - len(title) - 4))


def show_header(conn, code: str) -> dict | None:
    row = conn.execute(
        "SELECT name, industry, market, updated_at FROM stock_info WHERE code = ?",
        (code,),
    ).fetchone()
    if not row:
        print(f"⚠️  {code} not in stock_info. Run: python -m etl.update_fundamentals")
        return None
    name, industry, market, updated_at = row
    print()
    print(f"━━━ {code} {name}  ({industry} / {market}) ━━━")
    print(f"info updated: {updated_at}")
    return {"name": name, "industry": industry, "market": market}


def show_price(conn, code: str) -> None:
    today = date.today()
    since = (today - timedelta(days=LOOKBACK_MONTHS * 31)).isoformat()
    bars = conn.execute(
        """
        SELECT date, open, high, low, close, volume FROM price_daily
        WHERE code = ? AND date >= ? ORDER BY date ASC
        """,
        (code, since),
    ).fetchall()
    if not bars:
        section("Price (no data — run: python -m etl.update_prices)")
        return

    closes = [b[4] for b in bars]
    lows = [b[3] for b in bars]
    highs = [b[2] for b in bars]
    support = min(lows)
    high_6m = max(highs)
    last_close = closes[-1]
    last_date = bars[-1][0]
    dist_support = (last_close - support) / support * 100
    dist_high = (last_close - high_6m) / high_6m * 100

    if len(closes) >= TREND_WINDOW * 2:
        ma10 = [
            sum(closes[i - TREND_WINDOW + 1 : i + 1]) / TREND_WINDOW
            for i in range(TREND_WINDOW - 1, len(closes))
        ]
        slope = slope_per_day(ma10[-TREND_WINDOW:])
    else:
        slope = float("nan")

    section(f"Price ({len(bars)} bars, since {since})")
    print(f"  last close       {last_close:>10.2f}  ({last_date})")
    print(f"  6M support (low) {support:>10.2f}  dist {dist_support:+.2f}%")
    print(f"  6M high          {high_6m:>10.2f}  dist {dist_high:+.2f}%")
    print(f"  MA{TREND_WINDOW} slope        {slope:>10.4f}  ({'↓ down' if slope < 0 else '↑ up'})")

    print()
    print(f"  Recent {RECENT_PRICE_DAYS} bars:")
    print(f"  {'date':<12}{'open':>9}{'high':>9}{'low':>9}{'close':>9}{'chg%':>8}{'volume':>14}")
    recent = bars[-RECENT_PRICE_DAYS:]
    prev_close = bars[-RECENT_PRICE_DAYS - 1][4] if len(bars) > RECENT_PRICE_DAYS else None
    for d, o, h, l, c, v in recent:
        chg = (c / prev_close - 1) * 100 if prev_close else 0
        prev_close = c
        print(f"  {d:<12}{o:>9.2f}{h:>9.2f}{l:>9.2f}{c:>9.2f}{chg:>+7.2f}%{v:>14,}")


def show_revenue(conn, code: str) -> None:
    rows = conn.execute(
        """
        SELECT year, month, revenue FROM revenue_monthly
        WHERE code = ? ORDER BY year, month
        """,
        (code,),
    ).fetchall()
    if not rows:
        section("Monthly Revenue (no data)")
        return

    revenue_map = {(y, m): r for y, m, r in rows}
    recent = rows[-RECENT_REVENUE_MONTHS:]

    section(f"Monthly Revenue (latest {len(recent)} months)")
    print(f"  {'period':<10}{'revenue':>12}{'YoY':>10}{'MoM':>10}")
    for y, m, r in recent:
        py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
        prev_y = revenue_map.get((y - 1, m))
        prev_m = revenue_map.get((py, pm))
        yoy = (r / prev_y - 1) * 100 if prev_y else None
        mom = (r / prev_m - 1) * 100 if prev_m else None
        print(f"  {y}-{m:02d}    {fmt_money(r)}  {fmt_pct(yoy)}  {fmt_pct(mom)}")


def show_financials(conn, code: str) -> None:
    quarters = [
        r[0]
        for r in conn.execute(
            """
            SELECT DISTINCT quarter_end FROM financials_quarterly
            WHERE code = ? ORDER BY quarter_end DESC LIMIT ?
            """,
            (code, RECENT_QUARTERS),
        ).fetchall()
    ]
    if not quarters:
        section("Quarterly Financials (no data)")
        return
    quarters.reverse()  # 由舊到新

    metrics = {
        m: {q: None for q in quarters}
        for m, _ in KEY_METRICS
    }
    for row in conn.execute(
        f"""
        SELECT quarter_end, metric, value FROM financials_quarterly
        WHERE code = ? AND quarter_end IN ({','.join('?' * len(quarters))})
          AND metric IN ({','.join('?' * len(KEY_METRICS))})
        """,
        (code, *quarters, *(m for m, _ in KEY_METRICS)),
    ):
        q, metric, value = row
        if metric in metrics:
            metrics[metric][q] = value

    section(f"Quarterly Financials (latest {len(quarters)} quarters)")
    header = f"  {'metric':<14}" + "".join(f"{q[:7]:>11}" for q in quarters)
    print(header)
    for key, label in KEY_METRICS:
        cells = ""
        for q in quarters:
            v = metrics[key][q]
            if v is None:
                cells += f"{'n/a':>11}"
            elif key == "EPS":
                cells += f"{v:>11.2f}"
            else:
                cells += f"{v / 1e9:>10.2f}B"
        print(f"  {label:<14}{cells}")

    # 推導毛利率 / 營益率 / 淨利率
    print()
    print(f"  {'margin':<14}" + "".join(f"{q[:7]:>11}" for q in quarters))
    for key, label in [("GrossProfit", "毛利率"), ("OperatingIncome", "營益率"), ("IncomeAfterTaxes", "淨利率")]:
        cells = ""
        for q in quarters:
            num = metrics[key][q]
            den = metrics["Revenue"][q]
            if num is None or not den:
                cells += f"{'n/a':>11}"
            else:
                cells += f"{num / den * 100:>10.1f}%"
        print(f"  {label:<14}{cells}")


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python show.py <stock_code>")
        return 1
    code = sys.argv[1]
    conn = connect()
    if show_header(conn, code) is None:
        return 1
    show_price(conn, code)
    show_revenue(conn, code)
    show_financials(conn, code)
    conn.close()
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
