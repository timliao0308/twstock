from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import twstock

LOOKBACK_MONTHS = 6
TREND_WINDOW = 10
OUT_DIR = Path(__file__).parent / "charts"


def fetch(code: str):
    today = date.today()
    start = today - timedelta(days=LOOKBACK_MONTHS * 31)
    return twstock.Stock(code).fetch_from(start.year, start.month)


def main(code: str) -> int:
    bars = fetch(code)
    dates = [b.date.date() for b in bars]
    closes = [b.close for b in bars]
    lows = [b.low for b in bars]
    highs = [b.high for b in bars]

    support = min(lows)
    last_close = closes[-1]
    distance_pct = (last_close - support) / support * 100

    ma10 = [None] * (TREND_WINDOW - 1) + [
        sum(closes[i - TREND_WINDOW + 1 : i + 1]) / TREND_WINDOW
        for i in range(TREND_WINDOW - 1, len(closes))
    ]

    print(f"{code}  bars={len(bars)}  range={dates[0]} ~ {dates[-1]}")
    print(f"  last close = {last_close:.2f} ({dates[-1]})")
    print(f"  6M low (support) = {support:.2f}")
    print(f"  6M high          = {max(highs):.2f}")
    print(f"  distance to support = {distance_pct:+.2f}%")
    print()
    print("  Last 10 trading days:")
    print(f"  {'date':<12}{'open':>8}{'high':>8}{'low':>8}{'close':>8}{'volume':>12}")
    for b in bars[-10:]:
        print(
            f"  {str(b.date.date()):<12}"
            f"{b.open:>8.2f}{b.high:>8.2f}{b.low:>8.2f}{b.close:>8.2f}"
            f"{b.capacity:>12,}"
        )

    OUT_DIR.mkdir(exist_ok=True)
    out_path = OUT_DIR / f"{code}_{dates[-1]}.png"

    fig, ax = plt.subplots(figsize=(12, 6))
    ax.plot(dates, closes, label="Close", linewidth=1.5)
    ax.plot(dates, ma10, label=f"MA{TREND_WINDOW}", linewidth=1.2, linestyle="--")
    ax.axhline(
        support,
        color="red",
        linestyle=":",
        linewidth=1.2,
        label=f"6M support = {support:.2f}",
    )
    ax.fill_between(
        dates,
        support * 0.97,
        support * 1.03,
        color="red",
        alpha=0.08,
        label="±3% support zone",
    )
    ax.set_title(
        f"{code}  |  last={last_close:.2f}  support={support:.2f}  "
        f"dist={distance_pct:+.2f}%"
    )
    ax.set_xlabel("Date")
    ax.set_ylabel("Price (TWD)")
    ax.xaxis.set_major_locator(mdates.MonthLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    ax.legend(loc="best")
    ax.grid(alpha=0.3)
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(out_path, dpi=120)
    print(f"\nChart saved: {out_path}")
    return 0


if __name__ == "__main__":
    code = sys.argv[1] if len(sys.argv) > 1 else "2330"
    sys.exit(main(code))
