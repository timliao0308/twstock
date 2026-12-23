"""ETL: ETF 每日持股 (PCF) → etf_holdings + etf_pcf_daily。

Source: 各投信官網（見 `etl/etf_adapters/`）。不吃 FinMind quota。

scope 預設 = **家庭實際持有的 ETF**（`portfolio_holdings` 裡 join `stock_universe`
category != 'common' 的代號）—— 這個功能的用途是「看穿自己的持股」，抓全市場 200+ 檔
ETF 沒有意義且對投信網站不禮貌。`--codes` 可顯式指定。

pre-scan：對每個代號比對 `etf_pcf_daily` 已有的 MAX(date) 與 `price_daily` 最新交易日，
已經抓到當期就跳過（跟 chips/valuation 同 pattern）。`--force` 略過。

注意 PCF 的日期語意：PCF 是「以 nav_date 收盤的部位、供 date 當天申購買回」的籃子，
所以 date 通常等於今天（或下一個交易日），會比 price_daily 的最新交易日**新一天**。
pre-scan 因此用「已有 date > latest_trading_day」當作已最新。

CLI:
  python -m etl.update_etf_holdings                 # 追蹤的 ETF
  python -m etl.update_etf_holdings --codes 00992A,00919
  python -m etl.update_etf_holdings --force
"""
from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl.cli import parse_bool_flag
from etl.db import connect
from etl.etf_adapters import resolve
from etl.etl_calendar import latest_trading_day

THROTTLE_SEC = 1.0   # 對投信網站客氣一點


def _parse_codes(argv: list[str]) -> list[str] | None:
    for i, a in enumerate(argv):
        if a == "--codes" and i + 1 < len(argv):
            return [c.strip() for c in argv[i + 1].split(",") if c.strip()]
        if a.startswith("--codes="):
            return [c.strip() for c in a.split("=", 1)[1].split(",") if c.strip()]
    return None


def load_portfolio_etf_codes(conn) -> list[str]:
    """家庭持股裡屬於 ETF 的代號（含主動型）。"""
    rows = conn.execute(
        """SELECT DISTINCT p.stock_no
           FROM portfolio_holdings p
           JOIN stock_universe u ON u.stock_id = p.stock_no
           WHERE u.category <> 'common'
           ORDER BY p.stock_no"""
    ).fetchall()
    return [r[0] for r in rows]


def _needs_update(conn, code: str, target: str | None) -> bool:
    last = conn.execute(
        "SELECT MAX(date) FROM etf_pcf_daily WHERE etf_code = ?", (code,)
    ).fetchone()[0]
    if not last:
        return True
    if not target:
        return True
    # date 是部位基準日，會等於（或早於）最近交易日 → last < target 才需要更新
    return last < target


def main() -> int:
    from etl import run_log
    run_id = run_log.start_run("etf_holdings", source="fund_houses")

    force = parse_bool_flag(sys.argv, "--force")
    codes = _parse_codes(sys.argv)

    conn = connect()
    attempted = succeeded = skipped = 0
    failed_codes: list[str] = []
    rows_total = 0
    try:
        if codes is None:
            codes = load_portfolio_etf_codes(conn)
            print(f"scope = 追蹤的 ETF {len(codes)} 檔: {', '.join(codes)}")
        else:
            print(f"scope = --codes {len(codes)} 檔")

        if not codes:
            print("沒有要抓的 ETF")
            run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0)
            return 0

        assigned, unsupported = resolve(codes)
        if unsupported:
            # 不是錯誤：其他投信的 adapter 還沒做，算 skipped 讓監控看得到缺口
            print(f"  尚無 adapter（略過 {len(unsupported)} 檔）: {', '.join(unsupported)}")
            skipped += len(unsupported)

        target = latest_trading_day(conn)
        now = datetime.now().isoformat(timespec="seconds")

        for code, adapter in sorted(assigned.items()):
            if not force and not _needs_update(conn, code, target):
                print(f"  [{code}] 已是最新，skip")
                skipped += 1
                continue

            attempted += 1
            try:
                snap = adapter.fetch(code)
            except Exception as e:  # noqa: BLE001
                print(f"  [{code}] ({adapter.name}) ERROR: {e}")
                failed_codes.append(code)
                continue
            finally:
                time.sleep(THROTTLE_SEC)

            if snap is None or not snap.holdings:
                print(f"  [{code}] ({adapter.name}) 無資料")
                failed_codes.append(code)
                continue

            conn.execute(
                """INSERT OR REPLACE INTO etf_pcf_daily
                   (etf_code, date, pcf_date, nav, total_units, stock_count,
                    stock_weight_pct, cash, cash_pct, adapter, fetched_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (snap.etf_code, snap.date, snap.pcf_date, snap.nav, snap.total_units,
                 len(snap.holdings), snap.stock_weight_pct, snap.cash, snap.cash_pct,
                 snap.adapter, now),
            )
            cur = conn.executemany(
                """INSERT OR REPLACE INTO etf_holdings
                   (etf_code, date, stock_no, stock_name, weight, shares)
                   VALUES (?,?,?,?,?,?)""",
                [(snap.etf_code, snap.date, h.stock_no, h.stock_name, h.weight, h.shares)
                 for h in snap.holdings],
            )
            conn.commit()
            rows_total += cur.rowcount
            succeeded += 1
            cash_txt = f"{snap.cash_pct:.1f}%" if snap.cash_pct is not None else "—"
            print(f"  [{code}] ({adapter.name}) {snap.date} "
                  f"{len(snap.holdings)} 檔 / 股票 {snap.stock_weight_pct or 0:.1f}% / 現金 {cash_txt}")

        print(f"完成：成功 {succeeded} / 嘗試 {attempted} / 跳過 {skipped} / 失敗 {len(failed_codes)}"
              f" | 明細列 {rows_total}")
        run_log.finish_run(
            run_id, "success" if not failed_codes else "partial",
            returncode=0,
            rows_inserted=rows_total,
            codes_attempted=attempted,
            codes_succeeded=succeeded,
            codes_skipped=skipped,
            failed_codes=failed_codes,
        )
        return 0
    except Exception as e:
        run_log.finish_run(run_id, "error", returncode=1, error_msg=str(e))
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
