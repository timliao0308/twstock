#!/bin/bash
# Shared helpers for launchd ETL scripts (run_daily_etl.sh / run_morning_sync.sh
# / run_monthly_fundamentals.sh).
#
# Source from caller:
#   source "$(dirname "$0")/lib/etl_runtime.sh"
#
# What this gives you:
#   * `run_step <name> <cmd...>` — run a named step with built-in timeout
#     watchdog（catches stuck ETLs that would otherwise wedge the whole pipeline
#     for hours/days）.
#   * Default timeout = 3600s (1 hr). Override per-step with `STEP_TIMEOUT=<secs>`
#     before the call.
#
# 為什麼自己刻 watchdog 不用 `timeout` / `gtimeout`：
#   macOS 沒有內建 `timeout`，要靠 `brew install coreutils` 拿 `gtimeout`。我們
#   不想引進這個額外的 system dependency；下面這個 portable bash 版本（watcher
#   子 shell 自己回報是否殺了 cmd）可靠且 4 case 都 cover：自然完成 / 自然失敗
#   / timeout SIGTERM / timeout SIGKILL force。

DEFAULT_STEP_TIMEOUT_SECS="${DEFAULT_STEP_TIMEOUT_SECS:-3600}"
STEP_TIMEOUT_GRACE_SECS=5  # SIGTERM 後等多久才升級成 SIGKILL

# LLM 批次（analyze_announcements / update_news）的併發數，所有 ETL 腳本共用這一個值。
# 必須 ≤ llm-gateway 給 專案專屬 這把 key 的 max_parallel_requests（目前 3）：
#   - 地端模型只有 4 個併發槽，批次佔滿時互動串流只能排隊、會被誤判逾時；
#     gateway 因此限制這把 key 同時最多 3 發，永遠留 1 格給互動流量。
#   - 超過上限 gateway 是**直接回 429**，不是排隊。worker 比上限多 ⇒ 每輪都有人吃 429，
#     api/llm.py 的 4 輪退避（15/30/60s）耗盡就判失敗，吞吐反而崩掉。
# 要調高得先在 gateway 端放寬（llm-gateway ADR-0017），兩邊一起改。
LLM_WORKERS="${LLM_WORKERS:-3}"

# Portable timeout: run a command in background, kill it after N seconds.
# Returns: 124 on timeout (mimicking GNU `timeout`), otherwise command's rc.
with_timeout() {
    local secs="$1"
    shift

    # Run the command in background, redirect stderr from job-control messages
    # ("Terminated: 15") which bash prints on watchdog kill.
    "$@" &
    local cmd_pid=$!

    # Watcher 子 shell：每秒 poll cmd，到時間就殺。
    # 自己用 exit code 回報「我有沒有殺它」：124 = killed, 0 = cmd 自然結束
    (
        local elapsed=0
        while [ "$elapsed" -lt "$secs" ]; do
            if ! kill -0 "$cmd_pid" 2>/dev/null; then
                exit 0  # cmd 自然結束，watcher 收工
            fi
            sleep 1
            elapsed=$((elapsed + 1))
        done
        # 時間到，cmd 還活著 → 殺
        kill -TERM "$cmd_pid" 2>/dev/null
        sleep "$STEP_TIMEOUT_GRACE_SECS"
        kill -0 "$cmd_pid" 2>/dev/null && kill -KILL "$cmd_pid" 2>/dev/null
        exit 124
    ) &
    local watcher_pid=$!

    # 等 cmd 結束（被 watcher 殺或自然完成）
    wait "$cmd_pid" 2>/dev/null
    local cmd_rc=$?

    # 看 watcher 自己怎麼結束的 — 它有沒有觸發 kill
    wait "$watcher_pid" 2>/dev/null
    local watcher_rc=$?

    if [ "$watcher_rc" -eq 124 ]; then
        return 124  # timeout
    fi
    return "$cmd_rc"
}

# Wrapper: 命名 step + timeout + 印 OK/FAILED/TIMEOUT
# Usage:
#   run_step prices python -m etl.update_prices --from-universe 100
#   STEP_TIMEOUT=10800 run_step fundamentals python -m etl.update_fundamentals ...
run_step() {
    local name="$1"
    shift
    local secs="${STEP_TIMEOUT:-$DEFAULT_STEP_TIMEOUT_SECS}"
    echo "--- $(date '+%H:%M:%S') $name (timeout=${secs}s) ---"
    with_timeout "$secs" "$@"
    local rc=$?
    if [ "$rc" -eq 0 ]; then
        echo "    $name: OK"
    elif [ "$rc" -eq 124 ]; then
        echo "    $name: TIMEOUT (>${secs}s — killed by watchdog)"
    else
        echo "    $name: FAILED (rc=$rc)"
    fi
    return "$rc"
}
