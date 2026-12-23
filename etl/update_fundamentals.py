from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from FinMind.data import DataLoader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl import finmind_throttle
from etl.cli import parse_bool_flag, parse_int_arg, resolve_codes
from etl.db import INCOME_ANCHOR_METRICS, INCOME_ANCHOR_SQL, connect
from etl.etl_calendar import (
    expected_latest_quarter_end,
    expected_latest_revenue_yyyymm,
    previous_month_yyyymm,
    previous_quarter_end,
)

DEFAULT_REVENUE_LOOKBACK_YEARS = 3       # 月營收回溯
DEFAULT_FINANCIALS_LOOKBACK_YEARS = 3    # 季財報回溯

# FinMind: 不帶 token 也能用，註冊免費帳號可拉高頻率上限
# make_loader 收斂到 etl/finmind_throttle.py（2026-09 多帳號 token pool）——
# 各模組自建 DataLoader 會讓所有呼叫壓在同一把 token 上，pool 形同虛設。
make_loader = finmind_throttle.make_loader


def update_stock_info(conn, dl: DataLoader, codes: list[str]) -> int:
    df = finmind_throttle.fetch(dl.taiwan_stock_info)
    df = df[df["stock_id"].isin(codes)]
    # FinMind 對同一檔可能回多筆 industry 變更紀錄（公司產業重分類過）。
    # 排序後 keep='last' 才會抓到目前最新的分類；keep='first' 會留住舊
    # 分類（曾踩過：3231 緯創新分類是『電腦及週邊設備業』，舊的『電子工業』
    # 卻被 first 邏輯保留下來，跟 stock_universe 不一致）。
    df = df.sort_values("date").drop_duplicates(subset=["stock_id"], keep="last")
    from etl.industry_norm import normalize as normalize_industry
    rows = [
        (
            r["stock_id"],
            r["stock_name"],
            normalize_industry(r["industry_category"]),
            r["type"],
            date.today().isoformat(),
        )
        for _, r in df.iterrows()
    ]
    cur = conn.executemany(
        """
        INSERT INTO stock_info (code, name, industry, market, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(code) DO UPDATE SET
            name=excluded.name,
            industry=excluded.industry,
            market=excluded.market,
            updated_at=excluded.updated_at
        """,
        rows,
    )
    conn.commit()
    return cur.rowcount


def update_revenue(conn, dl: DataLoader, code: str, lookback_years: int) -> int:
    today = date.today()
    start = today.replace(year=today.year - lookback_years, month=1, day=1)
    df = finmind_throttle.fetch(
        dl.taiwan_stock_month_revenue, stock_id=code, start_date=start.isoformat()
    )
    if df is None or df.empty:
        return 0
    rows = [
        (
            code,
            int(r["revenue_year"]),
            int(r["revenue_month"]),
            float(r["revenue"]),
            r["date"],
        )
        for _, r in df.iterrows()
    ]
    cur = conn.executemany(
        """
        INSERT OR REPLACE INTO revenue_monthly
            (code, year, month, revenue, announce_date)
        VALUES (?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    return cur.rowcount


BALANCE_SHEET_KEYS = {
    "TotalAssets",
    "Liabilities",
    "Equity",
    "CurrentAssets",
    "CurrentLiabilities",
}

CASH_FLOW_KEYS = {
    "CashFlowsFromOperatingActivities",
    "CashProvidedByInvestingActivities",
    "PropertyAndPlantAndEquipment",
}


def _upsert_financials(conn, code: str, df) -> int:
    rows = [
        (code, r["date"], r["type"], float(r["value"]))
        for _, r in df.iterrows()
    ]
    if not rows:
        return 0
    cur = conn.executemany(
        """
        INSERT OR REPLACE INTO financials_quarterly
            (code, quarter_end, metric, value)
        VALUES (?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    return cur.rowcount


def fetch_financials_df(dl: DataLoader, code: str, lookback_years: int):
    """抓損益表 raw df（1 FinMind call），不落地。quarterly-only 拿來當探測 probe。"""
    today = date.today()
    start = today.replace(year=today.year - lookback_years, month=1, day=1)
    return finmind_throttle.fetch(
        dl.taiwan_stock_financial_statement,
        stock_id=code,
        start_date=start.isoformat(),
    )


def update_financials(conn, dl: DataLoader, code: str, lookback_years: int) -> int:
    df = fetch_financials_df(dl, code, lookback_years)
    if df is None or df.empty:
        return 0
    return _upsert_financials(conn, code, df)


def update_balance_sheet(conn, dl: DataLoader, code: str, lookback_years: int) -> int:
    today = date.today()
    start = today.replace(year=today.year - lookback_years, month=1, day=1)
    df = finmind_throttle.fetch(
        dl.taiwan_stock_balance_sheet, stock_id=code, start_date=start.isoformat()
    )
    if df is None or df.empty:
        return 0
    df = df[df["type"].isin(BALANCE_SHEET_KEYS)]
    return _upsert_financials(conn, code, df)


def update_cash_flow(conn, dl: DataLoader, code: str, lookback_years: int) -> int:
    today = date.today()
    start = today.replace(year=today.year - lookback_years, month=1, day=1)
    df = finmind_throttle.fetch(
        dl.taiwan_stock_cash_flows_statement, stock_id=code, start_date=start.isoformat()
    )
    if df is None or df.empty:
        return 0
    df = df[df["type"].isin(CASH_FLOW_KEYS)]
    return _upsert_financials(conn, code, df)


def parse_codes_arg(argv: list[str]) -> list[str] | None:
    for i, a in enumerate(argv):
        if a == "--codes" and i + 1 < len(argv):
            return [c.strip() for c in argv[i + 1].split(",") if c.strip()]
        if a.startswith("--codes="):
            return [c.strip() for c in a.split("=", 1)[1].split(",") if c.strip()]
    return None


def _resolve_work_list(
    conn,
    codes: list[str],
    target_qe: str,
    target_rev_yyyymm: int,
    force: bool,
) -> list[str]:
    """Pre-scan: 三個 table 任一過期就把 code 納入 work list。

    Design A（user 拍板）：粒度 = 一檔 stock。任一 table 缺最新資料就重抓全部 4 個
    sub-fetch（revenue + financials + balance + cashflow）。粒度更細的設計（per-table
    independent pre-scan）省更多 quota 但 over-engineering — fundamentals 每週只跑
    2 次，少量冗餘可接受。
    """
    if not codes:
        return []
    placeholders = ",".join("?" * len(codes))

    rev_latest = dict(conn.execute(
        f"SELECT code, MAX(year * 100 + month) FROM revenue_monthly "
        f"WHERE code IN ({placeholders}) GROUP BY code",
        codes,
    ).fetchall())
    fin_latest = dict(conn.execute(
        f"SELECT code, MAX(quarter_end) FROM financials_quarterly "
        f"WHERE code IN ({placeholders}) AND metric IN {INCOME_ANCHOR_SQL} GROUP BY code",
        codes,
    ).fetchall())
    info_have = {
        r[0] for r in conn.execute(
            f"SELECT code FROM stock_info WHERE code IN ({placeholders})",
            codes,
        ).fetchall()
    }

    work: list[str] = []
    for code in codes:
        if force:
            work.append(code)
            continue
        rev_ok = (rev_latest.get(code) or 0) >= target_rev_yyyymm
        fin_ok = (fin_latest.get(code) or "") >= target_qe
        info_ok = code in info_have
        if not (rev_ok and fin_ok and info_ok):
            work.append(code)
    return work


def _resolve_revenue_only_work(
    conn, codes: list[str], target_rev_yyyymm: int, force: bool
) -> list[str]:
    """revenue-only pass 的 pre-scan：只看 revenue_monthly 是否到 target（上個月），
    不看財報三表 / stock_info（那些維持 expected-target 的全量班節奏）。"""
    if not codes:
        return []
    if force:
        return list(codes)
    placeholders = ",".join("?" * len(codes))
    rev_latest = dict(conn.execute(
        f"SELECT code, MAX(year * 100 + month) FROM revenue_monthly "
        f"WHERE code IN ({placeholders}) GROUP BY code",
        codes,
    ).fetchall())
    return [c for c in codes if (rev_latest.get(c) or 0) < target_rev_yyyymm]


def _resolve_quarterly_only_work(
    conn, codes: list[str], target_qe: str, force: bool
) -> list[str]:
    """quarterly-only pass 的 pre-scan：只看 financials_quarterly 是否到 target
    （最近已結束的季末），不看月營收 / stock_info。「到了」= 該季有損益表錨點
    （稅後淨利），不是有任一列 —— 見 `etl.db.INCOME_ANCHOR_METRICS`。"""
    if not codes:
        return []
    if force:
        return list(codes)
    placeholders = ",".join("?" * len(codes))
    fin_latest = dict(conn.execute(
        f"SELECT code, MAX(quarter_end) FROM financials_quarterly "
        f"WHERE code IN ({placeholders}) AND metric IN {INCOME_ANCHOR_SQL} GROUP BY code",
        codes,
    ).fetchall())
    return [c for c in codes if (fin_latest.get(c) or "") < target_qe]


def main() -> int:
    from etl import run_log

    # --revenue-only：early-bird 輕量 pass。只抓月營收（1 call/檔，不動財報三表 /
    # stock_info），target = 上個月「從每月 1 號起」（不等 10 號）。早公佈的公司公佈
    # 隔天就入庫；還沒公佈的每天白打 1 call，全到齊後 pre-scan 歸零秒退（自熄滅）。
    # 排程掛在 morning sync（09:30 每日）。
    revenue_only = parse_bool_flag(sys.argv, "--revenue-only")
    # --quarterly-only：季報 early-bird。target = 最近已結束的季末「從季後第一天起」
    # （不等法定截止 8/14 等 + 7 天 buffer）。每檔先 1 call 探測損益表，target 季
    # 已入庫 FinMind 才追加抓資產負債表 + 現金流量表（+2 call）；還沒公佈的每天白打
    # 1 call，全到齊自熄滅。排程掛在 daily evening ETL（snapshot_picks 之前）。
    quarterly_only = parse_bool_flag(sys.argv, "--quarterly-only")
    if revenue_only and quarterly_only:
        print("--revenue-only and --quarterly-only are mutually exclusive")
        return 1
    job_name = (
        "revenue_only" if revenue_only
        else "quarterly_only" if quarterly_only
        else "fundamentals"
    )
    run_id = run_log.start_run(job_name, source="finmind")

    rev_years = parse_int_arg(sys.argv, "--revenue-lookback-years", DEFAULT_REVENUE_LOOKBACK_YEARS)
    fin_years = parse_int_arg(sys.argv, "--financials-lookback-years", DEFAULT_FINANCIALS_LOOKBACK_YEARS)
    force = parse_bool_flag(sys.argv, "--force")
    codes = resolve_codes(sys.argv, parse_codes_arg)
    if not codes:
        print("no codes to update (watchlist empty / --codes blank / universe empty)")
        run_log.finish_run(run_id, "error", returncode=1, error_msg="no codes")
        return 1

    today = date.today()
    target_qe = previous_quarter_end(today) if quarterly_only else expected_latest_quarter_end(today)
    if revenue_only:
        target_y, target_m = previous_month_yyyymm(today)
    else:
        target_y, target_m = expected_latest_revenue_yyyymm(today)
    target_rev_yyyymm = target_y * 100 + target_m

    conn = connect()
    if revenue_only:
        work = _resolve_revenue_only_work(conn, codes, target_rev_yyyymm, force)
    elif quarterly_only:
        work = _resolve_quarterly_only_work(conn, codes, target_qe, force)
    else:
        work = _resolve_work_list(conn, codes, target_qe, target_rev_yyyymm, force)
    skipped = len(codes) - len(work)

    auth = finmind_throttle.auth_label()
    print(
        f"FinMind mode: {auth}  |  scope={len(codes)}  need update={len(work)}  "
        f"skipped={skipped}  |  target qe={target_qe}  target rev={target_y}-{target_m:02d}"
        + ("  |  REVENUE-ONLY" if revenue_only else "")
        + ("  |  QUARTERLY-ONLY" if quarterly_only else "")
        + ("  |  FORCE" if force else "")
    )

    # 全 skip 的快樂路徑（週四跑時若週一已 cover、或 quarter 還沒到 deadline）
    if not work:
        print(
            f"All {len(codes)} codes already up-to-date "
            f"(qe>={target_qe}, rev>={target_y}-{target_m:02d}). Skipping FinMind."
        )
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

    print(
        f"  revenue lookback={rev_years}y  financials lookback={fin_years}y"
    )
    print("-" * 80)

    dl = make_loader()
    failed_codes: list[str] = []
    succeeded = 0
    rows_inserted_total = 0

    try:
        if not (revenue_only or quarterly_only):
            # stock_info 一個 FinMind call 抓全 universe → 直接傳 work，filter 在內部完成
            info_n = update_stock_info(conn, dl, work)
            print(f"stock_info: upserted {info_n} rows")
            rows_inserted_total += info_n

        for i, code in enumerate(work, 1):
            try:
                if quarterly_only:
                    # 探測 1 call：損益表有 target 季才落地 + 追加 bs/cf（+2 call）。
                    # 還沒公佈的不寫 DB（歷史季已在庫），明天再問。
                    df = fetch_financials_df(dl, code, fin_years)
                    # 以損益表錨點判斷，不看任一列：FinMind 會先上部分欄位（只有 EPS），
                    # 那時落地等於寫入殘缺季、還多花 2 call 抓 bs/cf。
                    anchor_dates = (
                        [] if df is None or df.empty
                        else df.loc[df["type"].isin(INCOME_ANCHOR_METRICS), "date"].astype(str).tolist()
                    )
                    published = bool(anchor_dates) and max(anchor_dates) >= target_qe
                    if not published:
                        succeeded += 1
                        print(f"[{i}/{len(work)}] {code:<6} not published yet")
                        continue
                    n_fin = _upsert_financials(conn, code, df)
                    n_bs = update_balance_sheet(conn, dl, code, fin_years)
                    n_cf = update_cash_flow(conn, dl, code, fin_years)
                    rows_inserted_total += n_fin + n_bs + n_cf
                    succeeded += 1
                    print(
                        f"[{i}/{len(work)}] {code:<6} PUBLISHED  fin +{n_fin:>4}  bs +{n_bs:>3}  cf +{n_cf:>3}"
                    )
                    continue
                n_rev = update_revenue(conn, dl, code, rev_years)
                if revenue_only:
                    # 1 call/檔。還沒公佈的回 0 新列（明天再問）；公佈了就入庫。
                    rows_inserted_total += n_rev
                    succeeded += 1
                    print(f"[{i}/{len(work)}] {code:<6} revenue +{n_rev:>3}")
                    continue
                n_fin = update_financials(conn, dl, code, fin_years)
                n_bs = update_balance_sheet(conn, dl, code, fin_years)
                n_cf = update_cash_flow(conn, dl, code, fin_years)
                rows_inserted_total += n_rev + n_fin + n_bs + n_cf
                succeeded += 1
                print(
                    f"[{i}/{len(work)}] {code:<6} revenue +{n_rev:>3}  fin +{n_fin:>4}  bs +{n_bs:>3}  cf +{n_cf:>3}"
                )
            except Exception as e:
                failed_codes.append(code)
                print(f"[{i}/{len(work)}] {code:<6} ERROR: {e}")

        print("-" * 80)
        rev_total = conn.execute("SELECT COUNT(*) FROM revenue_monthly").fetchone()[0]
        fin_total = conn.execute("SELECT COUNT(*) FROM financials_quarterly").fetchone()[0]
        print(
            f"Total: revenue={rev_total}  financials={fin_total}  |  "
            f"attempted={len(work)} succeeded={succeeded} skipped={skipped}"
        )
        run_log.finish_run(
            run_id,
            # 2026-08：原本無條件 "success"（同批修正，見 update_prices）
            "success" if not failed_codes else "partial",
            returncode=0,
            error_msg=(None if not failed_codes
                       else f"{len(failed_codes)}/{len(work)} codes failed"),
            rows_inserted=rows_inserted_total,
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
            rows_inserted=rows_inserted_total,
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
