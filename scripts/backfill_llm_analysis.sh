#!/usr/bin/env bash
# LLM 分析積壓回補（2026-08 事故善後）。
#
# 為什麼要獨立一支：每日 cron 的公告是 `--days 1`，回溯不到 5 月起的積壓；
# 新聞雖有 --limit-analyze 200 會慢慢吃，但 1,000+ 篇要跑一週。
#
# 為什麼要分批 sleep：NIM 免費額度是**帳戶級短窗配額**（實測 workers=16 立刻
# 大量 429，降到 8 仍被限，連循序單一呼叫都 429；停手約 10 分鐘後自行解除）。
# 所以策略是「小批量 + 批間休息」，而不是拉高併發硬衝。
#
# 中斷安全：逐筆 commit，且限流失敗不累加 attempts，重跑會從斷點繼續。
set -uo pipefail
cd "$(dirname "$0")/.."
source .venv/bin/activate

BATCH="${BATCH:-40}"          # 每批處理幾篇
WORKERS="${WORKERS:-3}"       # 併發；必須 ≤ gateway 給這把 key 的 max_parallel_requests（3），見 lib/etl_runtime.sh 的 LLM_WORKERS
COOLDOWN="${COOLDOWN:-180}"   # 批間休息秒數，讓短窗配額回補
ROUNDS="${ROUNDS:-999}"

export ETL_TRIGGERED_BY=cli
for i in $(seq 1 "$ROUNDS"); do
  news_left=$(sqlite3 data/stocks.db "SELECT COUNT(*) FROM news_articles WHERE analyzed_at IS NULL AND analyze_attempts < 6")
  ann_left=$(sqlite3 data/stocks.db "SELECT COUNT(*) FROM announcements WHERE content IS NOT NULL AND impacts_analyzed_at IS NULL AND impacts_analyze_attempts < 6")
  echo "[$(date +%H:%M:%S)] 第 $i 批 — 待辦 新聞 $news_left / 公告 $ann_left"
  [ "$news_left" -eq 0 ] && [ "$ann_left" -eq 0 ] && { echo "積壓清空"; break; }

  if [ "$news_left" -gt 0 ]; then
    python -m etl.update_news --analyze-only --limit-analyze "$BATCH" --workers "$WORKERS" 2>&1 | grep -E "pending=|Traceback" || true
  fi
  if [ "$ann_left" -gt 0 ]; then
    # --days 需夠大才涵蓋積壓（最早 2026-05-08）
    python -m etl.analyze_announcements --days 180 --limit "$BATCH" --workers "$WORKERS" 2>&1 | grep -E "^Summary|Traceback" || true
  fi
  sleep "$COOLDOWN"
done
