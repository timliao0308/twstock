"""階段 3 報表：名單 vs 四組對照組、tag 分層、regime 分層。

**重疊樣本問題**：週度換股 + 持有 20/60 個交易日 → 相鄰期的報酬高度重疊，
把 103 期當成 103 個獨立觀測會嚴重高估顯著性。所以每個統計都同時報
「全樣本」與「不重疊子樣本」（fwd20 每 4 期取 1、fwd60 每 12 期取 1）。
判斷請以不重疊那欄為準。

Run:
    python -m backtest.report --run-id main24m --horizon 20
"""
from __future__ import annotations

import argparse
import statistics

from backtest import store

MODES = ["momentum", "core_value", "core_growth", "breakout", "emerging"]
LABEL = {"momentum": "波段回檔", "core_value": "核心價值", "core_growth": "核心成長",
         "breakout": "強勢創高", "emerging": "初升成長"}
CTRL_LABEL = {"picks": "名單", "twii": "大盤TWII", "universe": "universe等權",
              "bigcap": "市值前20", "momentum20d": "動能前20"}


def _dates(db, rid, mode):
    return [r[0] for r in db.execute(
        "SELECT DISTINCT as_of FROM backtest_control_returns WHERE run_id=? AND mode=? "
        "ORDER BY as_of", (rid, mode))]


def _series(db, rid, mode, control, h, dates=None):
    rows = dict(db.execute(
        f"SELECT as_of, ret{h} FROM backtest_control_returns "
        "WHERE run_id=? AND mode=? AND control=?", (rid, mode, control)))
    keys = dates if dates is not None else sorted(rows)
    return [rows[k] for k in keys if rows.get(k) is not None]


def _fmt(xs):
    return f"{statistics.mean(xs):>7.2f}%" if xs else f"{'—':>8}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--horizon", type=int, default=20, choices=[5, 20, 60])
    args = ap.parse_args()
    h = args.horizon
    step = {5: 1, 20: 4, 60: 12}[h]
    db = store.connect()
    rid = args.run_id
    meta = db.execute("SELECT start_date, end_date, chips_mode, top_n FROM backtest_runs "
                      "WHERE run_id=?", (rid,)).fetchone()
    print(f"run={rid}  {meta[0]}~{meta[1]}  chips={meta[2]}  Top{meta[3]}  "
          f"持有 {h} 個交易日  成本已扣 0.6%")

    print(f"\n══ 1. 名單 vs 對照組（平均 {h} 日報酬）══")
    print(f"{'模式':<10}{'期數':>5}" + "".join(f"{CTRL_LABEL[c]:>11}" for c in
          ["picks", "twii", "universe", "bigcap", "momentum20d"])
          + f"{'超額(vs大盤)':>13}{'隨機百分位':>11}")
    for m in MODES:
        ds = _dates(db, rid, m)
        if not ds:
            continue
        cells = "".join(_fmt(_series(db, rid, m, c, h, ds)) + "  " for c in
                        ["picks", "twii", "universe", "bigcap", "momentum20d"])
        p = _series(db, rid, m, "picks", h, ds)
        t = _series(db, rid, m, "twii", h, ds)
        exc = statistics.mean(p) - statistics.mean(t) if p and t else None
        rp = [r[0] for r in db.execute(
            f"SELECT rand_pct{h} FROM backtest_control_returns WHERE run_id=? AND mode=? "
            "AND control='picks' AND rand_pct%d IS NOT NULL" % h, (rid, m))]
        print(f"{LABEL[m]:<8}{len(ds):>5}  {cells}"
              f"{(f'{exc:+.2f}pp' if exc is not None else '—'):>12}"
              f"{(f'{statistics.mean(rp):.0f}' if rp else '—'):>10}")

    print(f"\n══ 2. 不重疊子樣本（每 {step} 期取 1，避免重疊高估顯著性）══")
    print(f"{'模式':<10}{'期數':>5}{'名單':>10}{'大堂':>10}{'超額':>10}{'勝率vs大盤':>12}")
    for m in MODES:
        ds = _dates(db, rid, m)[::step]
        p = _series(db, rid, m, "picks", h, ds)
        t = _series(db, rid, m, "twii", h, ds)
        if not p or not t or len(p) != len(t):
            pd = dict(db.execute(f"SELECT as_of, ret{h} FROM backtest_control_returns "
                                 "WHERE run_id=? AND mode=? AND control='picks'", (rid, m)))
            td = dict(db.execute(f"SELECT as_of, ret{h} FROM backtest_control_returns "
                                 "WHERE run_id=? AND mode=? AND control='twii'", (rid, m)))
            pairs = [(pd[d], td[d]) for d in ds if pd.get(d) is not None and td.get(d) is not None]
        else:
            pairs = list(zip(p, t))
        if not pairs:
            continue
        wins = sum(1 for a, b in pairs if a > b)
        print(f"{LABEL[m]:<8}{len(pairs):>5}{statistics.mean([a for a,_ in pairs]):>9.2f}%"
              f"{statistics.mean([b for _,b in pairs]):>9.2f}%"
              f"{statistics.mean([a-b for a,b in pairs]):>+9.2f}pp"
              f"{wins/len(pairs)*100:>11.0f}%")

    print(f"\n══ 3. tag 分層（個股層級，超額報酬 vs 大盤）══")
    print(f"{'模式':<10}{'strong n':>10}{'strong':>10}{'watch n':>9}{'watch':>10}"
          f"{'ref n':>8}{'ref':>10}   單調?")
    for m in MODES:
        cells, means = [], {}
        for tag in ("strong", "watch", "ref"):
            r = db.execute(
                f"SELECT COUNT(exc{h}), AVG(exc{h}) FROM backtest_pick_returns "
                "WHERE run_id=? AND mode=? AND tag=?", (rid, m, tag)).fetchone()
            means[tag] = r[1]
            cells.append(f"{r[0]:>9}" + (f"{r[1]:>+9.2f}pp" if r[1] is not None else f"{'—':>10}"))
        mono = ""
        if all(means[t] is not None for t in ("strong", "watch", "ref")):
            mono = "✓" if means["strong"] > means["watch"] > means["ref"] else "✗"
        print(f"{LABEL[m]:<8}" + "".join(cells) + f"   {mono}")

    print(f"\n══ 4. 依半年切（名單超額 vs 大盤，pp）══")
    periods = [("2024H2", "2024-07-01", "2024-12-31"), ("2025H1", "2025-01-01", "2025-06-30"),
               ("2025H2", "2025-07-01", "2025-12-31"), ("2026H1", "2026-01-01", "2026-06-30")]
    print(f"{'模式':<10}" + "".join(f"{p[0]:>11}" for p in periods))
    for m in MODES:
        cells = []
        for _, a, b in periods:
            pd = dict(db.execute(f"SELECT as_of, ret{h} FROM backtest_control_returns "
                                 "WHERE run_id=? AND mode=? AND control='picks' "
                                 "AND as_of BETWEEN ? AND ?", (rid, m, a, b)))
            td = dict(db.execute(f"SELECT as_of, ret{h} FROM backtest_control_returns "
                                 "WHERE run_id=? AND mode=? AND control='twii' "
                                 "AND as_of BETWEEN ? AND ?", (rid, m, a, b)))
            xs = [pd[d] - td[d] for d in pd if pd.get(d) is not None and td.get(d) is not None]
            cells.append(f"{statistics.mean(xs):>+10.2f}" if xs else f"{'—':>11}")
        print(f"{LABEL[m]:<8}" + "".join(cells))
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
