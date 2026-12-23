#!/bin/bash
# MOPS 即時重大訊息 snapshot 抓取 —— 一天多次，**刻意跟長 pipeline 解耦**。
#
# 存在理由（2026-09 事故）：
#   MOPS `t05sr01_1` 回的是「**今日**」的 rolling snapshot，**沒有日期參數**，
#   錯過就永遠抓不回來（唯一的補救是逐檔打月份 listing，見 etl/backfill_announcements.py）。
#   原本這支只掛在 run_daily_etl.sh 裡，排在 prices/chips/valuation/foreign_shareholding
#   後面；2026-08-27 起那幾支變慢，整段被推到隔天 01:34 才跑 → snapshot 已翻頁，
#   每天只抓到 1~13 筆（正常 ~200 筆），約 95% 的重大訊息從未進 DB。
#
#   把「無日期參數的 today-only 資料源」綁在一條 7 小時的 sequential pipeline 上，
#   本身就是設計錯誤 —— 這支就是把它拆出來。
#
# 為什麼是這幾個時點：實測 2026-07~08 的公告時間分佈（12,481 筆）
#   07:00 292 ｜ 13:00 592 ｜ 14:00 1520 ｜ 15:00 2155 ｜ 16:00 2574 ｜ 17:00 2548
#   18:00 1300 ｜ 19:00 464 ｜ 20:00 293 ｜ 21:00 161 ｜ 22:00 78 ｜ 23:00 20
#   → 尖峰在 14-18 點，但 **≥18:30 之後仍有 11.7%**（1,431 筆），所以晚上要補到 23:45。
#   早上 07:00 那叢由 morning sync（09:30）涵蓋。
#
# 成本：一次 HTTP POST + INSERT OR IGNORE，秒級、不吃任何 quota，重跑完全安全。

set -u
cd "$(dirname "$0")/.."
PROJECT_ROOT="$(pwd)"

LOG_DIR="$PROJECT_ROOT/data/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/announcements-$(date +%Y-%m-%d).log"

[ -f "$HOME/.zshenv" ] && source "$HOME/.zshenv"
[ -f "$PROJECT_ROOT/.env" ] && set -a && source "$PROJECT_ROOT/.env" && set +a
export ETL_TRIGGERED_BY=cron
source "$PROJECT_ROOT/.venv/bin/activate"

source "$(dirname "$0")/lib/etl_runtime.sh"

{
    echo "---- $(date) — announcements snapshot sync"
    # 只抓 snapshot。content / LLM 分析刻意不放這裡：
    # 內文抓取 throttle 1.2s/篇 × ~200 篇要好幾分鐘，一天跑 5 次是浪費；
    # 而且它有 --days 3 的窗口，隔天的 morning sync / daily ETL 一定補得到。
    run_step announcements python -m etl.update_announcements
} >> "$LOG_FILE" 2>&1
