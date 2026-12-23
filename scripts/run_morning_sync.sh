#!/bin/bash
# Morning sync — 拿 T-1 的 chips / valuation（FinMind 隔天才有）+ 美國前一晚 close（macro）
# + 早盤公告。比晚上 18:30 早 9 小時拿到資料，使用者打開網頁能看到較新的法人 / 估值。
#
# 不跑 prices（盤後才有意義）也不跑 market_cap_snapshot（依賴 prices）。

set -u
cd "$(dirname "$0")/.."
PROJECT_ROOT="$(pwd)"

LOG_DIR="$PROJECT_ROOT/data/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/morning-$(date +%Y-%m-%d).log"

[ -f "$HOME/.zshenv" ] && source "$HOME/.zshenv"
# 專案層覆寫（LLM_BASE_URL / LLM_API_KEY 等）——比照 run_uvicorn.sh，讓互動執行與排程
# 讀同一個來源，避免「終端機殘留的 env 壓過排程預設」這種漂移。
[ -f "$PROJECT_ROOT/.env" ] && set -a && source "$PROJECT_ROOT/.env" && set +a
export ETL_TRIGGERED_BY=cron
source "$PROJECT_ROOT/.venv/bin/activate"

# 共用 run_step + watchdog 在 lib/etl_runtime.sh（預設 1 hr/step timeout）
source "$(dirname "$0")/lib/etl_runtime.sh"

UNIVERSE_THRESHOLD=100

{
    echo "=========================================="
    echo "$(date) — morning sync start"
    echo "=========================================="
    run_step macro          python -m etl.update_macro
    STEP_TIMEOUT=7200 run_step chips     python -m etl.update_chips --from-universe "$UNIVERSE_THRESHOLD"
    STEP_TIMEOUT=7200 run_step valuation python -m etl.update_valuation --from-universe "$UNIVERSE_THRESHOLD"
    # 外資持股比率安全網（2026-06-12 加）：昨晚 daily 的 foreign 若被砍/失敗，這裡
    # 隔天早上補（pre-scan 增量，平日資料已新鮮 → 0 call 秒退）。2026-06-11 foreign
    # 被 1hr watchdog 砍在 58%，而 morning sync 原本沒有此 step → 缺口要拖到隔晚。
    STEP_TIMEOUT=7200 run_step foreign_hold python -m etl.update_foreign_shareholding --from-universe "$UNIVERSE_THRESHOLD"
    # 期貨三大法人 (TAIFEX，不打 FinMind quota)。pre-scan 同邏輯。
    run_step futures        python -m etl.update_futures
    run_step futures_price  python -m etl.update_futures_price
    # 全市場三大法人現股 (FinMind 1 row/day)。給 futures cross_check 用。
    run_step market_inst    python -m etl.update_market_institutional
    # 全市場融資融券餘額 (FinMind 1 call，2026-11 加)。證交所信用交易合計在晚上
    # ~21:00 後才公布，daily ETL 的 margin step（~20:30）永遠只抓到 T-1 → 融資面板
    # 固定落後一個交易日。這裡隔天早上補當日資料；pre-scan 已最新則 0 call 秒退。
    run_step margin         python -m etl.update_margin
    run_step announcements  python -m etl.update_announcements
    # 補昨夜 18:30 後新發公告的「說明」內文 + LLM 分析 (self_sentiment +
    # cross_stock_impacts)。全市場 scope（2026-05-22 起），idempotent 雙跑無妨
    run_step ann_content    python -m etl.update_announcement_content --days 3 --throttle 1.0
    # --days 3（2026-09 從 1 改）：跟 ann_content 的 3 天窗口對齊，讓昨夜 18:30 後
    # 才發布、今早才抓到內文的公告不會滑出視窗（原本 --days 1 就永遠漏掉）。
    run_step ann_analyze    python -m etl.analyze_announcements --days 3 --workers "$LLM_WORKERS"
    run_step ann_financials python -m etl.extract_announcement_financials
    # 月營收 early-bird（2026-06）：只抓月營收（1 call/檔），target=上月「從 1 號起」
    # （不等 10 號）。早公佈的公司公佈隔天早上就入庫（個股頁營收 YoY 即時）；還沒公佈
    # 的每天白打 1 call；全到齊後 pre-scan 歸零秒退 → 不需窗口邏輯、自熄滅。
    # 也消掉了 10 號後 Mon/Thu 全量班「全 universe 過期 × 4 sub-fetch」的雪崩。
    # 排最後：別擋 chips/valuation 的早盤新鮮度。月初最壞 ~690 call ≈ 70 分，給 2hr。
    STEP_TIMEOUT=7200 run_step revenue_only python -m etl.update_fundamentals --from-universe "$UNIVERSE_THRESHOLD" --revenue-only
    # 持股同步（2026-06）：從 ExpenseTracker expense.db 拉 使用者當前持股 → portfolio_holdings，
    # 給 admin 持股頁（/portfolio）的損益 + 分析疊加用。純讀外部 DB + 寫本地、無 API/quota；
    # 外部 DB 不在（換機器）時自己印訊息跳過、不影響其他步驟。
    run_step sync_portfolio python -m etl.sync_portfolio
    # LINE 推播薦股（波段回檔 + 核心成長，strong-only，每模式 Top 8）。純讀 DB、
    # 接在所有資料入庫後 → 開盤前把當日 strong 薦股推到手機。缺 LINE_*_TOKEN 環境
    # 變數時會自己印錯誤跳過、不影響前面步驟。無 strong 當天靜默不推。
    run_step notify_line    python -m etl.notify_line
    echo "$(date) — morning sync done"
} >> "$LOG_FILE" 2>&1
