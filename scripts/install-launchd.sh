#!/bin/bash
# Install / reinstall the launchd agents:
#   - com.timliao.stock-etl-morning    (weekday 09:30 — chips/valuation/macro/announcements)
#   - com.timliao.stock-etl-announcements (weekday 13/16/21/23:45 — MOPS snapshot only；
#                                        today-only 資料源，錯過即永久遺失，故與長 pipeline 解耦)
#   - com.timliao.stock-etl-daily      (weekday 18:30 — prices/chips/valuation/macro/news/cap-snapshot)
#   - com.timliao.stock-etl-monthly    (Mon+Thu 02:00 — universe + fundamentals；tag 已改人工每週 review)
#   - com.timliao.stock-etl-quarterly  (3/5/8/11 月的 16 日 02:00 — shares_outstanding)
#   - com.timliao.stock-etl-catchup    (RunAtLoad — 開機把被重開機打斷的批次接回；內建 freshness guard)
#   - com.timliao.stock-uvicorn        (always-on web service at boot)
#
# Usage:
#   ./scripts/install-launchd.sh         # install all seven
#   ./scripts/install-launchd.sh --skip-uvicorn   # ETL only (e.g. you start uvicorn manually)
#
# Idempotent: re-running unloads + reloads, so you can call it after editing
# the templates.

set -euo pipefail
cd "$(dirname "$0")/.."
PROJECT_ROOT="$(pwd)"

LAUNCHAGENTS="$HOME/Library/LaunchAgents"
mkdir -p "$LAUNCHAGENTS"

SKIP_UVICORN=0
for arg in "$@"; do
    case "$arg" in
        --skip-uvicorn) SKIP_UVICORN=1 ;;
        *) echo "unknown arg: $arg" >&2; exit 2 ;;
    esac
done

agents=(
    com.timliao.stock-etl-morning
    com.timliao.stock-etl-announcements
    com.timliao.stock-etl-daily
    com.timliao.stock-etl-monthly
    com.timliao.stock-etl-quarterly
    com.timliao.stock-etl-catchup
)
if [ "$SKIP_UVICORN" -eq 0 ]; then
    agents+=(com.timliao.stock-uvicorn)
fi

for agent in "${agents[@]}"; do
    template="$PROJECT_ROOT/scripts/launchd/$agent.plist.template"
    target="$LAUNCHAGENTS/$agent.plist"

    if [ ! -f "$template" ]; then
        echo "  ✗ template missing: $template" >&2
        exit 1
    fi

    # Unload previous version if loaded (ignore errors — may not be loaded yet)
    launchctl unload "$target" 2>/dev/null || true

    sed "s|{{PROJECT_ROOT}}|$PROJECT_ROOT|g" "$template" > "$target"
    launchctl load "$target"
    echo "  ✓ installed $agent"
done

echo
echo "Status:"
for agent in "${agents[@]}"; do
    state=$(launchctl list | awk -v a="$agent" '$3==a {print $1, $2}')
    if [ -n "$state" ]; then
        echo "  $agent → pid/last-rc: $state"
    else
        echo "  $agent → not running (first scheduled fire)"
    fi
done

cat <<EOF

Logs:
  data/logs/launchd-etl-{morning,announcements,daily,monthly,quarterly,catchup}.{out,err}   ← stdout/stderr from launchd
  data/logs/uvicorn.{out,err}
  data/logs/morning-YYYY-MM-DD.log                                     ← per-day combined morning sync
  data/logs/etl-YYYY-MM-DD.log                                         ← per-day combined evening ETL
  data/logs/catchup-YYYY-MM-DD.log                                     ← per-day boot catch-up
  data/logs/announcements-YYYY-MM-DD.log                               ← 一天多次的 MOPS snapshot 抓取
  data/logs/fundamentals-YYYY-MM-DD.log
  data/logs/shares-YYYY-MM-DD.log                                      ← shares_outstanding（季）

Schedule：
  morning       weekday 09:30            chips/valuation/macro/announcements
  announcements weekday 13/16/21/23:45   MOPS 即時重大訊息 snapshot（today-only，錯過永久遺失）
  daily         weekday 18:30            公告三段 → prices/chips/valuation/macro/news/cap-snapshot
  monthly       週一+週四 02:00           universe + fundamentals（tag 改人工週審）
  quarterly     3/5/8/11 月 16 號 02:00   shares_outstanding（4hr 跨夜）
  catchup       開機 RunAtLoad            把被重開機打斷的批次接回（freshness guard，當天已完成就跳過）

Trigger a job manually:
  launchctl start com.timliao.stock-etl-morning
  launchctl start com.timliao.stock-etl-announcements
  launchctl start com.timliao.stock-etl-daily
  launchctl start com.timliao.stock-etl-monthly
  launchctl start com.timliao.stock-etl-quarterly
  ./scripts/run_catchup.sh            # 重開機後手動接回全部（或 --force 強制全跑）

Disable / uninstall:
  ./scripts/uninstall-launchd.sh
EOF
