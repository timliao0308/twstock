from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from FinMind.data import DataLoader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl import finmind_throttle
from etl.cli import parse_bool_flag, parse_int_arg, resolve_codes
from etl.db import connect, load_common_universe_codes
from etl import market_bulk
from etl.etl_calendar import latest_trading_day, trading_days

DEFAULT_LOOKBACK_MONTHS = 7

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


def update_per_pbr(
    conn, dl: DataLoader, code: str, start: str, valid_days: set | None = None
) -> tuple[int, int]:
    """回 (寫入列數, 被假日濾掉的列數)。`valid_days` 見 etl_calendar.trading_days。"""
    df = finmind_throttle.fetch(
        dl.taiwan_stock_per_pbr, stock_id=code, start_date=start
    )
    if df is None or df.empty:
        return 0, 0
    rows = [
        (
            code,
            r["date"],
            float(r["PER"]) if r.get("PER") is not None else None,
            float(r["PBR"]) if r.get("PBR") is not None else None,
            float(r["dividend_yield"]) if r.get("dividend_yield") is not None else None,
        )
        for _, r in df.iterrows()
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
        INSERT OR REPLACE INTO per_pbr_daily
            (code, date, per, pbr, dividend_yield)
        VALUES (?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    return cur.rowcount, dropped


def _fallback_start_str(today: date, lookback_months: int) -> str:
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
    """Pre-scan per_pbr_daily 找誰需要 update。回傳 [(code, start_date)]。"""
    if not codes:
        return []
    placeholders = ",".join("?" * len(codes))
    rows = conn.execute(
        f"SELECT code, MAX(date) FROM per_pbr_daily "
        f"WHERE code IN ({placeholders}) GROUP BY code",
        codes,
    ).fetchall()
    last_by_code: dict[str, str | None] = {r[0]: r[1] for r in rows}

    work: list[tuple[str, str]] = []
    for code in codes:
        last = last_by_code.get(code)
        if not force and last and last >= target_date:
            continue
        if last:
            next_date = (datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
            work.append((code, next_date))
        else:
            work.append((code, fallback_start))
    return work



def _resolve_bulk_work(conn, codes: list[str], target_date: str) -> list[tuple[str, str]]:
    """Bulk 階段專用的 pre-scan —— 跟 FinMind 那支 (`_resolve_per_code_start`) 分開。

    差別只有一個，但很重要：**沒有任何歷史的代號，start 給 `target_date` 而不是
    7 個月前的 `fallback_start`。**

    理由：`market_bulk.prefill` 是用 `min(start)` 決定要抓幾天（再裁到
    `BULK_MAX_DAYS`）。全市場 scope 裡永遠有約 170 檔是**下市/停牌的殘留**
    （universe 是季度 refresh，FinMind 的 taiwan_stock_info 保留歷史列；實測
    2026-09-08：勝麗、亞獅康-KY、日盛金…全部 price_daily 也沒有紀錄）。
    它們永遠不會被官方端點回傳、因此 `last` 永遠是 None，若沿用 7 個月前當
    start，`min()` 就被它們釘死 → 每天都去抓滿 15 天的 TWSE 全市場檔，
    而其中 14 天早就有資料了。給 `target_date` 之後，穩態下就只抓當天 1 天。

    廣度的代價因此是零：bulk 一天 2 個 HTTP 請求就涵蓋 1,969 檔。
    """
    if not codes:
        return []
    last_by_code: dict[str, str] = {}
    for i in range(0, len(codes), 900):  # SQLite 變數上限
        chunk = codes[i:i + 900]
        ph = ",".join("?" * len(chunk))
        for c, last in conn.execute(
            f"SELECT code, MAX(date) FROM per_pbr_daily WHERE code IN ({ph}) GROUP BY code",
            chunk,
        ):
            if last:
                last_by_code[c] = last

    work: list[tuple[str, str]] = []
    for code in codes:
        last = last_by_code.get(code)
        if last and last >= target_date:
            continue
        if last:
            nxt = (datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
            work.append((code, nxt))
        else:
            work.append((code, target_date))
    return work


def _bulk_write(conn, date_str: str, items: list) -> int:
    """market_bulk.valuation_by_date 的結果 → per_pbr_daily。"""
    rows = [(code, date_str, per, pbr, dy) for code, (per, pbr, dy) in items]
    cur = conn.executemany(
        """INSERT OR REPLACE INTO per_pbr_daily
           (code, date, per, pbr, dividend_yield) VALUES (?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    return cur.rowcount


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("valuation", source="finmind")

    codes = resolve_codes(sys.argv, parse_codes_arg)
    if not codes:
        print("no codes to update (watchlist empty / --codes blank / universe empty)")
        run_log.finish_run(run_id, "error", returncode=1, error_msg="no codes")
        return 1

    lookback_months = parse_int_arg(sys.argv, "--lookback-months", DEFAULT_LOOKBACK_MONTHS)
    force = parse_bool_flag(sys.argv, "--force")
    # bulk 階段預設吃全市場；`--bulk-codes-only` 退回「只補 scope 內的代號」。
    bulk_full_market = not parse_bool_flag(sys.argv, "--bulk-codes-only")
    today = date.today()
    fallback_start = _fallback_start_str(today, lookback_months)

    conn = connect()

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
    #
    # **Bulk 的 scope 是全市場 common，不是 `codes`（2026-09-08）**：官方端點反正
    # 一次就回整個市場，裁到 `--from-universe 100` 的 660 檔只是把已經拿到手的
    # 資料丟掉。而 `per_pbr_daily` 的覆蓋率直接決定同業估值比較做不做得起來 ——
    # 修完 tag 分類後，「電信服務」8 檔裡只有 3 檔在舊 scope 內，中華電/台灣大
    # 的同業估值 panel 因此整個消失（見 開發筆記「tag 分類品質」）。
    # FinMind 迴圈**維持原本的 `codes` scope**，所以這個廣度的額度成本是零。
    if not force:
        bulk_codes = load_common_universe_codes(conn) if bulk_full_market else codes
        bulk_work = _resolve_bulk_work(conn, bulk_codes, target_date)
        if bulk_work:
            market_bulk.prefill(
                conn,
                work=bulk_work,
                target_date=target_date,
                valid_days=trading_days(conn),
                fetch=lambda d, latest: market_bulk.valuation_by_date(d, tpex_is_latest=latest),
                write=_bulk_write,
                label=f"valuation (bulk scope={len(bulk_codes)})",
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
                n, dropped = update_per_pbr(conn, dl, code, start_str, valid_days)
                dropped_total += dropped
                suffix = f"  (holiday rows dropped: {dropped})" if dropped else ""
                print(f"[{i}/{len(work)}] {code:<6} per_pbr + {n:>4}  (from {start_str}){suffix}")
                grand_total += n
                succeeded += 1
            except Exception as e:
                failed_codes.append(code)
                print(f"[{i}/{len(work)}] {code:<6} ERROR: {e}")

        print("-" * 80)
        total = conn.execute("SELECT COUNT(*) FROM per_pbr_daily").fetchone()[0]
        print(
            f"Inserted this run: {grand_total}  |  "
            f"attempted={len(work)} succeeded={succeeded} skipped={skipped}  |  "
            f"Total rows in DB: {total}"
        )
        if dropped_total:
            # 正常情況只在假日後第一次跑時出現幾百列。數字異常大 = prices ETL
            # 可能有空洞（那些日子被誤判成假日），要去查 price_daily。
            print(f"Holiday rows dropped this run: {dropped_total}")
        run_log.finish_run(
            run_id,
            # 2026-08：原本無條件 "success"（同批修正，見 update_prices）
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
