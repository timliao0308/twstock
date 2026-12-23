"""跑批：逐個 rebalance 日、逐模式產生 Top N 名單，寫進 data/backtest.db。

每個評分日都在 `api.asof.as_of()` 裡呼叫**與線上完全相同**的 `weekly_*_picks`，
不重寫任何評分邏輯 —— 回測與線上必須是同一個系統，否則結論套不回產品。

存的是「Top N 名單」而不是全 universe 分數，因為 `_apply_tag_cap` 的同族群
上限（2–4 檔）是產品的一部分：使用者真正看到、真正會買的就是這份被 cap 過的
清單。**已知限制**：因此無法從這份資料反推「全市場有幾檔 strong」——
tag cap 可能壓掉同族群的第 3 檔以後的 strong。

Run:
    python -m backtest.runner --start 2024-07-01 --end 2026-06-30 --freq W \\
        --chips neutral --top 30 --run-id main24m
    python -m backtest.runner --resume --run-id main24m      # 中斷後續跑
"""
from __future__ import annotations

import argparse
import time
from datetime import date, datetime

from api.asof import as_of
from api.services import (
    Thresholds, weekly_breakout_picks, weekly_core_picks,
    weekly_emerging_picks, weekly_growth_picks, weekly_picks,
)
from backtest import store
from etl.db import connect as connect_src

# mode → (函式, 額外參數)。市值門檻與線上 API 預設一致。
MODE_FN = {
    "momentum":    (weekly_picks,          {"min_cap_yi": 100}),
    "core_value":  (weekly_core_picks,     {"min_cap_yi": 1000}),
    "core_growth": (weekly_growth_picks,   {"min_cap_yi": 500}),
    "breakout":    (weekly_breakout_picks, {"min_cap_yi": 100}),
    "emerging":    (weekly_emerging_picks, {"min_cap_yi": 50, "max_cap_yi": 500}),
}


def rebalance_dates(start: str, end: str, freq: str) -> list[str]:
    """從全市場實際交易日取樣（用 price_daily 的 DISTINCT date，不靠外部行事曆）。"""
    conn = connect_src()
    days = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM price_daily WHERE date BETWEEN ? AND ? ORDER BY date",
        (start, end))]
    conn.close()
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
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--start", default="2024-07-01")
    ap.add_argument("--end", default="2026-06-30")
    ap.add_argument("--freq", default="W", choices=["D", "W", "M"])
    ap.add_argument("--chips", default="neutral", choices=["live", "neutral"])
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--modes", default=",".join(MODE_FN))
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--notes", default="")
    args = ap.parse_args()

    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    bad = [m for m in modes if m not in MODE_FN]
    if bad:
        print(f"未知模式: {bad}")
        return 1

    db = store.connect()
    db.execute(
        "INSERT OR REPLACE INTO backtest_runs (run_id, created_at, start_date, "
        "end_date, freq, chips_mode, top_n, modes, notes) VALUES (?,?,?,?,?,?,?,?,?)",
        (args.run_id, datetime.now().isoformat(timespec="seconds"), args.start,
         args.end, args.freq, args.chips, args.top, ",".join(modes), args.notes),
    )
    db.commit()

    done = set()
    if args.resume:
        done = {(r[0], r[1]) for r in db.execute(
            "SELECT as_of, mode FROM backtest_dates WHERE run_id = ?", (args.run_id,))}
        print(f"resume: 已完成 {len(done)} 個 (日期,模式) 組合")

    dates = rebalance_dates(args.start, args.end, args.freq)
    print(f"run_id={args.run_id} chips={args.chips} top={args.top} "
          f"{len(dates)} 個 rebalance 日 × {len(modes)} 模式")
    t0 = time.time()
    neutral = args.chips == "neutral"

    for i, d in enumerate(dates, 1):
        for mode in modes:
            if (d, mode) in done:
                continue
            fn, kw = MODE_FN[mode]
            m0 = time.time()
            try:
                with as_of(d, chips_neutral=neutral):
                    res = fn(Thresholds(), limit=args.top, **kw)
            except Exception as e:                                 # noqa: BLE001
                print(f"  !! {d} {mode}: {type(e).__name__}: {e}")
                continue
            rows = res.get("rows") or []
            payload = []
            tally = {"strong": 0, "watch": 0, "ref": 0}
            for rank, r in enumerate(rows, 1):
                sc = r.get("scores") or {}
                tally[r.get("tag") or "ref"] = tally.get(r.get("tag") or "ref", 0) + 1
                payload.append((
                    args.run_id, d, mode, rank, r["code"], r.get("tag"),
                    sc.get("total"), sc.get("fundamental"), sc.get("valuation"),
                    sc.get("technical"), sc.get("chips"), sc.get("chips_bonus"),
                    sc.get("peer_bonus"), r.get("market_cap_yi"),
                ))
            db.execute("DELETE FROM backtest_picks WHERE run_id=? AND as_of=? AND mode=?",
                       (args.run_id, d, mode))
            db.executemany(
                "INSERT INTO backtest_picks (run_id, as_of, mode, rank, code, tag, "
                "total, fundamental, valuation, technical, chips, chips_bonus, "
                "peer_bonus, market_cap_yi) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", payload)
            db.execute(
                "INSERT OR REPLACE INTO backtest_dates (run_id, as_of, mode, "
                "total_scored, n_rows, n_strong, n_watch, n_ref, elapsed_sec) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (args.run_id, d, mode, res.get("total_scored"), len(rows),
                 tally["strong"], tally["watch"], tally["ref"], round(time.time() - m0, 2)))
            db.commit()
        if i % 10 == 0 or i == len(dates):
            el = time.time() - t0
            print(f"  [{i}/{len(dates)}] {d}  已耗時 {el/60:.1f} 分"
                  f"（預估總計 {el/i*len(dates)/60:.1f} 分）")

    n = db.execute("SELECT COUNT(*) FROM backtest_picks WHERE run_id=?",
                   (args.run_id,)).fetchone()[0]
    print(f"完成：{n} 列 picks 寫入 {store.DB_PATH}")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
