"""跑批結果的資料品質檢查 —— 在算任何績效之前先確認資料本身沒壞。

檢查項目刻意都是「不看報酬」的：覆蓋率、universe 穩定度、tag 分布、名單週轉率。
先確認資料合理，再談績效；否則很容易對著一份有洞的資料解釋出漂亮的故事。

Run:
    python -m backtest.inspect_run --run-id main24m
"""
from __future__ import annotations

import argparse

from backtest import store


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True)
    args = ap.parse_args()
    db = store.connect()
    rid = args.run_id

    meta = db.execute(
        "SELECT start_date, end_date, freq, chips_mode, top_n, modes FROM backtest_runs "
        "WHERE run_id = ?", (rid,)).fetchone()
    if not meta:
        print(f"找不到 run_id={rid}")
        return 1
    print(f"run={rid}  {meta[0]}~{meta[1]}  freq={meta[2]}  chips={meta[3]}  top={meta[4]}")

    print("\n── 覆蓋率 / universe 規模 ──")
    print(f"{'mode':<13}{'日期數':>7}{'名單列數':>9}{'平均每期':>9}"
          f"{'universe min~max':>20}{'空名單期數':>11}")
    for (mode,) in db.execute(
            "SELECT DISTINCT mode FROM backtest_dates WHERE run_id=? ORDER BY mode", (rid,)):
        r = db.execute(
            "SELECT COUNT(*), SUM(n_rows), MIN(total_scored), MAX(total_scored), "
            "SUM(CASE WHEN n_rows=0 THEN 1 ELSE 0 END) FROM backtest_dates "
            "WHERE run_id=? AND mode=?", (rid, mode)).fetchone()
        print(f"{mode:<13}{r[0]:>7}{r[1] or 0:>9}{(r[1] or 0)/max(r[0],1):>9.1f}"
              f"{str(r[2])+'~'+str(r[3]):>20}{r[4]:>11}")

    print("\n── tag 分布（占名單比例）──")
    print(f"{'mode':<13}{'strong':>9}{'watch':>9}{'ref':>9}   有 strong 的期數比例")
    for (mode,) in db.execute(
            "SELECT DISTINCT mode FROM backtest_dates WHERE run_id=? ORDER BY mode", (rid,)):
        r = db.execute(
            "SELECT SUM(n_strong), SUM(n_watch), SUM(n_ref), COUNT(*), "
            "SUM(CASE WHEN n_strong>0 THEN 1 ELSE 0 END) FROM backtest_dates "
            "WHERE run_id=? AND mode=?", (rid, mode)).fetchone()
        tot = (r[0] or 0) + (r[1] or 0) + (r[2] or 0)
        if not tot:
            continue
        print(f"{mode:<13}{(r[0] or 0)/tot*100:>8.1f}%{(r[1] or 0)/tot*100:>8.1f}%"
              f"{(r[2] or 0)/tot*100:>8.1f}%{r[4]/max(r[3],1)*100:>18.0f}%")

    print("\n── 名單週轉率（相鄰兩期的 Jaccard，1.0 = 完全沒變）──")
    for (mode,) in db.execute(
            "SELECT DISTINCT mode FROM backtest_dates WHERE run_id=? ORDER BY mode", (rid,)):
        dates = [r[0] for r in db.execute(
            "SELECT DISTINCT as_of FROM backtest_picks WHERE run_id=? AND mode=? "
            "ORDER BY as_of", (rid, mode))]
        js = []
        prev = None
        for d in dates:
            cur = {r[0] for r in db.execute(
                "SELECT code FROM backtest_picks WHERE run_id=? AND mode=? AND as_of=?",
                (rid, mode, d))}
            if prev:
                u = prev | cur
                js.append(len(prev & cur) / len(u) if u else 0)
            prev = cur
        if js:
            print(f"{mode:<13}平均 {sum(js)/len(js):.2f}   最低 {min(js):.2f}   最高 {max(js):.2f}")

    print("\n── 名單集中度：出現期數最多的個股 ──")
    for (mode,) in db.execute(
            "SELECT DISTINCT mode FROM backtest_dates WHERE run_id=? ORDER BY mode", (rid,)):
        n_dates = db.execute("SELECT COUNT(DISTINCT as_of) FROM backtest_picks "
                             "WHERE run_id=? AND mode=?", (rid, mode)).fetchone()[0]
        top = db.execute(
            "SELECT code, COUNT(*) c FROM backtest_picks WHERE run_id=? AND mode=? "
            "GROUP BY code ORDER BY c DESC LIMIT 5", (rid, mode)).fetchall()
        s = "  ".join(f"{c}({n}/{n_dates})" for c, n in top)
        print(f"{mode:<13}{s}")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
