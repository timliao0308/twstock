#!/bin/bash
# Quarterly shares_outstanding refresh — runs ~16th of each quarter-start month
# (3/16, 5/16, 8/16, 11/16) at 02:00 so it finishes overnight.
#
# Source: FinMind taiwan_stock_balance_sheet → 'OrdinaryShare' / 'CapitalStock'.
# 整個 universe (~2200 stocks) ~4 hr at FinMind 600/hr cap.
#
# Why quarterly: shares 只在公司增資/減資/股票股利時動，本質上一季更新一次足夠。
# 這支跑完之後 daily ETL 的 market_cap_snapshot 就會用到新 shares。

set -u
cd "$(dirname "$0")/.."
PROJECT_ROOT="$(pwd)"

LOG_DIR="$PROJECT_ROOT/data/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/shares-$(date +%Y-%m-%d).log"

[ -f "$HOME/.zshenv" ] && source "$HOME/.zshenv"
export ETL_TRIGGERED_BY=cron
source "$PROJECT_ROOT/.venv/bin/activate"

{
    echo "=========================================="
    echo "$(date) — quarterly shares refresh start"
    echo "=========================================="
    python -m etl.init.shares_outstanding
    echo "$(date) — quarterly shares refresh done (rc=$?)"
} >> "$LOG_FILE" 2>&1
