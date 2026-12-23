#!/bin/bash
# Boot / reboot catch-up — 「開機後跑這支就把所有批次接回最新狀態」的單一入口。
#
# 為什麼需要它：4 個 launchd ETL agent 都是純 StartCalendarInterval。launchd 只有在
# 「排程時刻剛好在關機期間經過」才會補跑一次；像「跑到一半被重開機」的批次它**不會**
# 重跑，要等下一個排程。這支補上那個缺口。
#
# 設計：
#   * 不重寫任何 ETL 模組 —— 每支 ETL 本身已 idempotent（pre-scan / 增量 / done-flag），
#     重跑只補缺口、資料新鮮時秒退。這裡只是把它們依正確順序串一次。
#   * Freshness guard：若「最新交易日的 picks 快照已經成功產出」= 當天 EOD 批次已完成，
#     直接跳過（避免每次開機重跑 ~15 分鐘 prices + 重打 FinMind / Gemini quota）。
#     `--force` 可略過 guard 強制全跑。
#   * 由 com.timliao.stock-etl-catchup agent 在開機時 RunAtLoad 自動觸發；也可手動執行。
#
# tag_stocks / detect_tag_drift 刻意不放：LLM 成本高、屬月度節奏、非「接回每日新鮮度」
# 所需；被重開機打斷的月度批次會在下一個週一/週四 02:00 自然補上。

set -u
cd "$(dirname "$0")/.."
PROJECT_ROOT="$(pwd)"

FORCE=0
for arg in "$@"; do
    case "$arg" in
        --force) FORCE=1 ;;
        *) echo "unknown arg: $arg" >&2; exit 2 ;;
    esac
done

LOG_DIR="$PROJECT_ROOT/data/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/catchup-$(date +%Y-%m-%d).log"

[ -f "$HOME/.zshenv" ] && source "$HOME/.zshenv"
# 專案層覆寫（LLM_BASE_URL / LLM_API_KEY 等）——比照 run_uvicorn.sh，讓互動執行與排程
# 讀同一個來源，避免「終端機殘留的 env 壓過排程預設」這種漂移。
[ -f "$PROJECT_ROOT/.env" ] && set -a && source "$PROJECT_ROOT/.env" && set +a
export ETL_TRIGGERED_BY=catchup
source "$PROJECT_ROOT/.venv/bin/activate"
source "$(dirname "$0")/lib/etl_runtime.sh"

UNIVERSE_THRESHOLD=100
DB="$PROJECT_ROOT/data/stocks.db"

# --- Freshness guard --------------------------------------------------------
# 「最新交易日」= price_daily.MAX(date)。若 picks 快照（每日批次最後一步）**已經有
# 該交易日的資料**，代表當天 EOD 批次已完整跑完 → 無需補跑。
#
# **判斷依據要用資料本身（picks_score_history.snapshot_date），不能用 etl_runs 的
# started_at**（2026-09-04 修）：每晚批次都跨午夜才收工（實測 01:16 / 01:31 / 01:57 /
# 02:00），所以「昨晚那筆 snapshot_picks」的 date(started_at) 永遠等於今天，
# `date(started_at) >= LATEST_PRICE` 幾乎恆真 → guard 從此一律誤判成「已完成」而
# 直接 SKIP，整支 catchup 形同失效。實際被咬到：當晚 ETL 被中斷後跑 catchup，
# 它拿昨晚（涵蓋 09-03）的快照當成今晚（09-04）已完成，什麼都沒補。
if [ "$FORCE" -eq 0 ]; then
    LATEST_PRICE=$(sqlite3 "$DB" "SELECT MAX(date) FROM price_daily" 2>/dev/null)
    if [ -n "$LATEST_PRICE" ]; then
        DONE=$(sqlite3 "$DB" "SELECT COUNT(*) FROM picks_score_history WHERE snapshot_date = '$LATEST_PRICE'" 2>/dev/null)
        if [ "${DONE:-0}" -gt 0 ]; then
            echo "$(date) — catch-up SKIP：最新交易日 $LATEST_PRICE 的 picks 快照已完成（用 --force 可強制全跑）" >> "$LOG_FILE"
            exit 0
        fi
    fi
fi

{
    echo "=========================================="
    echo "$(date) — boot catch-up ETL start (force=$FORCE)"
    echo "=========================================="
    # 盤後重大訊息 —— **必須排在所有 FinMind 步驟之前**（2026-09 事故，同 run_daily_etl.sh）。
    # MOPS `t05sr01_1` 是「今日」rolling snapshot、沒有日期參數，被上游耗時往後推
    # 到隔天就只抓得到空的，而且**錯過就永久遺失**（其他 ETL 都補得回來，這支不行）。
    # catchup 本來就是「開機後把被打斷的批次接回」，更不能讓它排在 6 小時的 FinMind 後面。
    run_step announcements       python -m etl.update_announcements
    run_step ann_content         python -m etl.update_announcement_content --days 3 --throttle 1.0
    # --days 3 對齊 ann_content（2026-09 從 1 改）
    run_step ann_analyze         python -m etl.analyze_announcements --days 3 --workers "$LLM_WORKERS"
    run_step ann_financials      python -m etl.extract_announcement_financials
    # universe（補新 IPO，fundamentals 才看得到）。1 FinMind call，便宜。
    run_step universe            python -m etl.init.universe
    # 今日 prices（market_cap_snapshot 依賴）。無 pre-scan 但增量 + INSERT OR IGNORE。
    run_step prices              python -m etl.update_prices --from-universe "$UNIVERSE_THRESHOLD"
    # FinMind 三支 pre-scan：資料已到最新交易日 → 0 call 秒退。
    # STEP_TIMEOUT 給 2hr（非預設 1hr）：--force 全跑時要補「整天份 × ~680 檔」，受
    # FinMind ~400/hr 節流，每支需 ~67min 才跑得完；預設 3600s 會在 60min 砍掉、只完成
    # 前 ~400 檔（2026-06-09 開機補跑實證：chips/valuation/foreign 三支全被 watchdog
    # 砍、各漏 ~290 檔，含智邦等大型股）。平常增量秒退、不受此值影響。
    STEP_TIMEOUT=7200 run_step chips       python -m etl.update_chips --from-universe "$UNIVERSE_THRESHOLD"
    STEP_TIMEOUT=7200 run_step valuation   python -m etl.update_valuation --from-universe "$UNIVERSE_THRESHOLD"
    STEP_TIMEOUT=7200 run_step foreign_hold python -m etl.update_foreign_shareholding --from-universe "$UNIVERSE_THRESHOLD"
    # 月營收 + 季財報（pre-scan；新鮮時快退，補被打斷的月度批次）。給足 3hr。
    STEP_TIMEOUT=10800 run_step fundamentals python -m etl.update_fundamentals --from-universe "$UNIVERSE_THRESHOLD"
    run_step macro               python -m etl.update_macro
    run_step futures             python -m etl.update_futures
    # TX 近月日盤收盤/結算/OI（給期現價差 basis 用，basis = close − TWII 現貨）
    run_step futures_price       python -m etl.update_futures_price
    run_step market_inst         python -m etl.update_market_institutional
    run_step market_cap_snapshot python -m etl.init.market_cap_snapshot
    STEP_TIMEOUT=7200 run_step news python -m etl.update_news --from-universe 300 --max-pages 15 --limit-analyze 200 --workers "$LLM_WORKERS"
    # 必排最後：picks 算分要看最新 prices/chips/val/financials。其成功列也是 guard 依據。
    run_step snapshot_picks      python -m etl.snapshot_picks
    echo "$(date) — boot catch-up ETL done"
} >> "$LOG_FILE" 2>&1
