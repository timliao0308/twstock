"""ETL: 市場寬度 → market_breadth_daily。純從 price_daily 衍生，零 API 成本。

為什麼要這支：既有的大盤訊號（VIX / US10Y / DXY / USDTWD）都是「全球風險 regime」
等級的慢訊號。2026-07 那波 TWII 峰谷 -12.5%（7/17 單日 -6.5%、7/31 單日 +8.0%）
期間 VIX 全程 15.7~20.7、美債匯率全部躺平 —— 那是台股內部的去槓桿事件，不是全球
風險事件，既有儀表板整段顯示 🟢/🟡 沒有任何示警。寬度是唯一在當下就打到極端值的
維度（2026-07-30 pct_above_ma20 = 14.5%、pct_net_new_high = -12.2）。

指標：
  pct_advancing     上漲家數佔比（跟前一個有報價的交易日比）
  pct_above_ma20    站上 20 日均線家數佔比
  pct_above_ma60    站上 60 日均線家數佔比
  pct_net_new_high  (120日新高 − 120日新低) / 有效股數

每個比率配自己的分母（ma20_count / ma60_count / hl120_count），不共用 quote_count：
MA20 / MA60 / 120日高低各自要求不同的歷史長度，共用分母會在歷史起點與新上市股身上
系統性偏低。

scope = stock_universe.category='common'（排除 ETF / REIT / 特別股，跟 signals 一致）。

CLI:
  python -m etl.update_market_breadth                 # 增量（只補 DB 缺的交易日）
  python -m etl.update_market_breadth --force         # 全部重算
  python -m etl.update_market_breadth --since 2025-01-01
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl.cli import parse_bool_flag
from etl.db import connect

MA_SHORT = 20
MA_LONG = 60
HL_WINDOW = 120

# 一檔股票在某日要被計入「當日有報價」需要的最低條件：就是有 close。
# 但寬度要有意義，分母不能太小（早期 price_daily 只有少數 watchlist 股）。
MIN_QUOTE_COUNT = 200


def _parse_since(argv: list[str]) -> str | None:
    for i, a in enumerate(argv):
        if a == "--since" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--since="):
            return a.split("=", 1)[1]
    return None


def compute_breadth(conn, since: str | None = None) -> list[tuple]:
    """回傳 market_breadth_daily 的 row tuples。

    用 pandas 一次把 price_daily pivot 成 date × code 矩陣再向量化算，比逐日
    SQL 快兩個數量級（~660 檔 × ~570 交易日在 1 秒內）。
    """
    import pandas as pd

    # rolling 需要前置歷史：即使只補最近幾天，也要多讀 HL_WINDOW 個交易日暖機。
    sql = """
        SELECT p.date, p.code, p.close
        FROM price_daily p
        JOIN stock_universe u ON u.stock_id = p.code AND u.category = 'common'
        WHERE p.close IS NOT NULL
    """
    df = pd.read_sql(sql, conn)
    if df.empty:
        return []

    wide = df.pivot(index="date", columns="code", values="close").sort_index()

    # 分母太小的日子直接不算（price_daily 早期只有 watchlist 十幾檔，
    # 那時的「寬度」沒有市場代表性，寫進去只會污染實證樣本）。
    wide = wide[wide.notna().sum(axis=1) >= MIN_QUOTE_COUNT]
    if wide.empty:
        return []

    quote = wide.notna()
    quote_count = quote.sum(axis=1)

    # --- 騰落 ---
    # pct_change 的 fill_method=None：停牌／未上市的 NaN 不做前值填補，
    # 否則復牌那天會被算成「平盤」而不是真實漲跌。
    chg = wide.pct_change(fill_method=None)
    adv = (chg > 0).sum(axis=1)
    dec = (chg < 0).sum(axis=1)
    unch = (chg == 0).sum(axis=1)
    ad_total = adv + dec + unch

    # --- 均線位階 ---
    ma20 = wide.rolling(MA_SHORT).mean()
    ma60 = wide.rolling(MA_LONG).mean()
    ma20_valid = ma20.notna() & quote
    ma60_valid = ma60.notna() & quote
    above20 = ((wide > ma20) & ma20_valid).sum(axis=1)
    above60 = ((wide > ma60) & ma60_valid).sum(axis=1)
    ma20_count = ma20_valid.sum(axis=1)
    ma60_count = ma60_valid.sum(axis=1)

    # --- 120 日新高 / 新低 ---
    roll_max = wide.rolling(HL_WINDOW).max()
    roll_min = wide.rolling(HL_WINDOW).min()
    hl_valid = roll_max.notna() & quote
    new_high = ((wide >= roll_max) & hl_valid).sum(axis=1)
    new_low = ((wide <= roll_min) & hl_valid).sum(axis=1)
    hl_count = hl_valid.sum(axis=1)

    def _pct(num, den):
        return (num / den * 100).where(den > 0)

    out = pd.DataFrame({
        "quote_count": quote_count,
        "adv_count": adv,
        "dec_count": dec,
        "unch_count": unch,
        "pct_advancing": _pct(adv, ad_total),
        "ma20_count": ma20_count,
        "above_ma20_count": above20,
        "pct_above_ma20": _pct(above20, ma20_count),
        "ma60_count": ma60_count,
        "above_ma60_count": above60,
        "pct_above_ma60": _pct(above60, ma60_count),
        "hl120_count": hl_count,
        "new_high_count": new_high,
        "new_low_count": new_low,
        "pct_net_new_high": _pct(new_high - new_low, hl_count),
    })

    # 第一個交易日沒有前一日可比 → 騰落全 0，不寫（避免假的 0% 上漲家數）。
    out = out[out["adv_count"] + out["dec_count"] + out["unch_count"] > 0]

    if since:
        out = out[out.index >= since]

    rows: list[tuple] = []
    for d, r in out.iterrows():
        rows.append((
            d,
            int(r.quote_count), int(r.adv_count), int(r.dec_count), int(r.unch_count),
            None if pd.isna(r.pct_advancing) else round(float(r.pct_advancing), 2),
            int(r.ma20_count), int(r.above_ma20_count),
            None if pd.isna(r.pct_above_ma20) else round(float(r.pct_above_ma20), 2),
            int(r.ma60_count), int(r.above_ma60_count),
            None if pd.isna(r.pct_above_ma60) else round(float(r.pct_above_ma60), 2),
            int(r.hl120_count), int(r.new_high_count), int(r.new_low_count),
            None if pd.isna(r.pct_net_new_high) else round(float(r.pct_net_new_high), 2),
        ))
    return rows


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("market_breadth", source="derived")

    force = parse_bool_flag(sys.argv, "--force")
    since = _parse_since(sys.argv)

    conn = connect()
    try:
        # Pre-scan：DB 已算到哪天。非 --force 時只補新交易日。
        last = conn.execute("SELECT MAX(date) FROM market_breadth_daily").fetchone()[0]
        if since is None and not force and last:
            since = last  # 含 last 本身重算一次（當日盤後 price_daily 可能才補齊）

        print(f"computing breadth  (last in DB: {last or 'empty'}"
              + (f", since={since}" if since else ", full rebuild") + ")")

        rows = compute_breadth(conn, since)
        if not rows:
            print("nothing to insert")
            run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0)
            return 0

        cur = conn.executemany(
            """INSERT OR REPLACE INTO market_breadth_daily
               (date, quote_count, adv_count, dec_count, unch_count, pct_advancing,
                ma20_count, above_ma20_count, pct_above_ma20,
                ma60_count, above_ma60_count, pct_above_ma60,
                hl120_count, new_high_count, new_low_count, pct_net_new_high)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM market_breadth_daily").fetchone()[0]
        print(f"Inserted/updated: {cur.rowcount}  |  Total rows: {total}"
              f"  |  range: {rows[0][0]} ~ {rows[-1][0]}")

        run_log.finish_run(
            run_id, "success", returncode=0,
            rows_inserted=cur.rowcount,
            codes_attempted=len(rows), codes_succeeded=len(rows),
        )
        return 0
    except Exception as e:
        run_log.finish_run(run_id, "error", returncode=1, error_msg=str(e))
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
