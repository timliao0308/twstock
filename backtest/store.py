"""回測結果儲存。

刻意寫到獨立的 `data/backtest.db`，不碰 `data/stocks.db`：
1. 專案慣例是「只有 etl/ 寫主庫」，回測是分析用途不該破例；
2. as-of 層是以唯讀方式掛載主庫的，保持它唯讀最安全；
3. 回測結果可以整個砍掉重跑，不該跟正式資料混在同一個檔案裡。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "backtest.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS backtest_runs (
    run_id      TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,
    start_date  TEXT NOT NULL,
    end_date    TEXT NOT NULL,
    freq        TEXT NOT NULL,   -- D / W / M
    chips_mode  TEXT NOT NULL,   -- live / neutral
    top_n       INTEGER NOT NULL,
    modes       TEXT NOT NULL,
    notes       TEXT
);

-- 每個 rebalance 日、每個模式的 Top N 名單（= 使用者當天實際看到的清單）
CREATE TABLE IF NOT EXISTS backtest_picks (
    run_id        TEXT NOT NULL,
    as_of         TEXT NOT NULL,
    mode          TEXT NOT NULL,
    rank          INTEGER NOT NULL,
    code          TEXT NOT NULL,
    tag           TEXT,
    total         REAL,
    fundamental   REAL,
    valuation     REAL,
    technical     REAL,
    chips         REAL,
    chips_bonus   REAL,
    peer_bonus    REAL,
    market_cap_yi REAL,
    PRIMARY KEY (run_id, as_of, mode, rank)
);
CREATE INDEX IF NOT EXISTS idx_bp_code ON backtest_picks(run_id, code, as_of);
CREATE INDEX IF NOT EXISTS idx_bp_mode ON backtest_picks(run_id, mode, as_of);

-- 每個 rebalance 日、每個模式的統計（scope 大小、tag 分布）
CREATE TABLE IF NOT EXISTS backtest_dates (
    run_id       TEXT NOT NULL,
    as_of        TEXT NOT NULL,
    mode         TEXT NOT NULL,
    total_scored INTEGER,
    n_rows       INTEGER,
    n_strong     INTEGER,
    n_watch      INTEGER,
    n_ref        INTEGER,
    elapsed_sec  REAL,
    PRIMARY KEY (run_id, as_of, mode)
);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    return conn
