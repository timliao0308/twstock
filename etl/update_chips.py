from __future__ import annotations

import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from FinMind.data import DataLoader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl import finmind_throttle
from etl.cli import parse_bool_flag, parse_int_arg, resolve_codes
from etl.db import connect
from etl import market_bulk
from etl.etl_calendar import latest_trading_day, trading_days

DEFAULT_LOOKBACK_MONTHS = 7  # 多拉一些緩衝；分析端最多看 lookback_months（預設 6）

# make_loader 收斂到 etl/finmind_throttle.py（2026-09 多帳號 token pool）——
# 各模組自建 DataLoader 會讓所有呼叫壓在同一把 token 上，pool 形同虛設。
make_loader = finmind_throttle.make_loader


def parse_codes_arg(argv: list[str]) -> list[str] | None:
    for i, a in enumerate(argv):
        if a == "--codes" and i + 1 < len(argv):
            return [c.strip() for c in argv[i + 1].split(",") if c.strip()]
        if a.startswith("--codes="):
            return [c.strip() for c in a.split("=", 1)[1].split(",") if c.strip()]
    return None


def _classify(name: str) -> str | None:
    """三大法人類別歸類。FinMind name 欄使用英文值：
    Foreign_Investor / Foreign_Dealer_Self → foreign
    Investment_Trust → trust
    Dealer_self / Dealer_Hedging → dealer
    """
    if not isinstance(name, str):
        return None
    if name.startswith("Foreign"):
        return "foreign"
    if name == "Investment_Trust":
        return "trust"
    if name.startswith("Dealer"):
        return "dealer"
    return None


def _to_lots(shares: float) -> int:
    """股 → 張（1 張 = 1000 股）。四捨五入。"""
    if shares is None:
        return 0
    return int(round(shares / 1000))


def update_chips(
    conn, dl: DataLoader, code: str, start: str, valid_days: set | None = None
) -> tuple[int, int]:
    """回 (寫入列數, 被假日濾掉的列數)。`valid_days` 見 etl_calendar.trading_days。"""
    df = finmind_throttle.fetch(
        dl.taiwan_stock_institutional_investors, stock_id=code, start_date=start
    )
    if df is None or df.empty:
        return 0, 0

    # 聚合：每 (date, classification) 的 buy/sell 總和（股）
    agg: dict[tuple[str, str], dict[str, float]] = defaultdict(lambda: {"buy": 0.0, "sell": 0.0})
    for _, r in df.iterrows():
        cls = _classify(r.get("name"))
        if cls is None:
            continue
        d = r["date"]
        agg[(d, cls)]["buy"] += float(r.get("buy") or 0)
        agg[(d, cls)]["sell"] += float(r.get("sell") or 0)

    # 重組成每日一列
    by_date: dict[str, dict[str, int]] = {}
    for (d, cls), v in agg.items():
        net_lots = _to_lots(v["buy"] - v["sell"])
        row = by_date.setdefault(d, {"foreign": 0, "trust": 0, "dealer": 0})
        row[cls] += net_lots

    rows = [
        (
            code,
            d,
            v["foreign"],
            v["trust"],
            v["dealer"],
            v["foreign"] + v["trust"] + v["dealer"],
        )
        for d, v in by_date.items()
    ]
    dropped = 0
    if valid_days is not None:
        kept = [r for r in rows if r[1] in valid_days]
        dropped = len(rows) - len(kept)
        rows = kept
    if not rows:
        return 0, dropped
    cur = conn.executemany(
        """
        INSERT OR REPLACE INTO institutional_daily
            (code, date, foreign_net, trust_net, dealer_net, total_net)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    return cur.rowcount, dropped


def _fallback_start_str(today: date, lookback_months: int) -> str:
    """新股 (last_date IS NULL) 的回溯起點：今天往回 N 個月、月初 1 號。"""
    y, m = today.year, today.month
    for _ in range(lookback_months):
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    return f"{y:04d}-{m:02d}-01"


def _resolve_per_code_start(
    conn, codes: list[str], target_date: str, fallback_start: str, force: bool
) -> list[tuple[str, str]]:
    """Pre-scan: 撈每檔 institutional_daily 的 MAX(date)，判斷誰需要 update。

    回傳 [(code, start_date), ...]，只含「真正需要打 FinMind」的代碼。
    start_date = last_date + 1 天，新股回 fallback_start。

    --force 時跳過 pre-scan，全部視為需 update（start_date 仍用 last_date+1，省 bandwidth）。
    """
    if not codes:
        return []
    placeholders = ",".join("?" * len(codes))
    rows = conn.execute(
        f"SELECT code, MAX(date) FROM institutional_daily "
        f"WHERE code IN ({placeholders}) GROUP BY code",
        codes,
    ).fetchall()
    last_by_code: dict[str, str | None] = {r[0]: r[1] for r in rows}

    work: list[tuple[str, str]] = []
    for code in codes:
        last = last_by_code.get(code)
        if not force and last and last >= target_date:
            continue  # skip — DB 已含 target_date 資料
        if last:
            next_date = (datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
            work.append((code, next_date))
        else:
            work.append((code, fallback_start))  # 新股：回溯 N 個月
    return work



def _bulk_write(conn, date_str: str, items: list) -> int:
    """market_bulk.chips_by_date 的結果 → institutional_daily。單位已是張。"""
    rows = [(code, date_str, f, t, dlr, f + t + dlr) for code, (f, t, dlr) in items]
    cur = conn.executemany(
        """INSERT OR REPLACE INTO institutional_daily
           (code, date, foreign_net, trust_net, dealer_net, total_net)
           VALUES (?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    return cur.rowcount


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("chips", source="finmind")

    codes = resolve_codes(sys.argv, parse_codes_arg)
    if not codes:
        print("no codes to update (watchlist empty / --codes blank / universe empty)")
        run_log.finish_run(run_id, "error", returncode=1, error_msg="no codes")
        return 1

    lookback_months = parse_int_arg(sys.argv, "--lookback-months", DEFAULT_LOOKBACK_MONTHS)
    force = parse_bool_flag(sys.argv, "--force")
    today = date.today()
    fallback_start = _fallback_start_str(today, lookback_months)

    conn = connect()

    # Pre-scan: target_date 從 price_daily 推（自動處理週末 / 假日 / prices 還沒跑的情境）
    target_date = latest_trading_day(conn)
    if not target_date:
        print("price_daily 空，無法決定 target_date — 請先跑 update_prices")
        run_log.finish_run(run_id, "error", returncode=1, error_msg="price_daily empty")
        conn.close()
        return 1

    work = _resolve_per_code_start(conn, codes, target_date, fallback_start, force)
    skipped = len(codes) - len(work)

    # ---- Bulk 快速路徑（2026-09）------------------------------------------
    # TWSE/TPEx 官方「一天一次全市場」端點，取代逐檔 FinMind。動機見
    # etl/market_bulk.py 的 docstring：這支 90%+ 的執行時間是躺在 FinMind
    # 限流器裡睡覺（額度綁 IP、全域 600/hr，而 scope ~660 檔就是 660 次呼叫）。
    # bulk 補完後**重跑一次 pre-scan**，剩下的（TPEx 非最新日的估值、下市股、
    # 官方站當下掛掉）自然落回下面的 FinMind 迴圈 —— bulk 只是快速路徑，
    # FinMind 永遠是安全網。
    # --force 時跳過：那是「無視新鮮度強制重抓」的除錯路徑，bulk 補了也不會讓
    # pre-scan 縮短 work，只是白打官方站。
    if work and not force:
        market_bulk.prefill(
            conn,
            work=work,
            target_date=target_date,
            valid_days=trading_days(conn),
            fetch=lambda d, _latest: market_bulk.chips_by_date(d),
            write=_bulk_write,
            label="chips",
        )
        work = _resolve_per_code_start(conn, codes, target_date, fallback_start, force)
        skipped = len(codes) - len(work)
    # -----------------------------------------------------------------------

    dl = make_loader()
    auth = finmind_throttle.auth_label()
    print(
        f"FinMind mode: {auth}  |  scope={len(codes)} codes  |  "
        f"need update={len(work)}  skipped={skipped}  |  target={target_date}"
        + ("  |  FORCE" if force else "")
    )

    # 0 檔需更新 → 立刻 success 收工，連 FinMind loader 都不必動
    if not work:
        print(f"All {len(codes)} codes already up-to-date (target={target_date}). Skipping FinMind.")
        run_log.finish_run(
            run_id, "success",
            returncode=0,
            rows_inserted=0,
            codes_attempted=0,
            codes_succeeded=0,
            codes_skipped=skipped,
            finmind_calls=0,
            finmind_waits=0,
        )
        conn.close()
        return 0

    print("-" * 80)

    grand_total = 0
    failed_codes: list[str] = []
    succeeded = 0
    # 假日垃圾列防線（見 etl_calendar.trading_days）。一次撈起來給整輪共用。
    valid_days = trading_days(conn)
    dropped_total = 0
    try:
        for i, (code, start_str) in enumerate(work, 1):
            try:
                n, dropped = update_chips(conn, dl, code, start_str, valid_days)
                dropped_total += dropped
                suffix = f"  (holiday rows dropped: {dropped})" if dropped else ""
                print(f"[{i}/{len(work)}] {code:<6} institutional + {n:>4}  (from {start_str}){suffix}")
                grand_total += n
                succeeded += 1
            except Exception as e:
                failed_codes.append(code)
                print(f"[{i}/{len(work)}] {code:<6} ERROR: {e}")

        print("-" * 80)
        total = conn.execute("SELECT COUNT(*) FROM institutional_daily").fetchone()[0]
        print(
            f"Inserted this run: {grand_total}  |  "
            f"attempted={len(work)} succeeded={succeeded} skipped={skipped}  |  "
            f"Total rows in DB: {total}"
        )
        if dropped_total:
            print(f"Holiday rows dropped this run: {dropped_total}")
        run_log.finish_run(
            run_id,
            # 2026-08：原本無條件 "success"，失敗檔全被綠燈蓋住（同批修正見
            # update_prices / update_news / analyze_announcements）。
            "success" if not failed_codes else "partial",
            returncode=0,
            error_msg=(None if not failed_codes
                       else f"{len(failed_codes)}/{len(work)} codes failed"),
            rows_inserted=grand_total,
            codes_attempted=len(work),
            codes_succeeded=succeeded,
            codes_skipped=skipped,
            failed_codes=failed_codes,
            finmind_calls=finmind_throttle.session_calls(),
            finmind_waits=finmind_throttle.session_wait_sec(),
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error",
            returncode=1,
            error_msg=str(e),
            rows_inserted=grand_total,
            codes_attempted=len(work),
            codes_succeeded=succeeded,
            codes_skipped=skipped,
            failed_codes=failed_codes,
            finmind_calls=finmind_throttle.session_calls(),
            finmind_waits=finmind_throttle.session_wait_sec(),
        )
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
