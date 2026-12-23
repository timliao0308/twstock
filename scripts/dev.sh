#!/bin/bash
# 本機 dev：
#   - vite at :5173       (HMR — 改 React code 即時刷新)
#   - uvicorn at :8766    (--reload — 改 .py 也即時重載)
#
# 不動 launchd 那個 uvicorn (port 8765，prod mode)。
# CF Tunnel 仍 forward 到 :8765 由 launchd uvicorn 處理 prod 流量。
# vite.config.ts 的 proxy 指向 :8766，dev 流量不外洩。
#
# Auth 模式：
#   ./scripts/dev.sh                 # 預設 BYPASS — 全站當 admin、不用登入
#   ./scripts/dev.sh --auth          # 真實 cookie auth — 需先用 etl/users.py 建帳號
#                                    # 自動關閉 cookie Secure flag 讓 HTTP 也能 set-cookie

set -u
cd "$(dirname "$0")/.."

DEV_PORT=8766
BACK_PID=""
FRONT_PID=""
AUTH_MODE="bypass"

for arg in "$@"; do
    case "$arg" in
        --auth) AUTH_MODE="real" ;;
        -h|--help)
            sed -n '2,15p' "$0"
            exit 0 ;;
        *) echo "unknown arg: $arg"; exit 2 ;;
    esac
done

if lsof -ti tcp:$DEV_PORT >/dev/null 2>&1; then
    echo "⚠️  port $DEV_PORT 已被占用："
    lsof -i tcp:$DEV_PORT | head -5
    echo "請先處理（如果是上次 dev.sh 沒收乾淨，kill 該 PID 再來一次）"
    exit 1
fi

source .venv/bin/activate

if [ "$AUTH_MODE" = "bypass" ]; then
    export SITE_AUTH_DEV_BYPASS=1
    AUTH_STATUS="BYPASS（不用登入；所有 protected route 當 admin 通過）"
    AUTH_HINT="想試真實登入流程跑 './scripts/dev.sh --auth'"
else
    # 載入 ~/.zshenv 拿 SITE_AUTH_SECRET（不從父 shell 強制依賴）
    [ -f "$HOME/.zshenv" ] && source "$HOME/.zshenv"
    if [ -z "${SITE_AUTH_SECRET:-}" ]; then
        echo "✗ --auth 模式需要 SITE_AUTH_SECRET 環境變數（cookie 簽名金鑰）"
        echo "  prod 已經在 ~/.zshenv 設好；如果沒有跑："
        echo "    SITE_AUTH_DEV_BYPASS=1 python -m api.auth   # 印一組 hex"
        echo "  把它加進 ~/.zshenv 再重跑 ./scripts/dev.sh --auth"
        exit 1
    fi
    # localhost dev 是 HTTP，cookie Secure flag 設 True 瀏覽器會拒收
    # → set-cookie 失敗 → 登完一直被踢。dev 模式關掉 Secure。
    export SITE_AUTH_INSECURE_COOKIE=1
    AUTH_STATUS="REAL（真實 cookie auth；DB users 表要先用 'python -m etl.users add' 建帳號）"
    AUTH_HINT="登入頁：http://localhost:5173/login"
fi

uvicorn api.main:app --port "$DEV_PORT" --reload &
BACK_PID=$!

(cd web && npm run dev) &
FRONT_PID=$!

cleanup() {
    echo
    echo "Stopping dev servers…"
    [ -n "$BACK_PID" ] && kill "$BACK_PID" 2>/dev/null
    [ -n "$FRONT_PID" ] && kill "$FRONT_PID" 2>/dev/null
    wait 2>/dev/null
    exit 0
}
trap cleanup INT TERM EXIT

cat <<EOF

──────────────────────────────────────────────────────
  Backend  http://localhost:$DEV_PORT   (dev, --reload, NOT touching launchd)
  Frontend http://localhost:5173        (vite HMR, proxies /api → :$DEV_PORT)
  Auth     $AUTH_STATUS
──────────────────────────────────────────────────────

  Launchd uvicorn (:8765) 不動，照常服務 prod 流量 / CF Tunnel。
  $AUTH_HINT
  Ctrl-C 停止 dev session。

EOF

wait
