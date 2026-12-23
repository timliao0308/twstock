"""階段 3：算 forward return + 四組對照組，寫進 data/backtest.db。

**進出場假設**（回測最容易灌水的地方，寫死在這裡供人檢查）：
- 訊號日 = `as_of`，用當天收盤資料評分。
- 進場 = **次一交易日開盤**。對應真實流程：晚上 ETL 跑分、隔天開盤前 LINE
  推播、開盤買進。用訊號日收盤進場會偷到一天，是常見的灌水手法。
- 出場 = 進場後第 N 個交易日的開盤。
- 成本 = 來回 0.6%（手續費 0.1425%×2 + 證交稅 0.3%），直接從報酬扣掉。
- 等權重持有，期間不調整。

**對照組**（沒有對照組的回測沒有意義；打不贏這些就代表模式沒有存在價值）：
1. `twii`      —— 大盤（`macro_daily.TWII`），同期同窗口。
2. `universe`  —— 該模式當期 universe 全體等權。這同時是「隨機 N 檔」的期望值。
3. `bigcap`    —— 該 universe 市值前 N 大等權。
4. `momentum`  —— 該 universe 近 20 個交易日漲幅前 N 名等權。

另外算 `rand_pct`：把實際名單的報酬放進「同 universe 隨機抽同樣檔數」200 次的
分布裡，取它的百分位。這是真正的顯著性檢定 —— 贏過 universe 平均不稀奇，
要贏過隨機抽樣分布的高百分位才有意義。

Run:
    python -m backtest.evaluate --run-id main24m
"""
from __future__ import annotations

import argparse
import random
from bisect import bisect_left, bisect_right

from api.asof import connect_as_of
from backtest import store
from etl.db import connect as connect_src

FWD = [5, 20, 60]
COST_PCT = 0.6          # 來回手續費 + 證交稅
N_CONTROL = 20          # 對照組持股數
N_RANDOM_DRAWS = 200

# 各模式的 universe 市值區間（億），與 runner.MODE_FN 對齊
CAP_BAND = {
    "momentum":    (100, None),
    "core_value":  (1000, None),
    "core_growth": (500, None),
    "breakout":    (100, None),
    "emerging":    (50, 500),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS backtest_pick_returns (
    run_id TEXT NOT NULL, as_of TEXT NOT NULL, mode TEXT NOT NULL,
    code TEXT NOT NULL, tag TEXT, rank INTEGER,
    ret5 REAL, ret20 REAL, ret60 REAL,
    exc5 REAL, exc20 REAL, exc60 REAL,
    PRIMARY KEY (run_id, as_of, mode, code)
);
CREATE TABLE IF NOT EXISTS backtest_control_returns (
    run_id TEXT NOT NULL, as_of TEXT NOT NULL, mode TEXT NOT NULL,
    control TEXT NOT NULL, n INTEGER,
    ret5 REAL, ret20 REAL, ret60 REAL,
    rand_pct5 REAL, rand_pct20 REAL, rand_pct60 REAL,
    PRIMARY KEY (run_id, as_of, mode, control)
);
"""


class Prices:
    """全市場價格 + 交易日索引，一次載入記憶體。"""

    def __init__(self, since: str):
        conn = connect_src()
        self.open: dict[str, dict[str, float]] = {}
        for code, d, o in conn.execute(
                "SELECT code, date, open FROM price_daily WHERE date >= ? "
                "AND open IS NOT NULL AND open > 0", (since,)):
            self.open.setdefault(code, {})[d] = o
        self.days = sorted({d for m in self.open.values() for d in m})
        self.twii = dict(conn.execute(
            "SELECT date, value FROM macro_daily WHERE series='TWII' AND date >= ?",
            (since,)))
        self.twii_days = sorted(self.twii)
        conn.close()

    def next_day(self, d: str) -> str | None:
        i = bisect_right(self.days, d)
        return self.days[i] if i < len(self.days) else None

    def shift(self, d: str, n: int) -> str | None:
        i = bisect_left(self.days, d)
        j = i + n
        return self.days[j] if 0 <= j < len(self.days) else None

    def ret(self, code: str, entry: str, exit_: str) -> float | None:
        m = self.open.get(code)
        if not m:
            return None
        a, b = m.get(entry), m.get(exit_)
        if not a or not b:
            return None
        return (b - a) / a * 100 - COST_PCT

    def twii_ret(self, entry: str, exit_: str) -> float | None:
        def near(d):
            i = bisect_left(self.twii_days, d)
            return self.twii_days[i] if i < len(self.twii_days) else None
        a_d, b_d = near(entry), near(exit_)
        if not a_d or not b_d:
            return None
        a, b = self.twii.get(a_d), self.twii.get(b_d)
        return (b - a) / a * 100 if a and b else None


def eligible_universe(as_of: str, mode: str) -> list[tuple[str, float]]:
    """該日該模式的 universe：(code, market_cap_yi)，與 picks 用同一份市值來源。"""
    lo, hi = CAP_BAND[mode]
    conn = connect_as_of(as_of)
    sql = ("SELECT m.stock_id, m.market_cap/1e8 FROM market_cap_snapshot m "
           "JOIN stock_universe u ON u.stock_id = m.stock_id "
           "WHERE m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot) "
           "AND u.category='common' AND m.market_cap >= ?")
    params: list = [lo * 1e8]
    if hi is not None:
        sql += " AND m.market_cap < ?"
        params.append(hi * 1e8)
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return rows


def _mean(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--seed", type=int, default=20260820)
    args = ap.parse_args()

    db = store.connect()
    db.executescript(SCHEMA)
    rid = args.run_id
    meta = db.execute("SELECT start_date FROM backtest_runs WHERE run_id=?",
                      (rid,)).fetchone()
    if not meta:
        print(f"找不到 run_id={rid}")
        return 1

    px = Prices(since=meta[0])
    rng = random.Random(args.seed)
    db.execute("DELETE FROM backtest_pick_returns WHERE run_id=?", (rid,))
    db.execute("DELETE FROM backtest_control_returns WHERE run_id=?", (rid,))

    combos = db.execute(
        "SELECT DISTINCT as_of, mode FROM backtest_picks WHERE run_id=? ORDER BY as_of, mode",
        (rid,)).fetchall()
    print(f"run={rid}: {len(combos)} 個 (日期,模式) 組合")

    for i, (as_of, mode) in enumerate(combos, 1):
        entry = px.next_day(as_of)
        if not entry:
            continue
        exits = {n: px.shift(entry, n) for n in FWD}
        bench = {n: (px.twii_ret(entry, exits[n]) if exits[n] else None) for n in FWD}

        # ── 名單 ──
        picks = db.execute(
            "SELECT code, tag, rank FROM backtest_picks WHERE run_id=? AND as_of=? "
            "AND mode=? ORDER BY rank", (rid, as_of, mode)).fetchall()
        pick_rows, pick_ret = [], {n: [] for n in FWD}
        for code, tag, rank in picks:
            rets = {n: (px.ret(code, entry, exits[n]) if exits[n] else None) for n in FWD}
            for n in FWD:
                if rets[n] is not None:
                    pick_ret[n].append(rets[n])
            pick_rows.append((
                rid, as_of, mode, code, tag, rank,
                rets[5], rets[20], rets[60],
                *(None if rets[n] is None or bench[n] is None else rets[n] - bench[n]
                  for n in FWD),
            ))
        db.executemany(
            "INSERT OR REPLACE INTO backtest_pick_returns (run_id, as_of, mode, code, "
            "tag, rank, ret5, ret20, ret60, exc5, exc20, exc60) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", pick_rows)

        # ── 對照組 ──
        uni = eligible_universe(as_of, mode)
        uni_codes = [c for c, _ in uni if c in px.open]
        uni_ret = {n: {} for n in FWD}
        for c in uni_codes:
            for n in FWD:
                if exits[n]:
                    r = px.ret(c, entry, exits[n])
                    if r is not None:
                        uni_ret[n][c] = r

        controls: dict[str, dict] = {}
        controls["twii"] = {"n": 1, **{f"ret{n}": bench[n] for n in FWD}}
        controls["universe"] = {"n": len(uni_codes),
                                **{f"ret{n}": _mean(list(uni_ret[n].values())) for n in FWD}}
        big = [c for c, _ in sorted(uni, key=lambda x: -x[1])[:N_CONTROL]]
        controls["bigcap"] = {"n": len(big),
                              **{f"ret{n}": _mean([uni_ret[n].get(c) for c in big]) for n in FWD}}
        # 近 20 交易日漲幅前 N（用 as_of 當天為止的價格，無 look-ahead）
        m0 = px.shift(as_of, -20)
        mom = []
        for c in uni_codes:
            mp = px.open.get(c, {})
            a, b = (mp.get(m0) if m0 else None), mp.get(as_of)
            if a and b:
                mom.append((c, (b - a) / a))
        momtop = [c for c, _ in sorted(mom, key=lambda x: -x[1])[:N_CONTROL]]
        controls["momentum20d"] = {
            "n": len(momtop),
            **{f"ret{n}": _mean([uni_ret[n].get(c) for c in momtop]) for n in FWD}}

        # 名單本身 + 隨機抽樣百分位
        picks_entry = {"n": len(picks)}
        rand_pct = {}
        for n in FWD:
            picks_entry[f"ret{n}"] = _mean(pick_ret[n])
            pool = list(uni_ret[n].values())
            k = len(pick_ret[n])
            if picks_entry[f"ret{n}"] is not None and k and len(pool) >= k:
                draws = [sum(rng.sample(pool, k)) / k for _ in range(N_RANDOM_DRAWS)]
                rand_pct[n] = sum(1 for x in draws if x < picks_entry[f"ret{n}"]) / len(draws) * 100
            else:
                rand_pct[n] = None
        picks_entry.update({f"rand_pct{n}": rand_pct[n] for n in FWD})
        controls["picks"] = picks_entry

        db.executemany(
            "INSERT OR REPLACE INTO backtest_control_returns (run_id, as_of, mode, "
            "control, n, ret5, ret20, ret60, rand_pct5, rand_pct20, rand_pct60) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(rid, as_of, mode, name, c.get("n"), c.get("ret5"), c.get("ret20"),
              c.get("ret60"), c.get("rand_pct5"), c.get("rand_pct20"), c.get("rand_pct60"))
             for name, c in controls.items()])
        db.commit()
        if i % 50 == 0 or i == len(combos):
            print(f"  [{i}/{len(combos)}] {as_of} {mode}")

    n = db.execute("SELECT COUNT(*) FROM backtest_pick_returns WHERE run_id=?",
                   (rid,)).fetchone()[0]
    print(f"完成：{n} 列個股報酬 + 對照組")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
