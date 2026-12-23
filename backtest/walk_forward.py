"""單檔 walk-forward：逐期用 as-of 重算五模式分數，疊上股價與後續報酬。

用途是回答「系統在**當時**看得到什麼、給了什麼訊號」，而不是「事後看它該給什麼」。
每個評分日都在 `api.asof.as_of()` context 內執行，資料可見性由 point-in-time
view 層強制（見 `api/asof.py`）。

forward return 刻意**不**走 as-of 連線 —— 那是要被預測的結果，本來就該用未來資料。

Run:
    python -m backtest.walk_forward 2408
    python -m backtest.walk_forward 2408 --freq W --start 2025-01-01 --csv out.csv
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, timedelta

from api.asof import as_of
from api.services import Thresholds, score_stock
from etl.db import connect

MODES = ["momentum", "core_value", "core_growth", "breakout", "emerging"]
MODE_LABEL = {
    "momentum": "波段", "core_value": "價值", "core_growth": "成長",
    "breakout": "創高", "emerging": "初升",
}
FWD_DAYS = [20, 60]


def _trading_days(conn, code: str, start: str, end: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT date FROM price_daily WHERE code = ? AND date BETWEEN ? AND ? "
        "AND close IS NOT NULL ORDER BY date", (code, start, end))]


def _sample_dates(days: list[str], freq: str) -> list[str]:
    """從交易日序列取樣：M = 每月第一個交易日，W = 每週第一個，D = 全部。"""
    if freq == "D":
        return days
    keyfn = (lambda d: d[:7]) if freq == "M" else (
        lambda d: date.fromisoformat(d).isocalendar()[:2])
    out, seen = [], set()
    for d in days:
        k = keyfn(d)
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("--start", default="2024-07-01")
    ap.add_argument("--end", default=None)
    ap.add_argument("--freq", default="M", choices=["D", "W", "M"])
    ap.add_argument("--csv", default=None)
    args = ap.parse_args()

    conn = connect()
    end = args.end or conn.execute("SELECT MAX(date) FROM price_daily").fetchone()[0]
    days = _trading_days(conn, args.code, args.start, end)
    if not days:
        print(f"{args.code} 在 {args.start}~{end} 沒有價格資料")
        return 1
    closes = dict(conn.execute(
        "SELECT date, close FROM price_daily WHERE code = ? AND close IS NOT NULL",
        (args.code,)))
    all_days = _trading_days(conn, args.code, "1990-01-01", "2999-12-31")
    idx = {d: i for i, d in enumerate(all_days)}

    def fwd(d: str, n: int) -> float | None:
        i = idx.get(d)
        if i is None or i + n >= len(all_days):
            return None
        a, b = closes.get(d), closes.get(all_days[i + n])
        return (b - a) / a * 100 if a and b else None

    rows = []
    for d in _sample_dates(days, args.freq):
        with as_of(d):
            r = score_stock(args.code, Thresholds())
        if not r:
            continue
        rec = {
            "date": d, "close": closes.get(d),
            "cap_yi": r.get("market_cap_yi"),
            "cyclical": (r.get("cyclical") or {}).get("position"),
        }
        for m in MODES:
            sc = (r.get(m) or {}).get("scores") or {}
            rec[f"{m}_total"] = sc.get("total")
            rec[f"{m}_tag"] = (r.get(m) or {}).get("tag")
            rec[f"{m}_uni"] = (r.get(m) or {}).get("in_universe")
        for n in FWD_DAYS:
            rec[f"fwd{n}"] = fwd(d, n)
        rows.append(rec)
    conn.close()

    hdr = (f"{'日期':<12}{'收盤':>8}{'市值億':>8}{'循環':>6}  "
           + "".join(f"{MODE_LABEL[m]:>11}" for m in MODES)
           + "".join(f"{'fwd'+str(n):>9}" for n in FWD_DAYS))
    print(hdr)
    print("-" * 118)
    for r in rows:
        cells = []
        for m in MODES:
            t, g, u = r[f"{m}_total"], r[f"{m}_tag"], r[f"{m}_uni"]
            cells.append("        —  " if not u else f"{(t if t is not None else 0):>6.0f}{_g(g):>5}")
        f = "".join(
            (f"{r['fwd'+str(n)]:>8.1f}%" if r.get("fwd" + str(n)) is not None else f"{'—':>9}")
            for n in FWD_DAYS)
        print(f"{r['date']:<12}{r['close'] or 0:>8.1f}{r['cap_yi'] or 0:>8.0f}"
              f"{_cyc(r['cyclical']):>6}  " + "".join(cells) + f)

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"\n已寫出 {args.csv}（{len(rows)} 列）")
    return 0


def _g(tag: str | None) -> str:
    return {"strong": "★", "watch": "○", "ref": "·"}.get(tag or "", "")


def _cyc(p: str | None) -> str:
    return {"peak": "峰", "trough": "谷", "mid": "中"}.get(p or "", "")


if __name__ == "__main__":
    raise SystemExit(main())
