"""ETL: 大盤情緒 Tier 2 → option_pc_ratio_daily + market_turnover_daily。

兩個來源都免費、都不吃 FinMind quota：

    選擇權 Put/Call  TAIFEX  POST /cht/3/pcRatio       回 HTML 表格（不是 CSV）
    大盤成交統計     TWSE    GET  /rwd/zh/afterTrading/FMTQIK  回 JSON，一次整個月

為什麼要這兩個（見 開發筆記「大盤 regime 訊號」）：既有的寬度 / 融資 / 期貨都在講
同一件事的不同面向，但 (a) 台股自己的恐慌情緒只有選擇權市場報得出來，美股 VIX 對
2026-07 那波完全沒反應；(b) 爆量下跌 vs 縮量下跌意義相反，先前只有個股 volume，
大盤層分不出來。

**臺指選擇權波動率指數（TAIWAN VIX）沒做**：TAIFEX 的歷史資料要跟 edatashop 付費買，
免費只有當月分鐘檔（`/cht/7/vixMinNew`），做不出可回測的日序列。Put/Call 是免費且
能長期回溯的替代品。

CLI:
  python -m etl.update_market_sentiment                  # 增量
  python -m etl.update_market_sentiment --backfill       # 回溯 BACKFILL_MONTHS
  python -m etl.update_market_sentiment --force
"""
from __future__ import annotations

import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl.cli import parse_bool_flag, parse_int_arg
from etl.db import connect
from etl.etl_calendar import latest_trading_day

PC_URL = "https://www.taifex.com.tw/cht/3/pcRatio"
TURNOVER_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; etl-bot)"}
TIMEOUT = 30
BACKFILL_MONTHS = 36          # 3 年，跟 analyze_market_regime 的樣本需求對齊
# TAIFEX pcRatio 的查詢區間上限在 31 天以下：實測 20 天回 14 筆、31/45/60/90 天一律
# 回 0 筆（HTML 縮成 83KB 的錯誤頁，不是 4xx，所以不會 raise —— 只會靜靜少資料）。
# 跟 update_futures_price 的 MAX_RANGE_DAYS 是同一類坑。設 20 留安全邊際。
PC_MAX_RANGE_DAYS = 20
THROTTLE_SEC = 1.0


def _int(v: str) -> int | None:
    v = (v or "").replace(",", "").strip()
    if not v or v in ("-", "--"):
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def _float(v: str) -> float | None:
    v = (v or "").replace(",", "").strip()
    if not v or v in ("-", "--"):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _roc_to_iso(s: str) -> str | None:
    """'115/08/03' → '2026-08-03'；也接受西元 '2026/8/3'。"""
    m = re.match(r"^(\d{2,4})/(\d{1,2})/(\d{1,2})$", (s or "").strip())
    if not m:
        return None
    y = int(m.group(1))
    if y < 1911:          # 民國年
        y += 1911
    return f"{y:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


# --------------------------------------------------------------------------
# TAIFEX Put/Call ratio
# --------------------------------------------------------------------------
def fetch_pc_ratio(start: date, end: date) -> list[tuple]:
    """回 option_pc_ratio_daily 的 row tuples。TAIFEX 回的是 HTML 表格不是 CSV。"""
    r = requests.post(
        PC_URL,
        data={
            "queryStartDate": start.strftime("%Y/%m/%d"),
            "queryEndDate": end.strftime("%Y/%m/%d"),
            "queryType": "1",
        },
        headers={**HEADERS, "Referer": PC_URL,
                 "Content-Type": "application/x-www-form-urlencoded"},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    r.encoding = "utf-8"

    rows: list[tuple] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.S):
        cells = [
            re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", c))
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)
        ]
        cells = [c for c in cells if c]
        if len(cells) < 7:
            continue
        d = _roc_to_iso(cells[0])
        if not d:
            continue                     # 表頭那列
        rows.append((
            d,
            _int(cells[1]), _int(cells[2]), _float(cells[3]),
            _int(cells[4]), _int(cells[5]), _float(cells[6]),
        ))
    return rows


# --------------------------------------------------------------------------
# TWSE 大盤成交統計
# --------------------------------------------------------------------------
def fetch_turnover(month_start: date) -> list[tuple]:
    """TWSE FMTQIK 一次回整個月。month_start 只用到年月。"""
    r = requests.get(
        TURNOVER_URL,
        params={"date": month_start.strftime("%Y%m01"), "response": "json"},
        headers=HEADERS,
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    j = r.json()
    if j.get("stat") != "OK":
        return []
    rows: list[tuple] = []
    for c in j.get("data") or []:
        if len(c) < 6:
            continue
        d = _roc_to_iso(c[0])
        if not d:
            continue
        rows.append((d, _int(c[2]), _int(c[1]), _int(c[3]), _float(c[4]), _float(c[5])))
    return rows


def _month_starts(since: date, until: date) -> list[date]:
    out, y, m = [], since.year, since.month
    while (y, m) <= (until.year, until.month):
        out.append(date(y, m, 1))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("market_sentiment", source="taifex_twse")

    backfill = parse_bool_flag(sys.argv, "--backfill")
    force = parse_bool_flag(sys.argv, "--force")
    months = parse_int_arg(sys.argv, "--months", BACKFILL_MONTHS)

    conn = connect()
    inserted = 0
    try:
        target = latest_trading_day(conn)
        today = date.today()

        def _start_for(table: str, default_days: int) -> date | None:
            last = conn.execute(f"SELECT MAX(date) FROM {table}").fetchone()[0]
            if backfill:
                y, m = today.year, today.month
                for _ in range(months):
                    m -= 1
                    if m == 0:
                        y, m = y - 1, 12
                return date(y, m, 1)
            if force or not last:
                return today - timedelta(days=default_days)
            if target and last >= target:
                return None                      # 已最新
            return datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)

        # --- Put/Call ---
        pc_start = _start_for("option_pc_ratio_daily", 30)
        if pc_start is None:
            print("  [put/call] 已最新，skip")
        else:
            print(f"  [put/call] {pc_start} ~ {today}")
            cur_start = pc_start
            all_rows: list[tuple] = []
            while cur_start <= today:
                cur_end = min(cur_start + timedelta(days=PC_MAX_RANGE_DAYS - 1), today)
                try:
                    got = fetch_pc_ratio(cur_start, cur_end)
                    all_rows.extend(got)
                    print(f"    {cur_start} ~ {cur_end} → {len(got)} 筆")
                except Exception as e:
                    print(f"    {cur_start} ~ {cur_end} ERROR: {e}", file=sys.stderr)
                cur_start = cur_end + timedelta(days=1)
                time.sleep(THROTTLE_SEC)
            if all_rows:
                c = conn.executemany(
                    """INSERT OR REPLACE INTO option_pc_ratio_daily
                       (date, put_volume, call_volume, pc_volume_ratio,
                        put_oi, call_oi, pc_oi_ratio) VALUES (?,?,?,?,?,?,?)""",
                    all_rows,
                )
                conn.commit()
                inserted += c.rowcount

        # --- 大盤成交值 ---
        tv_start = _start_for("market_turnover_daily", 40)
        if tv_start is None:
            print("  [turnover] 已最新，skip")
        else:
            print(f"  [turnover] {tv_start} ~ {today}")
            all_rows = []
            for ms in _month_starts(tv_start, today):
                try:
                    got = fetch_turnover(ms)
                    all_rows.extend(got)
                    print(f"    {ms:%Y-%m} → {len(got)} 筆")
                except Exception as e:
                    print(f"    {ms:%Y-%m} ERROR: {e}", file=sys.stderr)
                time.sleep(THROTTLE_SEC)
            if all_rows:
                c = conn.executemany(
                    """INSERT OR REPLACE INTO market_turnover_daily
                       (date, turnover, volume_shares, trades, taiex_close, taiex_change)
                       VALUES (?,?,?,?,?,?)""",
                    all_rows,
                )
                conn.commit()
                inserted += c.rowcount

        pc_n = conn.execute("SELECT COUNT(*) FROM option_pc_ratio_daily").fetchone()[0]
        tv_n = conn.execute("SELECT COUNT(*) FROM market_turnover_daily").fetchone()[0]
        print(f"完成：本次寫入 {inserted} 列 | put/call 共 {pc_n} 天、turnover 共 {tv_n} 天")
        run_log.finish_run(run_id, "success", returncode=0, rows_inserted=inserted)
        return 0
    except Exception as e:
        run_log.finish_run(run_id, "error", returncode=1, error_msg=str(e))
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
