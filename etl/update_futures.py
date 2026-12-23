"""ETL: TAIFEX 期貨三大法人 → futures_daily 表 (Tier 1)。

Source: 期交所官方 CSV (免費、無 rate limit、跟 FinMind 解耦)。
URL: https://www.taifex.com.tw/cht/3/futContractsDateDown
參數: queryStartDate=YYYY/MM/DD, queryEndDate=YYYY/MM/DD, commodityId=TXF
回傳: Big5 encoded CSV，每日 3 row（自營商 / 投信 / 外資及陸資）

Phase 1 只抓 TXF (臺股期貨大型)。日頻、跟 chips/valuation 同 cadence。
Pre-scan：只抓 last_date < latest_trading_day 的範圍（用 update_chips 同 pattern）。

CLI:
  python -m etl.update_futures                    # incremental 從 last_date+1 抓
  python -m etl.update_futures --force            # 跳過 pre-scan，全量抓 7 個月
  python -m etl.update_futures --lookback-months 13  # 首次部署回溯
"""
from __future__ import annotations

import csv
import io
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl.cli import parse_bool_flag, parse_int_arg
from etl.db import connect
from etl.etl_calendar import latest_trading_day

DEFAULT_LOOKBACK_MONTHS = 7

# TAIFEX CSV download
TAIFEX_URL = "https://www.taifex.com.tw/cht/3/futContractsDateDown"

# 抓多少天一次 batch（TAIFEX 單次最多看起來支援 1 個月左右；保守設 30 天）
MAX_RANGE_DAYS = 30

# 商品代碼對應（CLI 跟 DB 內部用 'TX'；TAIFEX URL 用 'TXF'；CSV 內顯示「臺股期貨」）
CONTRACT_MAP = {
    "TX": {"taifex_id": "TXF", "csv_name": "臺股期貨"},
}

# 身份別中文 → 我們的 internal key（對齊 institutional_daily）
INSTITUTION_MAP = {
    "自營商": "dealer",
    "投信": "trust",
    "外資及陸資": "foreign",
    "外資": "foreign",  # TAIFEX 偶爾簡寫
}

# CSV 欄位 index（順序固定，TAIFEX 公布的 schema）
COL_DATE = 0
COL_CONTRACT_NAME = 1
COL_INSTITUTION = 2
COL_LONG_VOLUME = 3
COL_SHORT_VOLUME = 5
COL_NET_VOLUME = 7
COL_LONG_OI = 9
COL_SHORT_OI = 11
COL_NET_OI = 13


def _fetch_taifex_csv(start: date, end: date, taifex_id: str) -> str:
    """打 TAIFEX，回傳 UTF-8 decoded CSV 文字。網路錯誤直接 raise。"""
    params = {
        "queryStartDate": start.strftime("%Y/%m/%d"),
        "queryEndDate": end.strftime("%Y/%m/%d"),
        "commodityId": taifex_id,
    }
    url = f"{TAIFEX_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; etl-bot)"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    # Big5 / MS950
    return raw.decode("big5", errors="replace")


def _parse_csv_rows(csv_text: str, contract_key: str, csv_name: str) -> list[tuple]:
    """Parse TAIFEX CSV 文字 → DB row tuples (8 個欄位)。"""
    reader = csv.reader(io.StringIO(csv_text))
    rows = list(reader)
    if not rows:
        return []

    out: list[tuple] = []
    for row in rows[1:]:  # 跳 header
        if not row or len(row) <= COL_NET_OI:
            continue
        # 過濾 commodity name（防 TAIFEX 一次回多商品；目前 queryParam 已限商品但保險用）
        if row[COL_CONTRACT_NAME].strip() != csv_name:
            continue
        institution_cn = row[COL_INSTITUTION].strip()
        institution = INSTITUTION_MAP.get(institution_cn)
        if institution is None:
            print(f"  WARN unknown institution: {institution_cn!r}", file=sys.stderr)
            continue

        # 日期 YYYY/MM/DD → YYYY-MM-DD
        date_iso = row[COL_DATE].strip().replace("/", "-")

        def _int(v: str) -> int:
            v = v.strip().replace(",", "")
            return int(v) if v and v not in ("-",) else 0

        out.append((
            date_iso,
            contract_key,
            institution,
            _int(row[COL_LONG_VOLUME]),
            _int(row[COL_SHORT_VOLUME]),
            _int(row[COL_NET_VOLUME]),
            _int(row[COL_LONG_OI]),
            _int(row[COL_SHORT_OI]),
            _int(row[COL_NET_OI]),
        ))
    return out


def _fetch_in_chunks(start: date, end: date, taifex_id: str, csv_name: str, contract_key: str) -> list[tuple]:
    """按 MAX_RANGE_DAYS 拆 batch 抓 TAIFEX。"""
    all_rows: list[tuple] = []
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=MAX_RANGE_DAYS - 1), end)
        try:
            csv_text = _fetch_taifex_csv(chunk_start, chunk_end, taifex_id)
            rows = _parse_csv_rows(csv_text, contract_key, csv_name)
            all_rows.extend(rows)
            print(f"  [{contract_key}] {chunk_start} ~ {chunk_end} → {len(rows)} rows")
        except Exception as e:
            print(f"  [{contract_key}] {chunk_start} ~ {chunk_end} ERROR: {e}", file=sys.stderr)
        chunk_start = chunk_end + timedelta(days=1)
        time.sleep(1)  # 對 TAIFEX server 客氣一點
    return all_rows


def _resolve_start(conn, contract_key: str, fallback: date, force: bool) -> date | None:
    """回傳「該從哪個日期抓 contract」。若 DB 已最新到 latest_trading_day 回 None。"""
    target = latest_trading_day(conn)
    if not target:
        return fallback  # price_daily 空，回 fallback（首次部署）
    if force:
        return fallback
    last = conn.execute(
        "SELECT MAX(date) FROM futures_daily WHERE contract = ?", (contract_key,)
    ).fetchone()[0]
    if last and last >= target:
        return None  # 已最新
    if last:
        return datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)
    return fallback


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("futures", source="taifex")

    lookback_months = parse_int_arg(sys.argv, "--lookback-months", DEFAULT_LOOKBACK_MONTHS)
    force = parse_bool_flag(sys.argv, "--force")
    today = date.today()
    # fallback start = 今天往回 N 個月、月初 1 號
    y, m = today.year, today.month
    for _ in range(lookback_months):
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    fallback_start = date(y, m, 1)

    conn = connect()

    try:
        # End date 上限：用 latest_trading_day（避免 query 超過 TAIFEX 已公布日，
        # 那會整批回 HTML alert page 拿不到任何資料）。price_daily 空時 fallback 用 today-1。
        target_ltd = latest_trading_day(conn)
        if target_ltd:
            end_date = datetime.strptime(target_ltd, "%Y-%m-%d").date()
        else:
            end_date = today - timedelta(days=1)

        all_rows: list[tuple] = []
        contracts_skipped = 0
        contracts_attempted = 0
        for contract_key, meta in CONTRACT_MAP.items():
            start = _resolve_start(conn, contract_key, fallback_start, force)
            if start is None:
                print(f"  [{contract_key}] up to date (>= {target_ltd}), skip")
                contracts_skipped += 1
                continue
            if start > end_date:
                print(f"  [{contract_key}] start {start} > end {end_date} (no new data), skip")
                contracts_skipped += 1
                continue
            contracts_attempted += 1
            print(f"  [{contract_key}] fetching from {start} to {end_date}" + ("  | FORCE" if force else ""))
            rows = _fetch_in_chunks(start, end_date, meta["taifex_id"], meta["csv_name"], contract_key)
            all_rows.extend(rows)

        if not all_rows:
            print("nothing to insert")
            run_log.finish_run(
                run_id, "success",
                returncode=0,
                rows_inserted=0,
                codes_attempted=contracts_attempted,
                codes_succeeded=contracts_attempted,
                codes_skipped=contracts_skipped,
            )
            return 0

        cur = conn.executemany(
            """INSERT OR REPLACE INTO futures_daily
               (date, contract, institution, long_volume, short_volume, net_volume,
                long_oi, short_oi, net_oi)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            all_rows,
        )
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM futures_daily").fetchone()[0]
        print(f"Inserted/updated: {cur.rowcount}  |  Total rows in DB: {total}")

        run_log.finish_run(
            run_id, "success",
            returncode=0,
            rows_inserted=cur.rowcount,
            codes_attempted=contracts_attempted,
            codes_succeeded=contracts_attempted,
            codes_skipped=contracts_skipped,
        )
        return 0
    except Exception as e:
        run_log.finish_run(run_id, "error", returncode=1, error_msg=str(e))
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
