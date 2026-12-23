"""Point-in-time (as-of) 資料存取層 —— 回測的地基。

設計原則：**回測必須呼叫與線上完全相同的評分函式**，否則測到的是另一個系統，
結論套不回 `services.py`。因此這裡不重寫任何邏輯，而是換掉 `services.py`
底下的那一層「資料看得到什麼」。

做法：開一個空的 in-memory 資料庫當 `main`，把真的 `stocks.db` 以唯讀
ATTACH 成 `src`，然後在 `main` 建立**與來源同名的 view**。SQLite 的名稱解析
會讓 unqualified 的 `price_daily` 先命中 `main.price_daily`（我們的 view），
於是 `services.py` 裡數百條 SQL **一行都不用改**就自動變成 as-of 查詢。

這比逐條 SQL 加 `AND date <= ?` 可靠得多 —— 後者只要漏掉一條就是靜默的
look-ahead，而 look-ahead 造成的偏誤永遠是「讓回測結果變好看」，最難察覺。

三張表沒有乾淨的時間欄位，各自特別處理（見 `_view_sql`）：

（`financials_prelim` 有真實公告日，走一般的日期過濾；`financials_effective` 是
view，在 `connect_as_of` 尾端用同一段 SELECT 重建成 TEMP view。）

* `financials_quarterly` —— 沒有公告日欄位。用**法定申報截止日**推算可見性
  （Q1→5/15、Q2→8/14、Q3→11/14、Q4→隔年 3/31）。這是保守估計：早申報的
  公司實際上更早可見，所以本回測會低估財報反應速度，方向是安全的。
* `revenue_monthly` —— **不可以用 `announce_date`**。該欄位看似公告日，實測
  31,252 筆 100% 都是「次月 1 日」，那是 FinMind 的期間標記不是真公告日；照
  用會讓每檔股票的營收提早 9 天可見，形成系統性 look-ahead。改用法定截止日
  （次月 10 日）統一推算，保守但誠實。
* `market_cap_snapshot` —— 真實快照只有 2026-05 之後，回測期完全沒有。
  用 `price_daily.close × shares` 重建，其中 `shares` 取 **`shares_history` 裡
  當時可見的最近一季股本**（可見性同財報，用法定申報截止日推）。不能用
  `shares_outstanding` —— 那只有最新一季，實測 24 檔抽樣中 38% 的股本五年內
  變動 > 10%（7792 +470%、2597 +130%），拿現值回推等於用未來的增資決定過去的
  universe 成員資格。`shares_history` 沒有的才 fallback 到 `shares_outstanding`。

**已知且無法消除的偏誤**（回測報告必須照抄這段）：

1. `stock_tags` / `stock_universe` / `shares_outstanding` 沒有時間維度，一律
   pass-through。tag 影響 peer valuation 分群 → 輕微 look-ahead。
2. `shares_history` 只到季頻，季中發生的增減資要到下一季財報才反映；面額非 10
   元的個股（如 5904 面額變更期間）仍會失真。
3. 倖存者偏誤：`price_daily` 只有現存標的，下市/被併的不在庫裡。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from typing import Iterator

from etl.db import DB_PATH, FINANCIALS_EFFECTIVE_SELECT

# ── as-of context ────────────────────────────────────────────────────
# 用 ContextVar 而非參數傳遞：`services.py` 有 8,600 行、數十個 helper，
# 逐一加 as_of 參數會改爆 call graph 且容易漏。ContextVar 讓 as-of 成為
# 「執行環境」的一部分，預設 None = 線上行為完全不變。
_AS_OF: ContextVar[str | None] = ContextVar("as_of", default=None)

# 籌碼中性模式。`institutional_daily` 只回溯到 2025-10，但主回測窗口要 24 個月
# （2024-07 起）才涵蓋得到多個 regime。與其在前 15 個月餵空籌碼資料（那會讓
# 籌碼分變成一個假的常數、還會靜默關掉核心成長的籌碼 veto），不如**明確**把
# 籌碼維度中性化：從加權總分移除並把剩餘權重重新正規化，tag 判定也不看該維度。
#
# 這等於承認「回測的是五模式的去籌碼版」。誠實的簡化，勝過對窗口動手腳 ——
# 只有 8 個月且全落在單一多頭的完整版回測，結論不可信（見 開發筆記 的
# 「短樣本會製造完全虛假的訊號」）。
_CHIPS_NEUTRAL: ContextVar[bool] = ContextVar("chips_neutral", default=False)


def current_as_of() -> str | None:
    """目前的 as-of 日期（'YYYY-MM-DD'），None 表示線上模式（= 今天）。"""
    return _AS_OF.get()


def chips_neutral() -> bool:
    """是否處於籌碼中性模式（回測用；線上恆為 False）。"""
    return _CHIPS_NEUTRAL.get()


def today() -> date:
    """取代 `date.today()`：as-of 模式下回傳回測當日，否則回真實今天。"""
    d = _AS_OF.get()
    return date.fromisoformat(d) if d else date.today()


@contextmanager
def as_of(d: str | date | None, chips_neutral: bool = False) -> Iterator[None]:
    """把一段程式碼切到 as-of 模式執行。

        with as_of("2025-11-03"):
            payload = services.score_stock("2408", Thresholds())

    `chips_neutral=True` 同時開啟籌碼中性模式（見 `_CHIPS_NEUTRAL` 說明）。
    """
    val = d.isoformat() if isinstance(d, date) else d
    if val is not None:
        date.fromisoformat(val)  # 驗證格式；同時擋掉 SQL 字面值注入
    tokens = (_AS_OF.set(val), _CHIPS_NEUTRAL.set(bool(chips_neutral)))
    try:
        yield
    finally:
        _CHIPS_NEUTRAL.reset(tokens[1])
        _AS_OF.reset(tokens[0])


# ── 時間欄位對照 ──────────────────────────────────────────────────────
# 自動偵測（有 `date` 欄就用 `date`）+ 明確覆寫。自動偵測是刻意的：日後新增
# 日頻表時預設就會被正確過濾，不需要記得回來改這份表。
_DATE_COL_OVERRIDE = {
    "announcements": "announce_date",
    # 重訊推算的單季財報：公告當天就看得到（真實公告日，比 FinMind 那邊用的法定
    # 截止日推估更精確）。
    "financials_prelim": "announce_date",
    "market_cap_snapshot": "snapshot_date",
    "news_articles": "published_at",
    "cross_stock_impacts": "src_announce_date",
    "picks_score_history": "snapshot_date",
    "picks_list_history": "snapshot_date",
}

# 沒有時間維度、一律 pass-through 的表（見模組 docstring 的偏誤清單）
_TIMELESS = {
    "stock_info", "stock_universe", "shares_outstanding", "stock_tags",
    "tag_vocabulary", "tag_change_proposals", "users", "user_watchlist",
    "watchlist", "portfolio_holdings", "etl_runs", "sqlite_sequence",
    "investor_conference_uploads", "news_forward_statements",
}

# 財報法定申報截止日：quarter_end 的 MM-DD → 可見日（相對年份 offset, MM-DD）
_FILING_DEADLINE_SQL = """
    CASE substr(quarter_end, 6, 5)
        WHEN '03-31' THEN substr(quarter_end, 1, 4) || '-05-15'
        WHEN '06-30' THEN substr(quarter_end, 1, 4) || '-08-14'
        WHEN '09-30' THEN substr(quarter_end, 1, 4) || '-11-14'
        WHEN '12-31' THEN CAST(CAST(substr(quarter_end, 1, 4) AS INTEGER) + 1 AS TEXT)
                          || '-03-31'
        ELSE date(quarter_end, '+75 days')
    END
"""


def _cols(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f'PRAGMA src.table_info("{table}")')]


def _view_sql(conn: sqlite3.Connection, table: str, d: str, market_cap_mode: str) -> str:
    """回傳建立該表 as-of view 的 SELECT 敘述。"""
    cols = _cols(conn, table)
    collist = ", ".join(f'"{c}"' for c in cols)

    if table == "financials_quarterly":
        # 只看得到「法定截止日已到」的季報。
        return (
            f"SELECT {collist} FROM src.financials_quarterly "
            f"WHERE {_FILING_DEADLINE_SQL} <= '{d}'"
        )

    if table == "revenue_monthly":
        # 一律用法定截止日（次月 10 日）。不用 announce_date —— 見模組 docstring：
        # 那欄 100% 是次月 1 日的期間標記，當可見日會提早 9 天。
        return (
            f"SELECT {collist} FROM src.revenue_monthly WHERE "
            "printf('%04d-%02d-10',"
            "       CASE WHEN month = 12 THEN year + 1 ELSE year END,"
            "       CASE WHEN month = 12 THEN 1 ELSE month + 1 END)"
            f" <= '{d}'"
        )

    if table == "market_cap_snapshot":
        return _market_cap_view_sql(conn, d, market_cap_mode)

    if table in _TIMELESS:
        return f"SELECT {collist} FROM src.{table}"

    date_col = _DATE_COL_OVERRIDE.get(table)
    if date_col is None and "date" in cols:
        date_col = "date"
    if date_col is None:
        # 未知形狀的表：pass-through，但這是需要人看一眼的情況
        return f"SELECT {collist} FROM src.{table}"
    return f'SELECT {collist} FROM src.{table} WHERE "{date_col}" <= \'{d}\''


def _market_cap_view_sql(conn: sqlite3.Connection, d: str, mode: str) -> str:
    """市值 universe。

    mode:
      * ``real``        —— 只用真實快照（2026-05 之後才有）
      * ``reconstruct`` —— 一律用 close × shares 重建
      * ``auto``（預設）—— 該日有真實快照就用真的，否則重建

    ``auto`` 讓驗證期（有真快照）能精確重現線上結果、回測期又有完整覆蓋。
    代價是 2026-05 前後方法不一致 —— 重疊期兩者的差異要實測並記錄。
    """
    if mode not in ("real", "reconstruct", "auto"):
        raise ValueError(f"unknown market_cap mode: {mode}")

    real = (
        "SELECT stock_id, snapshot_date, market_cap, close, shares, source "
        f"FROM src.market_cap_snapshot WHERE snapshot_date <= '{d}'"
    )
    if mode == "real":
        return real

    # 重建：每檔取自己 <= as_of 的最新收盤 × **當時可見的最近一季股本**，
    # snapshot_date 統一標成全市場最近交易日，這樣 `MAX(snapshot_date)` 語意
    # 跟真表一致（呼叫端普遍用 `snapshot_date = (SELECT MAX(...))` 取當期
    # universe）。10 天新鮮度門檻擋掉早已停止交易的殭屍代號混進 universe。
    recon = f"""
        WITH asof_day AS (
            SELECT MAX(date) AS dt FROM src.price_daily WHERE date <= '{d}'
        ),
        last_px AS (
            SELECT code, MAX(date) AS dt FROM src.price_daily
            WHERE date <= '{d}' AND close IS NOT NULL
            GROUP BY code
        ),
        vis_q AS (
            SELECT stock_id, MAX(quarter_end) AS q
            FROM src.shares_history
            WHERE {_FILING_DEADLINE_SQL} <= '{d}'
            GROUP BY stock_id
        ),
        sh AS (
            SELECT h.stock_id, h.shares
            FROM vis_q v JOIN src.shares_history h
              ON h.stock_id = v.stock_id AND h.quarter_end = v.q
        )
        SELECT p.code                                        AS stock_id,
               (SELECT dt FROM asof_day)                     AS snapshot_date,
               CAST(p.close * COALESCE(sh.shares, so.shares) AS INTEGER)
                                                             AS market_cap,
               p.close                                       AS close,
               COALESCE(sh.shares, so.shares)                AS shares,
               CASE WHEN sh.shares IS NOT NULL
                    THEN 'backtest_pit_shares'
                    ELSE 'backtest_latest_shares' END        AS source
        FROM last_px l
        JOIN src.price_daily p ON p.code = l.code AND p.date = l.dt
        LEFT JOIN sh ON sh.stock_id = p.code
        LEFT JOIN src.shares_outstanding so ON so.stock_id = p.code
        WHERE COALESCE(sh.shares, so.shares) IS NOT NULL
          AND julianday((SELECT dt FROM asof_day)) - julianday(l.dt) <= 10
    """
    if mode == "reconstruct":
        return recon
    # auto
    return (
        f"SELECT * FROM ({real}) "
        f"WHERE EXISTS (SELECT 1 FROM src.market_cap_snapshot WHERE snapshot_date <= '{d}') "
        f"UNION ALL SELECT * FROM ({recon}) "
        f"WHERE NOT EXISTS (SELECT 1 FROM src.market_cap_snapshot WHERE snapshot_date <= '{d}')"
    )


def connect_as_of(d: str, market_cap: str = "auto") -> sqlite3.Connection:
    """建立一個「只看得到 `d` 當天為止資料」的唯讀連線。"""
    date.fromisoformat(d)  # 驗證 + 擋注入
    # uri=True 讓 ATTACH 也吃得下 file: URI（唯讀掛載，回測絕不寫來源庫）
    conn = sqlite3.connect(":memory:", uri=True)
    conn.execute(f"ATTACH DATABASE 'file:{DB_PATH}?mode=ro' AS src")
    tables = [
        r[0] for r in conn.execute(
            "SELECT name FROM src.sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    # 必須是 TEMP view —— SQLite 不允許 main 的 view 參照其他 attached database，
    # 只有 TEMP view 能跨庫。TEMP 在 unqualified 名稱解析上又優先於 main 與所有
    # attached DB，正好達成「同名遮蔽」。
    for tbl in tables:
        conn.execute(
            f'CREATE TEMP VIEW "{tbl}" AS {_view_sql(conn, tbl, d, market_cap)}'
        )
    # 來源庫裡的 view 不在上面的 table 清單，若不重建，services 查到的會是
    # src 的 view —— 它參照 src 的真實表，等於整段 as-of 被繞過（look-ahead）。
    # 用同一段 SELECT 在 TEMP 重建，裡面的 unqualified 名稱會解析到上面的遮蔽 view。
    conn.execute(
        f"CREATE TEMP VIEW financials_effective AS {FINANCIALS_EFFECTIVE_SELECT}"
    )
    src_views = {
        r[0] for r in conn.execute("SELECT name FROM src.sqlite_master WHERE type='view'")
    }
    unhandled = src_views - {"financials_effective"}
    if unhandled:
        # 新增 view 卻忘了在這裡處理 = 靜默 look-ahead，寧可直接炸
        raise RuntimeError(f"asof: 來源庫有未處理的 view {sorted(unhandled)}，請在 connect_as_of 重建")
    return conn
