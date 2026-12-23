#!/bin/bash
# Monthly fundamentals ETL — month revenue + financials (income / balance / cash flow)
# + universe 重整（補新 IPO / 移除下市）。
#
# 排程：每週一 + 週四 02:00（深夜獨占跑，避開 daily ETL 18:30 與 morning sync 09:30 的
# FinMind quota 衝撞。2026-05-23 從每月 11+25 改週度 ×2；2026-05-26 從 19:00 改 02:00）。
# 月營收 10 日前公告完，週四 02:00 自然 cover；季報公告截止 Q1 5/15 / Q2 8/14 / Q3 11/14
# / Q4 3/31，密集跑可把 FinMind 入庫的最壞 lag 從 30 天壓到 3-4 天。
#
# 季初的 shares_outstanding refresh 由獨立的 stock-etl-quarterly agent 處理。

set -u
cd "$(dirname "$0")/.."
PROJECT_ROOT="$(pwd)"

LOG_DIR="$PROJECT_ROOT/data/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/fundamentals-$(date +%Y-%m-%d).log"

[ -f "$HOME/.zshenv" ] && source "$HOME/.zshenv"
# 專案 .env 帶 llm-gateway 的位址與 virtual key（LLM_BASE_URL / LLM_API_KEY）。
# 這支自 2026-09-07 起已不含 LLM 步驟（tag_stocks / detect_tag_drift 移出排程），
# 但保留載入：排程腳本漏載 .env 是本專案犯過三次的錯（2026-08-31 detect_tag_drift
# 就是這樣整支 error 的），新增步驟時不該再踩一次。daily / catchup 本來就有載。
[ -f "$PROJECT_ROOT/.env" ] && set -a && source "$PROJECT_ROOT/.env" && set +a
export ETL_TRIGGERED_BY=cron
source "$PROJECT_ROOT/.venv/bin/activate"

# 共用 run_step + watchdog 在 lib/etl_runtime.sh（預設 1 hr/step timeout）
source "$(dirname "$0")/lib/etl_runtime.sh"

UNIVERSE_THRESHOLD=100

{
    echo "=========================================="
    echo "$(date) — monthly ETL start"
    echo "=========================================="
    # 先 refresh universe，新 IPO 才會進 stock_universe
    run_step universe     python -m etl.init.universe
    # 月營收 + 季財報 + bs + cf。pre-scan 後 normal ~30 min。但「target 翻頁日」
    # （季報 buffer 過期：5/22 / 8/21 / 11/21 / 4/7 後的第一班）全 universe 過期
    # → ~690 檔 × 4 sub-fetch ≈ 2800 FinMind call，400/hr 節流下要 ~7hr —— 3hr 會被
    # watchdog 砍半（2026-06 實證月營收場景）。給 8hr 讓翻頁班一次跑完。
    # （月營收的翻頁雪崩已由 morning sync 的 revenue-only early-bird 逐日消化。）
    STEP_TIMEOUT=28800 run_step fundamentals python -m etl.update_fundamentals --from-universe "$UNIVERSE_THRESHOLD"
    # ── tag_stocks / detect_tag_drift 已於 2026-09-07 移出排程 ────────────────
    # 原因不是成本，是**模型不具備台股公司知識、而且錯得很有自信**：
    #   detect_tag_drift 2026-09-07 那輪 258 檔吐出 19 筆 confidence 0.95 的提案，
    #   逐筆核對後 100% 是幻覺，形狀一致 =「把公司搞混成另一家」——
    #   健策(均熱片)說成滾珠螺桿廠、慧洋-KY(散裝航運)說成陸運、信驊(BMC 晶片)
    #   說成 IC 通路、中光電說成台光電。走 gemini 那輪也錯（比例低些）。
    #
    # 更嚴重的是**下游放大器**：核准提案 = 寫成 manual override = 該檔從此
    # 永久跳過重標。2026-05-30 一次核准 42 筆，把中華電/台灣大互換成
    # 網通設備/油電燃氣 並凍結，而正確的「電信服務」桶前一天(v1.2)才剛加進詞彙
    # —— 那個修正因此三個多月沒生效，兩檔兆元/千億級電信股一直在污染別人的
    # 同業 PER 中位數。這跟 開發筆記「LLM 給的代號一律不可信」是同一類：
    # 單筆看都合理，錯誤只有在對照真實業務時才現形。
    #
    # 現在的作法：每週人工/Claude review，工具在
    #   scripts/tag_review_packet.py      產出待審清單（新上市/停牌/小群組/低信心）
    #   scripts/apply_tag_corrections.py  套用結論（docs/tag_reviews/*.tsv）
    # 要手動跑舊 ETL 仍然可以（模組都還在），但**不要再掛回 cron**。
    # 沒有 tag 的新股不是問題：同業比較會 fallback 回 FinMind 產業。
    echo "$(date) — monthly ETL done"
} >> "$LOG_FILE" 2>&1
