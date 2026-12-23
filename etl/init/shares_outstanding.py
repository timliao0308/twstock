"""Populate shares_outstanding for the full common-stock universe.

Source: FinMind taiwan_stock_balance_sheet, metric 'OrdinaryShare' (普通股本),
falling back to 'CapitalStock' if absent. Shares = value / par_value. We
assume par_value=10 (NT$10) which
holds for ~99% of TW listed names; outliers will be visibly off when
cross-checked against PBR×Equity and can be patched manually later.

Pacing: 共用 etl/finmind_throttle.py（575/hr cap，跨 ETL 共用 hour budget）。
~2200 stocks → ~4 hours when bucket starts empty; longer if other ETLs
have already filled the window.

Run: python -m etl.init.shares_outstanding
Options:
  --skip-existing   skip stock_ids already in shares_outstanding (resume)
  --limit N         only process the first N stocks (smoke test)
  --codes 2330,...  override universe with explicit list
"""
from __future__ import annotations

import sys
import time
from datetime import date

from FinMind.data import DataLoader

from etl import finmind_throttle
from etl.db import connect

PAR_VALUE_DEFAULT = 10.0
LOOKBACK_YEARS = 1
# Defensive: 若 throttle 漏了什麼，FinMind 還是回 rate-limit 錯，再用 backoff retry
RATE_LIMIT_BACKOFF = 60
MAX_RATE_LIMIT_BACKOFF = 600

# make_loader 收斂到 etl/finmind_throttle.py（2026-09 多帳號 token pool）——
# 各模組自建 DataLoader 會讓所有呼叫壓在同一把 token 上，pool 形同虛設。
make_loader = finmind_throttle.make_loader


def is_rate_limit_error(e: Exception) -> bool:
    msg = str(e).lower()
    return (
        "402" in msg
        or "request limit" in msg
        or "upper limit" in msg
        or "rate limit" in msg
        or "too many" in msg
    )


def fetch_common_stock(dl: DataLoader, code: str, start: str) -> tuple[float, str] | None:
    """Return (common_stock_value, quarter_end) or None if no data."""
    df = finmind_throttle.fetch(
        dl.taiwan_stock_balance_sheet, stock_id=code, start_date=start
    )
    if df is None or df.empty:
        return None
    sub = df[df["type"] == "OrdinaryShare"]
    if sub.empty:
        sub = df[df["type"] == "CapitalStock"]
    if sub.empty:
        return None
    sub = sub.sort_values("date")
    last = sub.iloc[-1]
    return float(last["value"]), str(last["date"])


def parse_args(argv: list[str]) -> dict:
    out = {"skip_existing": False, "limit": None, "codes": None}
    if "--skip-existing" in argv:
        out["skip_existing"] = True
    if "--limit" in argv:
        i = argv.index("--limit")
        out["limit"] = int(argv[i + 1])
    if "--codes" in argv:
        i = argv.index("--codes")
        out["codes"] = [c.strip() for c in argv[i + 1].split(",") if c.strip()]
    return out


def load_targets(conn, opts: dict) -> list[str]:
    if opts["codes"]:
        return opts["codes"]
    sql = (
        "SELECT stock_id FROM stock_universe "
        "WHERE category = 'common' AND market IN ('twse','tpex') "
        "ORDER BY stock_id"
    )
    if opts["limit"]:
        sql += f" LIMIT {opts['limit']}"
    codes = [r[0] for r in conn.execute(sql).fetchall()]
    if opts["skip_existing"]:
        done = {
            r[0]
            for r in conn.execute("SELECT stock_id FROM shares_outstanding").fetchall()
        }
        codes = [c for c in codes if c not in done]
    return codes


def main() -> int:
    from etl import run_log, finmind_throttle
    run_id = run_log.start_run("shares_outstanding", source="finmind")

    opts = parse_args(sys.argv)
    today = date.today()
    start_date = today.replace(year=today.year - LOOKBACK_YEARS).isoformat()

    conn = connect()
    failed_codes: list[str] = []
    ok = miss = 0
    targets: list[str] = []

    try:
        targets = load_targets(conn, opts)
        if not targets:
            print("Nothing to do.")
            run_log.finish_run(
                run_id, "success", returncode=0,
                rows_inserted=0, codes_attempted=0, codes_succeeded=0,
            )
            return 0

        auth = finmind_throttle.auth_label()
        print(f"FinMind: {auth}  |  Targets: {len(targets)}")
        print(f"Lookback start: {start_date}  |  Par value assumed: {PAR_VALUE_DEFAULT}")
        print("-" * 70)

        dl = make_loader()
        state = {"backoff": RATE_LIMIT_BACKOFF}

        def fetch_with_retry(code: str) -> tuple[float, str] | None:
            for attempt in range(3):
                try:
                    return fetch_common_stock(dl, code, start_date)
                except Exception as e:
                    if is_rate_limit_error(e):
                        bo = state["backoff"]
                        print(f"  rate limited at {code} (attempt {attempt+1}); sleeping {bo}s")
                        time.sleep(bo)
                        state["backoff"] = min(bo * 2, MAX_RATE_LIMIT_BACKOFF)
                        continue
                    raise
            raise RuntimeError("rate limited; gave up after 3 attempts")

        t0 = time.time()
        for i, code in enumerate(targets, 1):
            try:
                res = fetch_with_retry(code)
                state["backoff"] = RATE_LIMIT_BACKOFF
                if res is None:
                    miss += 1
                else:
                    cs, qend = res
                    shares = int(cs / PAR_VALUE_DEFAULT)
                    conn.execute(
                        "INSERT OR REPLACE INTO shares_outstanding "
                        "(stock_id, shares, common_stock, par_value, quarter_end, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (code, shares, cs, PAR_VALUE_DEFAULT, qend, today.isoformat()),
                    )
                    conn.commit()
                    ok += 1
            except Exception as e:
                failed_codes.append(code)
                if len(failed_codes) <= 5:
                    print(f"  [{code}] ERROR: {e}")

            if i % 50 == 0 or i == len(targets):
                elapsed = time.time() - t0
                rate = i / elapsed if elapsed else 0
                eta = (len(targets) - i) / rate if rate else 0
                print(
                    f"  {i}/{len(targets)}  ok={ok} miss={miss} err={len(failed_codes)}  "
                    f"elapsed={elapsed:.0f}s  rate={rate:.2f}/s  eta={eta/60:.1f}min"
                )

        print("-" * 70)
        total = conn.execute("SELECT COUNT(*) FROM shares_outstanding").fetchone()[0]
        print(f"shares_outstanding total rows: {total}")
        print(f"this run: ok={ok}  miss={miss}  err={len(failed_codes)}")
        print(
            "Tip: re-run with --skip-existing to fill in failures without "
            "re-fetching already-done stocks."
        )
        run_log.finish_run(
            run_id,
            # 2026-08：原本無條件 "success"（同批修正，見 update_prices）
            "success" if not failed_codes else "partial",
            returncode=0,
            error_msg=(None if not failed_codes
                       else f"{len(failed_codes)}/{len(targets)} codes failed"),
            rows_inserted=ok,
            codes_attempted=len(targets),
            codes_succeeded=ok,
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
            rows_inserted=ok,
            codes_attempted=len(targets) if targets else 0,
            codes_succeeded=ok,
            failed_codes=failed_codes,
            finmind_calls=finmind_throttle.session_calls(),
            finmind_waits=finmind_throttle.session_wait_sec(),
        )
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
