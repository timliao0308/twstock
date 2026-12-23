"""Compute a full-market market_cap snapshot from official daily reports
× shares_outstanding.

Pipeline:
  1. Fetch TWSE 個股日成交資訊 (one HTTP call → all 上市 closes)
  2. Fetch TPEx 上櫃個股日成交 (one HTTP call → all 上櫃 closes)
  3. Join with shares_outstanding (must be populated first via
     etl/init/shares_outstanding.py) → market_cap = close × shares
  4. Insert into market_cap_snapshot for today's date

Run weekly:  python -m etl.init.market_cap_snapshot
Dry run:     python -m etl.init.market_cap_snapshot --dry-run
"""
from __future__ import annotations

import sys
import time
from datetime import date, timedelta
from typing import Any

import requests

from etl.db import connect

TWSE_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
TPEX_URL = (
    "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
)
HTTP_TIMEOUT = 20
USER_AGENT = "Mozilla/5.0 (stock-support-check)"
TWSE_LOOKBACK_DAYS = 7  # how far to walk back for the latest trading day


def http_get(url: str, params: dict | None = None) -> Any:
    r = requests.get(
        url,
        params=params,
        timeout=HTTP_TIMEOUT,
        headers={"User-Agent": USER_AGENT},
    )
    r.raise_for_status()
    return r.json()


def _find_close_table(payload: dict) -> dict | None:
    """MI_INDEX returns several tables; pick the one with 個股日成交。"""
    candidates: list[dict] = []
    if "tables" in payload and isinstance(payload["tables"], list):
        candidates.extend(payload["tables"])
    # Some shapes put fields/data at the top level.
    if "fields" in payload and "data" in payload:
        candidates.append({"fields": payload["fields"], "data": payload["data"]})
    for t in candidates:
        fields = t.get("fields") or []
        if "證券代號" in fields and "收盤價" in fields:
            return t
    return None


def parse_twse_closes(payload: dict) -> dict[str, float]:
    table = _find_close_table(payload)
    if not table:
        return {}
    fields = table["fields"]
    ci = fields.index("證券代號")
    pi = fields.index("收盤價")
    out: dict[str, float] = {}
    for row in table.get("data", []):
        try:
            sid = str(row[ci]).strip()
            raw = str(row[pi]).replace(",", "").strip()
            if not raw or raw in ("--", "X"):
                continue
            out[sid] = float(raw)
        except (IndexError, ValueError):
            continue
    return out


def fetch_twse_closes() -> tuple[dict[str, float], str]:
    """Return ({stock_id: close}, snapshot_date_yyyy_mm_dd).

    Walks back day-by-day up to TWSE_LOOKBACK_DAYS until we get data
    (handles weekends / holidays).
    """
    today = date.today()
    for offset in range(TWSE_LOOKBACK_DAYS):
        d = today - timedelta(days=offset)
        params = {
            "date": d.strftime("%Y%m%d"),
            "type": "ALLBUT0999",
            "response": "json",
        }
        try:
            payload = http_get(TWSE_URL, params=params)
        except Exception as e:
            print(f"  TWSE {d}: HTTP error {e}; trying earlier date")
            continue
        if payload.get("stat") and payload["stat"] != "OK":
            # Non-trading day or rate limited.
            continue
        closes = parse_twse_closes(payload)
        if closes:
            return closes, d.isoformat()
    return {}, today.isoformat()


def parse_tpex_closes(payload: list[dict]) -> dict[str, float]:
    """TPEx OpenAPI returns a list of dicts. Field names changed historically;
    we try several aliases."""
    code_keys = ("SecuritiesCompanyCode", "Code", "公司代號", "證券代號")
    close_keys = ("Close", "ClosingPrice", "收盤", "收盤價")
    out: dict[str, float] = {}
    for row in payload:
        sid = next((row[k] for k in code_keys if k in row and row[k]), None)
        cls = next((row[k] for k in close_keys if k in row and row[k] not in (None, "")), None)
        if sid is None or cls is None:
            continue
        try:
            out[str(sid).strip()] = float(str(cls).replace(",", ""))
        except ValueError:
            continue
    return out


def fetch_tpex_closes() -> dict[str, float]:
    payload = http_get(TPEX_URL)
    if not isinstance(payload, list):
        return {}
    return parse_tpex_closes(payload)


def parse_args(argv: list[str]) -> dict:
    return {"dry_run": "--dry-run" in argv}


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("market_cap_snapshot", source="twse_tpex")

    opts = parse_args(sys.argv)
    rows_written = 0
    conn = None

    try:
        print("Fetching TWSE 個股日成交 ...")
        twse_closes, snapshot_date = fetch_twse_closes()
        print(f"  TWSE: {len(twse_closes)} symbols  (date={snapshot_date})")

        print("Fetching TPEx 上櫃個股日成交 ...")
        time.sleep(0.5)
        tpex_closes = fetch_tpex_closes()
        print(f"  TPEx: {len(tpex_closes)} symbols")

        if not twse_closes and not tpex_closes:
            print("ABORT: both sources returned empty.")
            run_log.finish_run(run_id, "error", returncode=1, error_msg="both sources empty")
            return 1

        closes: dict[str, tuple[float, str]] = {}
        for sid, c in twse_closes.items():
            closes[sid] = (c, "twse")
        for sid, c in tpex_closes.items():
            closes.setdefault(sid, (c, "tpex"))

        conn = connect()

        rows = conn.execute(
            """
            SELECT u.stock_id, s.shares
            FROM stock_universe u
            LEFT JOIN shares_outstanding s ON s.stock_id = u.stock_id
            WHERE u.category = 'common' AND u.market IN ('twse','tpex')
            ORDER BY u.stock_id
            """
        ).fetchall()
        if not rows:
            msg = "stock_universe empty. Run etl.init.universe first."
            print(f"ABORT: {msg}")
            run_log.finish_run(run_id, "error", returncode=1, error_msg=msg)
            return 1

        # ── price_daily fallback ──
        # TWSE/TPEx 官方下載偶爾整批失敗（API flaky：ProtocolError / 回空），
        # 會讓整批股票市值變 NULL（2026-06-03 上市股全 missing_close 案例）。
        # price_daily 有獨立來源(twstock)的收盤，對官方沒抓到的 common 股用
        # price_daily 最新收盤(≤ snapshot_date)補上，讓 market cap 不因 TWSE 掛掉而消失。
        need_fallback = {sid for sid, _ in rows} - set(closes)
        if need_fallback:
            ph = ",".join("?" * len(need_fallback))
            fb = conn.execute(
                f"""SELECT p.code, p.close FROM price_daily p
                    JOIN (SELECT code, MAX(date) AS md FROM price_daily
                          WHERE code IN ({ph}) AND date <= ? AND close IS NOT NULL
                          GROUP BY code) m ON m.code = p.code AND m.md = p.date""",
                (*need_fallback, snapshot_date),
            ).fetchall()
            for sid, cl in fb:
                closes[sid] = (cl, "price_daily")
            print(f"  price_daily fallback: 補了 {len(fb)} / {len(need_fallback)} 檔"
                  f"（官方來源沒抓到的）")
            if not twse_closes:
                print("  ⚠️ TWSE 官方來源整批失敗，已靠 price_daily fallback 補上市股")

        n_total = len(rows)
        n_no_shares = sum(1 for _, sh in rows if sh is None)
        n_no_close = 0
        inserts: list[tuple] = []
        for sid, shares in rows:
            if sid not in closes:
                n_no_close += 1
                inserts.append((sid, snapshot_date, None, None, shares, "missing_close"))
                continue
            close, src = closes[sid]
            if shares is None:
                inserts.append((sid, snapshot_date, None, close, None, f"{src}_close+missing_shares"))
                continue
            mc = int(round(close * shares))
            inserts.append(
                (sid, snapshot_date, mc, close, shares, f"{src}_close+finmind_shares")
            )

        print("-" * 60)
        print(f"Universe (common stocks):    {n_total}")
        print(f"  missing close:             {n_no_close}")
        print(f"  missing shares_outstanding:{n_no_shares}")
        n_complete = sum(1 for _, _, mc, _, _, _ in inserts if mc is not None)
        print(f"  complete (have market_cap):{n_complete}")

        if opts["dry_run"]:
            print("\n[dry-run] not writing to DB. Sample top 10 by market_cap:")
            sample = sorted(
                [r for r in inserts if r[2] is not None], key=lambda r: r[2], reverse=True
            )[:10]
            for sid, _d, mc, close, sh, _src in sample:
                print(f"  {sid}  close={close:>8.2f}  shares={sh:>14,}  mc={mc:>15,}")
            run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0)
            return 0

        conn.executemany(
            "INSERT OR REPLACE INTO market_cap_snapshot "
            "(stock_id, snapshot_date, market_cap, close, shares, source) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            inserts,
        )
        conn.commit()
        rows_written = len(inserts)

        thresholds = [10e9, 50e9, 100e9, 500e9, 1e12, 5e12]
        labels = ["≥100億", "≥500億", "≥1000億", "≥5000億", "≥1兆", "≥5兆"]
        print(f"\nWrote {len(inserts)} rows for {snapshot_date}")
        print("Distribution (complete rows only):")
        for thr, lbl in zip(thresholds, labels):
            n = conn.execute(
                "SELECT COUNT(*) FROM market_cap_snapshot "
                "WHERE snapshot_date=? AND market_cap >= ?",
                (snapshot_date, thr),
            ).fetchone()[0]
            print(f"  {lbl:<10} {n:>5}")

        run_log.finish_run(
            run_id, "success",
            returncode=0,
            rows_inserted=rows_written,
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error",
            returncode=1,
            error_msg=str(e),
            rows_inserted=rows_written,
        )
        raise
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
