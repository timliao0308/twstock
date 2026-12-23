"""Phase-2 probe: fetch today's MOPS announcements, filter by market cap.

Goal: verify (a) we can hit the MOPS API reliably, (b) join against
market_cap_snapshot ≥100億 narrows the noise to a useful set, (c) the
subject text is enough to act on without paying extra detail-API calls.

Read-only — does not write to DB.

Run: python -m etl.init.announcements_probe
Options:
  --min-cap 1e10    minimum market_cap to include (default 1e10 = 100億)
  --market sii      restrict to sii (上市) / otc (上櫃) / "" all (default "")
"""
from __future__ import annotations

import sys
import time
from collections import Counter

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
    out = {"min_cap": 1e10, "market": ""}
    if "--min-cap" in argv:
        out["min_cap"] = float(argv[argv.index("--min-cap") + 1])
    if "--market" in argv:
        out["market"] = argv[argv.index("--market") + 1]
    return out


def fetch_announcements(market: str = "") -> list[dict]:
    body = {"count": "0", "marketKind": market}
    r = requests.post(API_URL, json=body, headers=HEADERS, timeout=20)
    r.raise_for_status()
    js = r.json()
    if js.get("code") != 200:
        raise RuntimeError(f"API code={js.get('code')} message={js.get('message')}")
    return js["result"]["data"]


def load_large_caps(conn, min_cap: float) -> dict[str, dict]:
    rows = conn.execute(
        """
        SELECT m.stock_id, m.market_cap, u.stock_name, u.industry
        FROM market_cap_snapshot m
        LEFT JOIN stock_universe u USING (stock_id)
        WHERE m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
          AND m.market_cap >= ?
        """,
        (min_cap,),
    ).fetchall()
    return {r[0]: {"market_cap": r[1], "name": r[2], "industry": r[3]} for r in rows}


def fmt_billion(n: float) -> str:
    if n >= 1e12:
        return f"{n/1e12:.2f}兆"
    return f"{n/1e8:.0f}億"


def main() -> int:
    opts = parse_args(sys.argv)
    print(f"Fetching MOPS 即時重大訊息  (marketKind='{opts['market']}')")
    t0 = time.time()
    data = fetch_announcements(opts["market"])
    print(f"  got {len(data)} entries in {time.time()-t0:.1f}s")

    conn = connect()
    cap_map = load_large_caps(conn, opts["min_cap"])
    print(f"  market_cap_snapshot ≥{fmt_billion(opts['min_cap'])}: {len(cap_map)} stocks")

    matched = [a for a in data if a["companyId"] in cap_map]
    unique_companies = {a["companyId"] for a in matched}
    print()
    print("-" * 70)
    print(f"Total announcements today: {len(data)}")
    print(f"  from ≥{fmt_billion(opts['min_cap'])} companies: {len(matched)} ({len(unique_companies)} unique)")
    print(f"  filtered out (small cap / unknown): {len(data) - len(matched)}")
    print()

    # Summary: top companies by announcement count
    by_co = Counter(a["companyId"] for a in matched)
    print("Top companies by announcement count today:")
    for cid, n in by_co.most_common(8):
        info = cap_map[cid]
        print(f"  {cid} {info['name'] or '?':<8} ({fmt_billion(info['market_cap']):>6})  "
              f"{n} 則  [{info['industry'] or '-'}]")
    print()

    print(f"Sample matched announcements (chronological, latest 15):")
    for a in matched[:15]:
        info = cap_map[a["companyId"]]
        print(f"  [{a['date']} {a['time']}] {a['companyId']} {info['name'] or a['companyAbbreviation']} "
              f"({fmt_billion(info['market_cap'])}): {a['subject']}")

    # Subject keyword distribution — rough sense of signal types
    print()
    keywords = ["股利", "減資", "增資", "法說", "合併", "處分", "投資",
                "董事", "經理", "訴訟", "借款", "認股", "庫藏", "財務報告"]
    print("Subject keyword hits (matched only):")
    for kw in keywords:
        n = sum(1 for a in matched if kw in a["subject"])
        if n:
            print(f"  {kw}: {n}")

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
