"""TAIFEX 期貨每日行情 ETL → futures_price_daily（近月、日盤收盤/結算/OI）。

URL: https://www.taifex.com.tw/cht/3/futDataDown
回傳: Big5 CSV。欄位（固定順序）:
  交易日期,契約,到期月份(週別),開盤價,最高價,最低價,收盤價,漲跌價,漲跌%,成交量,
  結算價,未沖銷契約數,最後最佳買價,最後最佳賣價,歷史最高價,歷史最低價,
  是否因訊息面暫停交易,交易時段,價差對單式委託成交量

每天每契約有「一般」(日盤) + 「盤後」(夜盤) 兩 session、多個到期月份。我們只取：
  - 交易時段 = 一般（夜盤跨日歸屬易混淆，且 basis 對齊現貨收盤用日盤）
  - 月契約（到期月份為純 6 碼 YYYYMM，排除週選 'W'、價差 '/'）
  - 近月 = 當日成交量最大的月契約（front month 流動性壓倒性，自動處理結算日 roll）

用途：期現價差 basis = close − macro_daily.TWII（同日）；以及期貨自身報酬。
跟 futures_daily（三大法人 OI）並存，grain 不同（這裡是價格、每日一列）。

CLI:
  python -m etl.update_futures_price                      # 增量（pre-scan）
  python -m etl.update_futures_price --lookback-months 15 # backfill 回灌
  python -m etl.update_futures_price --force              # 跳 pre-scan 強抓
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
TAIFEX_URL = "https://www.taifex.com.tw/cht/3/futDataDown"
# 15 天/chunk：futDataDown 對某些 30 天跨期/跨假日窗口會整批回空（實測 2026-02/24~03/25），
# 縮小 chunk 可避開。routine 增量只抓近幾天，不受影響。
MAX_RANGE_DAYS = 15

# 商品代碼（價格 endpoint 用 'TX'，跟法人 endpoint 的 'TXF' 不同）
CONTRACT_MAP = {
    "TX": {"taifex_id": "TX"},
}

# CSV 欄位 index
COL_DATE = 0
COL_CONTRACT = 1
COL_EXPIRY = 2
COL_OPEN = 3
COL_HIGH = 4
COL_LOW = 5
COL_CLOSE = 6
COL_CHANGE_PCT = 8
COL_VOLUME = 9
COL_SETTLE = 10
COL_OI = 11
COL_SESSION = 17


def _fetch_taifex_csv(start: date, end: date, taifex_id: str) -> str:
    params = {
        "down_type": "1",
        "commodity_id": taifex_id,
        "queryStartDate": start.strftime("%Y/%m/%d"),
        "queryEndDate": end.strftime("%Y/%m/%d"),
    }
    url = f"{TAIFEX_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; etl-bot)"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    return raw.decode("big5", errors="replace")


def _num(v: str):
    """'45,211' → 45211.0；'-' / '' → None。"""
    v = (v or "").strip().replace(",", "")
    if not v or v == "-":
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _parse_csv_rows(csv_text: str, contract_key: str) -> list[tuple]:
    """Parse → 每日一列（近月、日盤）DB row tuples。"""
    reader = csv.reader(io.StringIO(csv_text))
    rows = list(reader)
    if not rows:
        return []

    # 先收集每日的合格月契約候選（一般 session、純月契約），再挑近月
    by_date: dict[str, list[list[str]]] = {}
    for row in rows[1:]:
        if not row or len(row) <= COL_SESSION:
            continue
        if row[COL_CONTRACT].strip() != contract_key:
            continue
        if row[COL_SESSION].strip() != "一般":
            continue
        expiry = row[COL_EXPIRY].strip()
        # 月契約：純 6 碼 YYYYMM（排除週選 'W'、價差 '/'）
        if len(expiry) != 6 or not expiry.isdigit():
            continue
        date_iso = row[COL_DATE].strip().replace("/", "-")
        by_date.setdefault(date_iso, []).append(row)

    out: list[tuple] = []
    for date_iso, cands in by_date.items():
        # 近月 = 成交量最大者（front month 流動性壓倒性，自動處理 roll）
        def _vol(r):
            v = _num(r[COL_VOLUME])
            return v if v is not None else -1
        near = max(cands, key=_vol)
        change_pct = (near[COL_CHANGE_PCT] or "").strip().replace("%", "").replace(",", "")
        try:
            change_pct_val = float(change_pct) if change_pct and change_pct != "-" else None
        except ValueError:
            change_pct_val = None
        vol = _num(near[COL_VOLUME])
        oi = _num(near[COL_OI])
        out.append((
            date_iso,
            contract_key,
            near[COL_EXPIRY].strip(),
            _num(near[COL_OPEN]),
            _num(near[COL_HIGH]),
            _num(near[COL_LOW]),
            _num(near[COL_CLOSE]),
            _num(near[COL_SETTLE]),
            change_pct_val,
            int(vol) if vol is not None else None,
            int(oi) if oi is not None else None,
        ))
    return out


def _fetch_in_chunks(start: date, end: date, taifex_id: str, contract_key: str) -> list[tuple]:
    all_rows: list[tuple] = []
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=MAX_RANGE_DAYS - 1), end)
        try:
            csv_text = _fetch_taifex_csv(chunk_start, chunk_end, taifex_id)
            rows = _parse_csv_rows(csv_text, contract_key)
            all_rows.extend(rows)
            print(f"  [{contract_key}] {chunk_start} ~ {chunk_end} → {len(rows)} rows")
        except Exception as e:
            print(f"  [{contract_key}] {chunk_start} ~ {chunk_end} ERROR: {e}", file=sys.stderr)
        chunk_start = chunk_end + timedelta(days=1)
        time.sleep(1)
    return all_rows


def _resolve_start(conn, contract_key: str, fallback: date, force: bool) -> date | None:
    target = latest_trading_day(conn)
    if not target:
        return fallback
    if force:
        return fallback
    last = conn.execute(
        "SELECT MAX(date) FROM futures_price_daily WHERE contract = ?", (contract_key,)
    ).fetchone()[0]
    if last and last >= target:
        return None
    if last:
        return datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)
    return fallback


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("futures_price", source="taifex")

    lookback_months = parse_int_arg(sys.argv, "--lookback-months", DEFAULT_LOOKBACK_MONTHS)
    force = parse_bool_flag(sys.argv, "--force")
    today = date.today()
    y, m = today.year, today.month
    for _ in range(lookback_months):
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    fallback_start = date(y, m, 1)

    conn = connect()
    try:
        target_ltd = latest_trading_day(conn)
        end_date = (
            datetime.strptime(target_ltd, "%Y-%m-%d").date()
            if target_ltd else today - timedelta(days=1)
        )

        all_rows: list[tuple] = []
        attempted = skipped = 0
        for contract_key, meta in CONTRACT_MAP.items():
            start = _resolve_start(conn, contract_key, fallback_start, force)
            if start is None:
                print(f"  [{contract_key}] up to date (>= {target_ltd}), skip")
                skipped += 1
                continue
            if start > end_date:
                print(f"  [{contract_key}] start {start} > end {end_date}, skip")
                skipped += 1
                continue
            attempted += 1
            print(f"  [{contract_key}] fetching {start} → {end_date}" + ("  | FORCE" if force else ""))
            all_rows.extend(_fetch_in_chunks(start, end_date, meta["taifex_id"], contract_key))

        if not all_rows:
            print("nothing to insert")
            run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0,
                               codes_attempted=attempted, codes_succeeded=attempted,
                               codes_skipped=skipped)
            return 0

        cur = conn.executemany(
            """INSERT OR REPLACE INTO futures_price_daily
               (date, contract, expiry_month, open, high, low, close, settle,
                change_pct, volume, oi)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            all_rows,
        )
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM futures_price_daily").fetchone()[0]
        print(f"Inserted/updated: {cur.rowcount}  |  Total rows: {total}")
        run_log.finish_run(run_id, "success", returncode=0, rows_inserted=cur.rowcount,
                           codes_attempted=attempted, codes_succeeded=attempted,
                           codes_skipped=skipped)
        return 0
    except Exception as e:
        run_log.finish_run(run_id, "error", returncode=1, error_msg=str(e))
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
