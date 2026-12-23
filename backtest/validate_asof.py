"""驗證 as-of 管線：重算歷史日期的分數，跟當時線上實際記錄的 `picks_score_history` 比對。

這是整個回測可信度的地基檢查。`picks_score_history` 是 2026-06-22 起每個交易日
由 `etl/snapshot_picks.py` 真實寫下的分數 —— 零 look-ahead、零事後修改。如果
as-of 重算跟它對不上，代表 point-in-time 層有洞（多看到未來資料，或少看到當時
已有的資料），回測結論就不可信。

不完全吻合不必然是 bug：快照之後對「更早日期」的資料回補（例如假日垃圾列清除、
價格 backfill）會讓今天重算的結果合理地不同於當時。所以輸出區分「欄位級差異」
並列出差異最大的個案供人工判讀，而不是只給一個通過/失敗。

Run:
    python -m backtest.validate_asof                 # 預設 3 個日期 × 80 檔
    python -m backtest.validate_asof --dates 5 --codes 150
"""
from __future__ import annotations

import argparse
import random
from collections import defaultdict

from api.asof import as_of
from api.services import Thresholds, score_stock
from etl.db import connect

MODES = ["momentum", "core_value", "core_growth", "breakout"]
NUM_FIELDS = ["total", "fundamental", "valuation", "technical", "chips", "peer_bonus"]
TOL = 0.051  # 記錄值為 REAL，容許浮點/四捨五入層級的差


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", type=int, default=3)
    ap.add_argument("--codes", type=int, default=80)
    ap.add_argument("--seed", type=int, default=20260819)
    args = ap.parse_args()

    conn = connect()
    all_dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT snapshot_date FROM picks_score_history ORDER BY snapshot_date"
    )]
    if not all_dates:
        print("picks_score_history 是空的，無法驗證")
        return 1
    rng = random.Random(args.seed)
    # 頭、中、尾都取到，避免只驗證單一時點
    picks = [all_dates[0], all_dates[len(all_dates) // 2], all_dates[-1]]
    picks += rng.sample(all_dates, max(0, args.dates - 3)) if args.dates > 3 else []
    dates = sorted(set(picks))[: args.dates]

    field_diff = defaultdict(list)   # (mode, field) -> [abs diff]
    tag_mismatch: list[tuple] = []
    worst: list[tuple] = []
    n_cmp = 0

    for d in dates:
        recorded = defaultdict(dict)
        for code, mode, *vals, tag, in_uni in conn.execute(
            "SELECT code, mode, total, fundamental, valuation, technical, chips, "
            "peer_bonus, tag, in_universe FROM picks_score_history "
            "WHERE snapshot_date = ?", (d,)
        ):
            recorded[code][mode] = (dict(zip(NUM_FIELDS, vals)), tag, in_uni)
        codes = sorted(recorded)
        if len(codes) > args.codes:
            codes = rng.sample(codes, args.codes)

        with as_of(d):
            t = Thresholds()
            for code in codes:
                try:
                    live = score_stock(code, t)
                except Exception as e:            # noqa: BLE001
                    print(f"  !! {d} {code} score_stock 例外: {type(e).__name__}: {e}")
                    continue
                if not live:
                    continue
                for mode in MODES:
                    if mode not in recorded[code] or mode not in live:
                        continue
                    rec_nums, rec_tag, _ = recorded[code][mode]
                    got = live[mode].get("scores") or {}
                    n_cmp += 1
                    for f in NUM_FIELDS:
                        a, b = rec_nums.get(f), got.get(f)
                        if a is None and b is None:
                            continue
                        diff = abs((a or 0) - (b or 0))
                        field_diff[(mode, f)].append(diff)
                        if diff > TOL:
                            worst.append((diff, d, code, mode, f, a, b))
                    if rec_tag != live[mode].get("tag"):
                        tag_mismatch.append((d, code, mode, rec_tag, live[mode].get("tag")))
        print(f"  {d}: 比對 {len(codes)} 檔完成")

    conn.close()

    print(f"\n=== as-of 重算 vs 線上記錄 ({len(dates)} 個日期, {n_cmp} 個 mode-instance) ===")
    print(f"{'mode':<13}{'field':<13}{'n':>6}{'完全相同':>10}{'>tol':>7}{'平均差':>9}{'最大差':>9}")
    for mode in MODES:
        for f in NUM_FIELDS:
            ds = field_diff.get((mode, f))
            if not ds:
                continue
            exact = sum(1 for x in ds if x <= 1e-9)
            over = sum(1 for x in ds if x > TOL)
            print(f"{mode:<13}{f:<13}{len(ds):>6}{exact/len(ds)*100:>9.1f}%"
                  f"{over:>7}{sum(ds)/len(ds):>9.3f}{max(ds):>9.2f}")

    print(f"\ntag 不一致: {len(tag_mismatch)} / {n_cmp}")
    for row in tag_mismatch[:10]:
        print("   ", row)
    if worst:
        print(f"\n差異最大的 10 筆（共 {len(worst)} 筆超過容差）:")
        for diff, d, code, mode, f, a, b in sorted(worst, reverse=True)[:10]:
            print(f"    {d} {code} {mode:<12} {f:<12} 記錄={a} 重算={b} 差={diff:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
