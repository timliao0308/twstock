"""ETL: pull MOPS 即時重大訊息 into the `announcements` table.

Source: MOPS public-API endpoint `home_page/t05sr01_1`. The endpoint returns
a single rolling snapshot of "today's" announcements, market-wide; there is
no `since`/`page` parameter. We fetch the whole snapshot and rely on the
PK `(announce_date, stock_id, serial_number)` + `INSERT OR IGNORE` for
de-dup, so calling this multiple times a day is safe.

Notes:
- MOPS WAF rejects bare clients — full browser-style headers are required.
- The `date` in the API is in 民國 (e.g. "115/05/06"). We store 西元.
- We store the full universe; ≥100億 filtering is a query-time concern.

Run: python -m etl.update_announcements
Options:
  --market sii   restrict to sii / otc / rotc / pub. Default "" (all).
"""
from __future__ import annotations

import sys
from datetime import datetime

import requests

from etl.db import connect

API_URL = "https://mops.twse.com.tw/mops/api/home_page/t05sr01_1"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Origin": "https://mops.twse.com.tw",
    "Referer": "https://mops.twse.com.tw/mops/",
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}


def parse_args(argv: list[str]) -> dict:
    out = {"market": ""}
    if "--market" in argv:
        out["market"] = argv[argv.index("--market") + 1]
    return out


def roc_to_iso(roc: str) -> str:
    """'115/05/06' → '2026-05-06'."""
    y, m, d = roc.split("/")
    return f"{int(y) + 1911:04d}-{int(m):02d}-{int(d):02d}"


def fetch_announcements(market: str) -> list[dict]:
    body = {"count": "0", "marketKind": market}
    r = requests.post(API_URL, json=body, headers=HEADERS, timeout=20)
    r.raise_for_status()
    js = r.json()
    if js.get("code") != 200:
        raise RuntimeError(f"API code={js.get('code')} message={js.get('message')}")
    return js["result"]["data"]


def upsert(conn, entries: list[dict]) -> tuple[int, int]:
    """Returns (inserted, skipped_duplicate)."""
    fetched_at = datetime.now().isoformat(timespec="seconds")
    rows = []
    for a in entries:
        params = (a.get("url") or {}).get("parameters") or {}
        serial = params.get("serialNumber")
        if serial is None:
            # Without a stable serial number we can't dedup; skip rather than
            # corrupt the table. Should be rare.
            continue
        rows.append(
            (
                roc_to_iso(a["date"]),
                a["time"],
                a["companyId"],
                a.get("companyAbbreviation"),
                a["subject"],
                int(serial),
                fetched_at,
            )
        )

    before = conn.execute("SELECT COUNT(*) FROM announcements").fetchone()[0]
    conn.executemany(
        """
        INSERT OR IGNORE INTO announcements
            (announce_date, announce_time, stock_id, company_name,
             subject, serial_number, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    after = conn.execute("SELECT COUNT(*) FROM announcements").fetchone()[0]
    inserted = after - before
    return inserted, len(rows) - inserted


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("announcements", source="mops")

    opts = parse_args(sys.argv)
    inserted = 0
    try:
        print(f"Fetching MOPS 即時重大訊息  (marketKind='{opts['market']}')")
        entries = fetch_announcements(opts["market"])
        print(f"  got {len(entries)} entries")

        conn = connect()
        try:
            inserted, dup = upsert(conn, entries)
            total = conn.execute("SELECT COUNT(*) FROM announcements").fetchone()[0]
            print(f"  inserted: {inserted}  |  already-seen (skipped): {dup}")
            print(f"  announcements total rows: {total}")
        finally:
            conn.close()

        run_log.finish_run(
            run_id, "success",
            returncode=0,
            rows_inserted=inserted,
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error",
            returncode=1,
            error_msg=str(e),
            rows_inserted=inserted,
        )
        raise


if __name__ == "__main__":
    sys.exit(main())
