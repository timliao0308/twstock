"""持股同步 ETL — 從 ExpenseTracker 的 expense.db 把 使用者的當前持股拉進本專案。

來源（另一個記帳專案的 SQLite DB）：
  - `holding_snapshots`：每日集保庫存快照（as_of / stock_no / name / shares / close_price /
    market_value / currency / source）。我們只取「最新 as_of」那批 = 當前持股。
  - `stock_cost_basis`：每檔成交均價（stock_no / avg_cost），LEFT JOIN 補成本（缺則 NULL）。

寫入本專案 `portfolio_holdings`（schema 在 etl/db.py）：整批 replace（DELETE 全表 + INSERT），
所以「已賣出、最新快照已不含」的標的會自動消失。純讀外部 DB + 寫本地，不打任何 API、無 quota。

掛在 `scripts/run_morning_sync.sh`（notify_line 之前）。ExpenseTracker DB 不存在時安靜跳過
（return 0），避免污染 morning sync 狀態 —— 比照 notify_line 的「缺憑證就 skip」慣例。

CLI:
  python -m etl.sync_portfolio                 # 同步
  python -m etl.sync_portfolio --dry-run       # 只印最新快照，不寫入
  python -m etl.sync_portfolio --db /path/to/expense.db   # 覆寫來源 DB 路徑
"""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from etl import db, run_log

DEFAULT_SOURCE_DB = Path.home() / "ServiceData" / "ExpenseTracker" / "expense.db"
# ExpenseTracker 的 holding_snapshots 2026-06 起加 owner 欄（self=本人 / spouse=配偶）。
# 持股頁依 owner 分區塊（self=本人 / spouse=配偶）。預設同步兩人；--owner / $PORTFOLIO_OWNER 限定單一。
DEFAULT_OWNER = "self"
DEFAULT_OWNERS = ("self", "spouse")


def _resolve_source_db(argv: list[str]) -> Path:
    """來源 DB 路徑：--db 旗標 > $EXPENSETRACKER_DB > 預設路徑。"""
    if "--db" in argv:
        i = argv.index("--db")
        if i + 1 < len(argv):
            return Path(argv[i + 1]).expanduser()
    env = os.environ.get("EXPENSETRACKER_DB")
    if env:
        return Path(env).expanduser()
    return DEFAULT_SOURCE_DB


def _resolve_owner(argv: list[str]) -> str:
    """要同步的持有人：--owner 旗標 > $PORTFOLIO_OWNER > 'self'。"""
    if "--owner" in argv:
        i = argv.index("--owner")
        if i + 1 < len(argv):
            return argv[i + 1]
    return os.environ.get("PORTFOLIO_OWNER", DEFAULT_OWNER)


def fetch_latest_holdings(src_db: Path, owner: str = DEFAULT_OWNER) -> tuple[str | None, list[dict]]:
    """讀 ExpenseTracker 指定 `owner` 的最新一批持股，回 (as_of, holdings)；無資料回 (None, [])。

    owner 過濾：holding_snapshots 有多個持有人（self / spouse…）共用一張表，這裡只取 `owner`。
    as_of 取「該 owner 自己的最新快照日」（非全表 MAX；否則別人有較新快照時會抓錯日/抓空）。
    舊版 DB（無 owner 欄）→ 自動退回不過濾，向後相容。
    """
    conn = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
    try:
        def _has_owner(table: str) -> bool:
            return any(
                r[1] == "owner"
                for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
            )

        has_owner = _has_owner("holding_snapshots")
        # stock_cost_basis 2026-06 起也 owner-aware（UNIQUE (owner, stock_no)）→ 成本要依 owner join，
        # 否則 spouse 會 join 到 self 同檔的成本（甚至 join 出兩列）。舊 DB 無 owner 欄則退回只 by stock_no。
        cost_join = "c.stock_no = h.stock_no"
        cost_params: list = []
        if _has_owner("stock_cost_basis"):
            cost_join += " AND c.owner = ?"
            cost_params.append(owner)

        if has_owner:
            row = conn.execute(
                "SELECT MAX(as_of) FROM holding_snapshots WHERE owner = ?", (owner,)
            ).fetchone()
        else:
            row = conn.execute("SELECT MAX(as_of) FROM holding_snapshots").fetchone()
        as_of = row[0] if row else None
        if not as_of:
            return None, []

        where_sql = "h.as_of = ?"
        where_params: list = [as_of]
        if has_owner:
            where_sql += " AND h.owner = ?"
            where_params.append(owner)

        # 成本來源 = 手動 stock_cost_basis.avg_cost（每股）。
        # 注意：holding_snapshots.cost_basis 是「整檔總成本、且只有 schwab/US 路徑會填」，
        # 單位與 per-share avg_cost 不同、TW 路徑恆為 NULL → 不能拿來當 avg_cost，不混用。
        rows = conn.execute(
            f"""
            SELECT h.stock_no, h.name, h.shares, h.close_price, h.market_value,
                   h.currency, h.source, c.avg_cost
            FROM holding_snapshots h
            LEFT JOIN stock_cost_basis c ON {cost_join}
            WHERE {where_sql}
            ORDER BY h.market_value DESC
            """,
            cost_params + where_params,
        ).fetchall()
        holdings = [
            {
                "stock_no": r[0],
                "name": r[1],
                "shares": float(r[2]) if r[2] is not None else 0.0,
                "et_close": float(r[3]) if r[3] is not None else None,
                "et_market_value": float(r[4]) if r[4] is not None else None,
                "currency": r[5] or "TWD",
                "source": r[6],
                "avg_cost": float(r[7]) if r[7] is not None else None,
            }
            for r in rows
        ]
        return as_of, holdings
    finally:
        conn.close()


def write_holdings(rows: list[dict]) -> int:
    """整批 replace portfolio_holdings（含所有 owner）。rows 每筆需帶 owner / as_of。回筆數。"""
    synced_at = datetime.now().isoformat(timespec="seconds")
    conn = db.connect()
    try:
        conn.execute("DELETE FROM portfolio_holdings")
        conn.executemany(
            """
            INSERT INTO portfolio_holdings
              (owner, stock_no, name, shares, avg_cost, as_of, et_close,
               et_market_value, currency, source, synced_at)
            VALUES (:owner, :stock_no, :name, :shares, :avg_cost, :as_of, :et_close,
                    :et_market_value, :currency, :source, :synced_at)
            """,
            [{**r, "synced_at": synced_at} for r in rows],
        )
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def main(argv: list[str]) -> int:
    dry_run = "--dry-run" in argv
    src_db = _resolve_source_db(argv)
    # 預設同步 self + spouse 兩人；--owner / $PORTFOLIO_OWNER 指定單一持有人。
    owners = [_resolve_owner(argv)] if ("--owner" in argv or os.environ.get("PORTFOLIO_OWNER")) \
        else list(DEFAULT_OWNERS)

    if not src_db.exists():
        # 來源 DB 不在（換機器 / ExpenseTracker 未部署於此）→ 安靜跳過、不報錯。
        print(f"ⓘ 找不到 ExpenseTracker DB：{src_db}（設 $EXPENSETRACKER_DB 或 --db），跳過同步")
        return 0

    run_id = run_log.start_run("sync_portfolio", source="expensetracker")
    try:
        all_rows: list[dict] = []
        per_owner: list[str] = []
        for owner in owners:
            as_of, holdings = fetch_latest_holdings(src_db, owner)
            if not holdings:
                per_owner.append(f"{owner}=0")
                continue
            for h in holdings:
                all_rows.append({**h, "owner": owner, "as_of": as_of})
            per_owner.append(f"{owner}={len(holdings)}@{as_of}")

        if not all_rows:
            print(f"ⓘ ExpenseTracker 無 {owners} 任何持股快照，跳過")
            run_log.finish_run(run_id, "success", rows_inserted=0)
            return 0

        if dry_run:
            print(f"─── DRY RUN（不寫入）· {' '.join(per_owner)} ───")
            for r in all_rows:
                cost = f"成本 {r['avg_cost']:.2f}" if r["avg_cost"] is not None else "成本未知"
                print(
                    f"  [{r['owner']:6s}] {r['stock_no']:8s} {r['name'] or '':10s} "
                    f"{r['shares']:>10.0f} 股 @ 收 {r['et_close']}  {cost}"
                )
            run_log.finish_run(run_id, "success", rows_inserted=0)
            return 0

        n = write_holdings(all_rows)
        print(f"✓ 同步 {n} 檔持股（{' '.join(per_owner)}）→ portfolio_holdings")
        run_log.finish_run(run_id, "success", rows_inserted=n)
        return 0
    except Exception as e:
        print(f"✗ sync_portfolio 失敗：{e}", file=sys.stderr)
        run_log.finish_run(run_id, "error", error_msg=str(e)[:300])
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
