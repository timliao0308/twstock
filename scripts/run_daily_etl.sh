#!/bin/bash
# Daily evening ETL — runs after market close (~18:30 weekdays).
# Each step is independent; failure of one does not abort the others.
# 早盤 chips/valuation/macro 由 run_morning_sync.sh 跑（拿 T-1 資料）；
# 這支主要是「今天的」prices + 今日盤後新聞 + 重算市值快照。

set -u
cd "$(dirname "$0")/.."
PROJECT_ROOT="$(pwd)"

LOG_DIR="$PROJECT_ROOT/data/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/etl-$(date +%Y-%m-%d).log"

# 拿 FINMIND_TOKEN
[ -f "$HOME/.zshenv" ] && source "$HOME/.zshenv"
# 專案層覆寫（LLM_BASE_URL / LLM_API_KEY 等）——比照 run_uvicorn.sh，讓互動執行與排程
# 讀同一個來源，避免「終端機殘留的 env 壓過排程預設」這種漂移。
[ -f "$PROJECT_ROOT/.env" ] && set -a && source "$PROJECT_ROOT/.env" && set +a

# 給 etl/run_log 知道是排程觸發
export ETL_TRIGGERED_BY=cron

source "$PROJECT_ROOT/.venv/bin/activate"

# 共用 run_step + watchdog 在 lib/etl_runtime.sh
# (預設 1 hr/step timeout，避免某 step 卡住把整條 pipeline 拖住幾小時/幾天 — 像
#  5/22-5/26 之間 analyze_announcements 那輪卡 3.5 天的情況)
source "$(dirname "$0")/lib/etl_runtime.sh"

UNIVERSE_THRESHOLD=100  # 億 — daily ETL 全 660 universe

{
    echo "=========================================="
    echo "$(date) — daily evening ETL start"
    echo "=========================================="
    # ---------------------------------------------------------------
    # 盤後重大訊息（三段：listing → detail content → LLM 分析）
    #
    # ⚠️ **必須排在所有 FinMind 步驟之前**（2026-09 事故後移到最前面）。
    # MOPS `t05sr01_1` 是「**今日**」的 rolling snapshot、**沒有日期參數**，抓不到
    # 過去任何一天。原本這段排在 prices/chips/valuation/foreign_shareholding 之後，
    # 2026-08-27 起那四支變慢（prices 7909s + chips 3457s + foreign 6781s），
    # 整段被推到**隔天 01:34** 才執行 → snapshot 已翻頁成「明天」，只抓得到 1 筆。
    # 實測 08-26 之前每天進 ~200 筆，08-27 起剩 ~11 筆（其中 9 筆還是常設公告重發），
    # **約 95% 的重大訊息連 DB 都沒進來**，而 run_log 全程 success。
    #
    # 治本的另一半是獨立的 announcements agent（scripts/run_announcements_sync.sh，
    # 一天多次抓 snapshot），本段只負責「18:30 這個時點的抓取 + 後續 content/analyze」。
    # 2026-05-22 起 content/analyze 都是全市場 scope（4147 中裕新藥 case 後）。
    # ---------------------------------------------------------------
    run_step announcements       python -m etl.update_announcements
    # 補近 3 天全市場新發公告的「說明」內文 (throttle 1s/篇，~200 篇/天 ~3.5 min)
    # 3 天窗口讓晚班漏抓的隔天自動補上；DR / 常設公告重發已在 ETL 內跳過。
    run_step ann_content         python -m etl.update_announcement_content --days 3 --throttle 1.0
    # LLM 分析：self_sentiment + self_summary 給「本檔近期公告」panel +
    # cross_stock_impacts 給「相關公告影響」panel。公告量大 / NIM 38 RPM 節流 +
    # backlog 日會超過 1hr（2026-06-11 interrupted），給 2hr。idempotent 可續跑。
    # --days 3（2026-09 從 1 改）：跟 ann_content 的窗口對齊。原本 --days 1 的話，
    # 任何一晚失敗（或 18:30 後才發的公告隔天才抓到內文）就永遠滑出視窗、再也不分析。
    STEP_TIMEOUT=7200 run_step ann_analyze python -m etl.analyze_announcements --days 3 --workers "$LLM_WORKERS"
    # 季報通過公告 regex 抽結構化財報快照（0 cost、提前 0.5-3 天領先 FinMind）
    run_step ann_financials      python -m etl.extract_announcement_financials

    # 今日 prices（必須先跑，market_cap_snapshot 依賴）
    # STEP_TIMEOUT 2hr（非預設 1hr）：2026-08 起 TWSE 會速率封鎖，update_prices 內建
    # 自適應節流（撞到就拉長間隔 + 暫停），整輪會比以前久。8/18、8/19 就是卡在
    # 預設 1hr 被砍成 interrupted，價格整天沒進來。
    STEP_TIMEOUT=7200 run_step prices python -m etl.update_prices --from-universe "$UNIVERSE_THRESHOLD"

    # twstock 抓不到的用 FinMind 補（2026-08）。TWSE 從 8/18 起對 twstock 速率封鎖
    # ——每日 679 檔只成功 ~240，價格一路停在一週前而 monitor 全綠。update_prices
    # 已加自適應節流會退讓，但退讓的代價就是抓不完；FinMind 一次呼叫取整段區間、
    # 走自己的 quota，不吃 TWSE 流量限制，是真正能把缺口補起來的路徑。
    # pre-scan 只挑落後的檔，twstock 順利的日子這步 0 call 秒退。
    STEP_TIMEOUT=7200 run_step prices_finmind python -m etl.backfill_prices --recent
    # 補抓 chips / valuation（早盤同步若失敗，這裡再試一次）
    # STEP_TIMEOUT 2hr（非預設 1hr）：抓「今日整天 × ~680 檔」每支 ~680 FinMind call，
    # 400/hr 節流下正常就要 ~65-95 min；quota 擁擠日（月初 revenue 補抓 / monthly 班
    # 同晚）更慢。1hr watchdog 會砍半（2026-06-11 實證 chips/valuation/foreign 三支
    # 全 interrupted、foreign 只到 58%）。同 catchup 2026-06-09 的修法。
    STEP_TIMEOUT=7200 run_step chips       python -m etl.update_chips --from-universe "$UNIVERSE_THRESHOLD"
    STEP_TIMEOUT=7200 run_step valuation   python -m etl.update_valuation --from-universe "$UNIVERSE_THRESHOLD"
    # 外資持股比率（FinMind，逐檔，pre-scan 增量；存量指標、跟 chips 的流量互補）
    STEP_TIMEOUT=7200 run_step foreign_hold python -m etl.update_foreign_shareholding --from-universe "$UNIVERSE_THRESHOLD"
    # 美國盤前 / 盤中可能還有變化
    run_step macro               python -m etl.update_macro
    # 期貨三大法人 (TAIFEX 官方 CSV，不打 FinMind quota)。pre-scan：last_date >= price_daily.MAX 跳過。
    run_step futures             python -m etl.update_futures
    # TX 近月日盤收盤/結算/OI（給期現價差 basis 用，basis = close − TWII 現貨）
    run_step futures_price       python -m etl.update_futures_price
    # 全市場三大法人現股買賣超 (FinMind, 1 call/day, 元 amount)。給 futures cross_check 用。pre-scan 同 pattern。
    run_step market_inst         python -m etl.update_market_institutional
    # 全市場融資餘額 (FinMind, 1 call 抓整段, pre-scan 增量)。台股獨有的散戶槓桿/斷頭觀測。
    run_step margin              python -m etl.update_margin
    # 選擇權 Put/Call + 大盤成交值 (TAIFEX + TWSE，皆免費、不吃 FinMind quota)
    run_step market_sentiment    python -m etl.update_market_sentiment
    # 市場寬度（純從 price_daily 衍生、零 API）。必須排在 prices 之後才吃得到今日報價。
    run_step market_breadth      python -m etl.update_market_breadth
    # ETF 每日持股 PCF（各投信官網，不吃 FinMind quota）。scope = 家庭持有的 ETF。
    run_step etf_holdings        python -m etl.update_etf_holdings
    # 季報 early-bird（2026-07）：target = 最近已結束季末「從季後第一天起」（不等
    # 法定截止 + 7 天，消掉早申報公司最多 ~3 週的滯後，如台積電 Q2）。每檔 1 call
    # 探測損益表、FinMind 已有 target 季才 +2 call 抓 bs/cf；全到齊 pre-scan 歸零
    # 秒退（自熄滅）。季初全 universe 都缺 → ~660 call ≈ 100 min，給 2hr。掛晚上
    # 不掛 morning sync：別把 LINE 推播延後一小時；且 snapshot_picks 當晚就吃到新季報。
    STEP_TIMEOUT=7200 run_step quarterly_only python -m etl.update_fundamentals --from-universe "$UNIVERSE_THRESHOLD" --quarterly-only
    # 重算今日市值快照（要在 prices 後）
    run_step market_cap_snapshot python -m etl.init.market_cap_snapshot
    # 新聞 ETL（鉅亨 + LLM analyze）：fetch + analyze；scope = 市值≥300億 ∪ watchlist（~334 檔）。
    # fetch 掃 15 頁鉅亨 feed 才接得住大中型股的新聞量；analyze cap 200/run（NIM 38 RPM
    # 節流下 ~5-7 min）。失敗 run_step 包住，不擋其他 step；憑證從 ~/.zshenv 進來。
    STEP_TIMEOUT=7200 run_step news python -m etl.update_news --from-universe 300 --max-pages 15 --limit-analyze 200 --workers "$LLM_WORKERS"
    # 個股 4 模式評分每日快照 → picks_score_history + picks_list_history
    # 2026-05-26 起 scope = 全市場 common ≥ 100 億 ∪ watchlist ≈ 680 檔；保留 60 天
    # 必排在所有資料 ETL 後 (picks 算分要看最新 prices/chips/val/financials)
    run_step snapshot_picks      python -m etl.snapshot_picks
    echo "$(date) — daily evening ETL done"
} >> "$LOG_FILE" 2>&1
