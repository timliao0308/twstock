"""ETL: FinMind TaiwanStockTotalInstitutionalInvestors → market_institutional_daily.

Source: FinMind 全市場每日三大法人合計 dataset。每個交易日固定 6 個 name row：
    Foreign_Investor       — 外資及陸資
    Foreign_Dealer_Self    — 外資自營（多為 0，併入 foreign）
    Investment_Trust       — 投信
    Dealer_self            — 自營商自行
    Dealer_Hedging         — 自營商避險
    total                  — FinMind 已合計（驗證用，不入庫）

每 row 欄位 buy / sell 是「元」金額（不是張）。本 ETL aggregate 成 3 大類：
    foreign = Foreign_Investor + Foreign_Dealer_Self  (Dealer_Self 通常 0)
    trust   = Investment_Trust
    dealer  = Dealer_self + Dealer_Hedging
並算 net = buy - sell, total_net = foreign_net + trust_net + dealer_net。

為什麼跟 update_chips 並存：個股級 institutional_daily 是張數 × 681 檔 ETL 範圍；
本表是元 × 全市場（含 ETF）。給 futures_sentiment cross-check 用，比舊 SUM proxy
精準很多（不會被 ETL universe 切掉）。

Pre-scan: DB last_date >= latest_trading_day → skip。`--force` 跳過 pre-scan、`--backfill`
回灌到 2015。FinMind 一次 call 可一整段、不需 chunk。
"""
from __future__ import annotations

import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl import finmind_throttle
from etl.cli import parse_bool_flag, parse_int_arg
from etl.db import connect
from etl.etl_calendar import latest_trading_day

# 回補起點。原本只回 3 年（2023-05 起），那段幾乎是單一多頭 —— 任何「外資大賣之後」
# 的統計在單一 regime 裡都不可信（同 TWII 回補前 dev60 r=-0.364 的教訓）。整段區間
# 只要 1 個 FinMind call，所以直接回到跟 margin_daily / TWII 一樣的 2015。
BACKFILL_START = date(2015, 1, 1)
DEFAULT_INCREMENTAL_LOOKBACK_DAYS = 14  # 首次部署沒 last_date 時的 fallback 抓多少

# make_loader 收斂到 etl/finmind_throttle.py（2026-09 多帳號 token pool）——
# 各模組自建 DataLoader 會讓所有呼叫壓在同一把 token 上，pool 形同虛設。
make_loader = finmind_throttle.make_loader


# FinMind name → 我們的 internal key
def _classify(name: str) -> str | None:
    if not isinstance(name, str):
        return None
    if name == "total":
        return None  # FinMind 已算好的合計，不入庫
    if name.startswith("Foreign"):
        return "foreign"
    if name == "Investment_Trust":
        return "trust"
    if name.startswith("Dealer"):
        return "dealer"
    return None


def _resolve_start(conn, fallback: date, force: bool) -> date | None:
    """Pre-scan：DB 已最新到 latest_trading_day 回 None；否則回該從哪天抓。"""
    target = latest_trading_day(conn)
    if not target:
        return fallback
    if force:
        return fallback
    last = conn.execute(
        "SELECT MAX(date) FROM market_institutional_daily"
    ).fetchone()[0]
    if last and last >= target:
        return None
    if last:
        return datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)
    return fallback


def fetch_and_upsert(start: date, end: date) -> int:
    """打 FinMind、aggregate、upsert 進 DB。回傳 rowcount。"""
    dl = make_loader()
    df = finmind_throttle.fetch(
        dl.taiwan_stock_institutional_investors_total,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
    )
    if df is None or df.empty:
        return 0

    # df.columns 是 ['buy', 'date', 'name', 'sell']
    # aggregate by (date, our_key)
    agg: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {"buy": 0, "sell": 0})
    for _, row in df.iterrows():
        key = _classify(row["name"])
        if key is None:
            continue
        d = str(row["date"])
        agg[(d, key)]["buy"] += int(row["buy"] or 0)
        agg[(d, key)]["sell"] += int(row["sell"] or 0)

    # transform 成每日一 row 給 DB
    by_date: dict[str, dict[str, dict[str, int]]] = defaultdict(dict)
    for (d, key), bs in agg.items():
        by_date[d][key] = bs

    rows = []
    for d, parts in by_date.items():
        f = parts.get("foreign", {"buy": 0, "sell": 0})
        t = parts.get("trust", {"buy": 0, "sell": 0})
        de = parts.get("dealer", {"buy": 0, "sell": 0})
        f_net = f["buy"] - f["sell"]
        t_net = t["buy"] - t["sell"]
        d_net = de["buy"] - de["sell"]
        rows.append((
            d,
            f["buy"], f["sell"], f_net,
            t["buy"], t["sell"], t_net,
            de["buy"], de["sell"], d_net,
            f_net + t_net + d_net,  # total_net
        ))

    if not rows:
        return 0

    conn = connect()
    try:
        cur = conn.executemany(
            """INSERT OR REPLACE INTO market_institutional_daily
               (date, foreign_buy, foreign_sell, foreign_net,
                trust_buy, trust_sell, trust_net,
                dealer_buy, dealer_sell, dealer_net,
                total_net)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("market_institutional", source="finmind")

    backfill = parse_bool_flag(sys.argv, "--backfill")
    force = parse_bool_flag(sys.argv, "--force")
    lookback_days = parse_int_arg(sys.argv, "--lookback-days", DEFAULT_INCREMENTAL_LOOKBACK_DAYS)

    today = date.today()

    try:
        conn = connect()
        try:
            target_ltd = latest_trading_day(conn)
            end_date = (
                datetime.strptime(target_ltd, "%Y-%m-%d").date()
                if target_ltd else today - timedelta(days=1)
            )

            if backfill:
                start = BACKFILL_START
                print(f"BACKFILL mode: {start} ~ {end_date}")
            else:
                fallback = today - timedelta(days=lookback_days)
                start = _resolve_start(conn, fallback, force)
                if start is None:
                    print(f"market_institutional up to date (>= {target_ltd}), skip")
                    run_log.finish_run(
                        run_id, "success",
                        returncode=0,
                        rows_inserted=0,
                        codes_attempted=0,
                        codes_skipped=1,
                        finmind_calls=finmind_throttle.session_calls(),
                        finmind_waits=finmind_throttle.session_wait_sec(),
                    )
                    return 0
                if start > end_date:
                    print(f"start {start} > end {end_date} (no new trading day), skip")
                    run_log.finish_run(
                        run_id, "success",
                        returncode=0,
                        rows_inserted=0,
                        codes_attempted=0,
                        codes_skipped=1,
                        finmind_calls=finmind_throttle.session_calls(),
                        finmind_waits=finmind_throttle.session_wait_sec(),
                    )
                    return 0
                print(f"INCREMENTAL: {start} ~ {end_date}" + ("  | FORCE" if force else ""))
        finally:
            conn.close()

        auth = finmind_throttle.auth_label()
        print(f"Auth: {auth}")
        inserted = fetch_and_upsert(start, end_date)

        conn = connect()
        try:
            total = conn.execute("SELECT COUNT(*) FROM market_institutional_daily").fetchone()[0]
            latest = conn.execute("SELECT MAX(date) FROM market_institutional_daily").fetchone()[0]
        finally:
            conn.close()
        print(f"Inserted/updated: {inserted}  |  Total rows: {total}  |  Latest: {latest}")

        run_log.finish_run(
            run_id, "success",
            returncode=0,
            rows_inserted=inserted,
            codes_attempted=1,
            codes_succeeded=1,
            finmind_calls=finmind_throttle.session_calls(),
            finmind_waits=finmind_throttle.session_wait_sec(),
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error",
            returncode=1,
            error_msg=str(e),
            finmind_calls=finmind_throttle.session_calls(),
            finmind_waits=finmind_throttle.session_wait_sec(),
        )
        raise


if __name__ == "__main__":
    sys.exit(main())
