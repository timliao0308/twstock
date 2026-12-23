"""Refresh stock_universe with the full TW listed/OTC market.

One FinMind call (taiwan_stock_info) → ~3000 rows including emerging.
We filter out emerging, dedupe (keep latest record per stock_id) and
flag ETFs. Re-running fully replaces the table.

Run: python -m etl.init.universe
"""
from __future__ import annotations

import sys
from datetime import date


from etl import finmind_throttle
from etl.db import connect
from etl.industry_norm import normalize as normalize_industry


ETF_KEYWORDS = ("ETF", "ETN", "指數")
REIT_INDUSTRY = "受益證券"
# FinMind 的 industry_category 對這兩類給的是固定字串，代號本身看不出來
# （台灣存託憑證有 4 碼的 9151 旺旺、也有 6 碼的 910322 康師傅-DR）
DR_INDUSTRY = "存託憑證"
WARRANT_INDUSTRY = "所有證券"      # 權證，例：710560 宏捷科元大9B購02
INDEX_INDUSTRY = "大盤"            # 指數本身，例：TPEx 櫃買指數（代號不是數字）
MIN_EXPECTED_ROWS = 1500  # safety check; market has ~2200+ non-emerging stocks


def classify(stock_id: str, industry: str | None) -> str:
    """Return one of: 'common' | 'etf' | 'reit' | 'preferred' | 'dr' | 'warrant' | 'index'.

    `category='common'` 是全站的選股 universe（picks / peer group / tag 打標
    都以它為界），所以「不是普通股的東西」一律要在這裡被擋下來。2026-09 補了
    dr / warrant 兩類：先前 36 檔存託憑證 + 34 檔權證被歸成 common，結果
    (a) 被送去 LLM 打標，產出「聯環(中國藥廠 DR) = 證券」這種垃圾分類，
    (b) 進了同業估值分群的母體，
    (c) 塞滿 /tag-review 的待審清單（308 筆裡有 71 筆根本不是股票）。

    2026-09 又補了 index：`TPEx 櫃買指數`（industry='大盤'）躲過上面每一條 ——
    它沒有 ETF 關鍵字、代號 "TPEx" 的第 5 碼之後是空字串所以測不到英文字母 ——
    於是被歸成 common 並被打標成「金控與大型銀行」(confidence 0.1)。
    判準用兩條互補的：industry='大盤'，以及**前 4 碼不是數字**（上市櫃普通股
    一律是 4 位數字起頭，這條同時擋掉未來其他非個股列）。
    """
    if industry and any(k in industry for k in ETF_KEYWORDS):
        return "etf"
    if industry == REIT_INDUSTRY:
        return "reit"
    if industry == DR_INDUSTRY:
        return "dr"
    if industry == WARRANT_INDUSTRY:
        return "warrant"
    if industry == INDEX_INDUSTRY or not stock_id[:4].isdigit():
        return "index"
    # 代號含英文字母 = 特別股（1101B）或特殊股別（2887Z1，字母不在最後一碼，
    # 舊的 stock_id[-1].isalpha() 會漏掉）。前 4 碼是數字本體，只看之後的部分。
    if stock_id and any(ch.isalpha() for ch in stock_id[4:]):
        return "preferred"
    return "common"


def fetch() -> list[tuple[str, str, str, str | None, str, str]]:
    dl = finmind_throttle.make_loader()
    df = finmind_throttle.fetch(dl.taiwan_stock_info)
    df = df[df["type"].isin(["twse", "tpex"])]
    # Keep the latest record per stock_id (FinMind returns historical change rows).
    df = df.sort_values("date").drop_duplicates("stock_id", keep="last")

    today = date.today().isoformat()
    rows = []
    for _, r in df.iterrows():
        sid = str(r["stock_id"])
        raw_industry = str(r["industry_category"]) if r["industry_category"] else None
        industry = normalize_industry(raw_industry)
        rows.append(
            (
                sid,
                str(r["stock_name"]),
                str(r["type"]),
                industry,
                # classify() looks at substrings (ETF / REIT) — feed it the raw
                # name so future FinMind categories work; aliasing only affects
                # the column we store for display / peer comparison.
                classify(sid, raw_industry),
                today,
            )
        )
    return rows


def main() -> int:
    from etl import run_log, finmind_throttle
    run_id = run_log.start_run("universe", source="finmind")

    rows_count = 0
    try:
        print("Fetching taiwan_stock_info from FinMind ...")
        rows = fetch()
        rows_count = len(rows)
        if rows_count < MIN_EXPECTED_ROWS:
            msg = f"only {rows_count} rows, expected >= {MIN_EXPECTED_ROWS}"
            print(f"ABORT: {msg}")
            run_log.finish_run(
                run_id, "error",
                returncode=1,
                rows_inserted=0,
                error_msg=msg,
                finmind_calls=finmind_throttle.session_calls(),
                finmind_waits=finmind_throttle.session_wait_sec(),
            )
            return 1

        conn = connect()
        try:
            conn.execute("DELETE FROM stock_universe")
            conn.executemany(
                "INSERT INTO stock_universe "
                "(stock_id, stock_name, market, industry, category, snapshot_date) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()

            total = conn.execute("SELECT COUNT(*) FROM stock_universe").fetchone()[0]
            breakdown = conn.execute(
                "SELECT market, category, COUNT(*) FROM stock_universe "
                "GROUP BY market, category ORDER BY market, category"
            ).fetchall()
            common = conn.execute(
                "SELECT COUNT(*) FROM stock_universe WHERE category='common'"
            ).fetchone()[0]

            print("-" * 60)
            print(f"stock_universe refreshed: {total} rows")
            for mk, cat, n in breakdown:
                print(f"  {mk:<5} {cat:<10} {n}")
            print(f"target universe (category='common'): {common}")
        finally:
            conn.close()

        run_log.finish_run(
            run_id, "success",
            returncode=0,
            rows_inserted=rows_count,
            finmind_calls=finmind_throttle.session_calls(),
            finmind_waits=finmind_throttle.session_wait_sec(),
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error",
            returncode=1,
            error_msg=str(e),
            rows_inserted=rows_count,
            finmind_calls=finmind_throttle.session_calls(),
            finmind_waits=finmind_throttle.session_wait_sec(),
        )
        raise


if __name__ == "__main__":
    sys.exit(main())
