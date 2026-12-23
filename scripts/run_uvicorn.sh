#!/bin/bash
# Always-on web service. Listens on 0.0.0.0:8765 so Tailscale / LAN / CF Tunnel
# can reach. CF Pages 部署前端時不需要 web/dist（不過留著也沒差）。

set -u
cd "$(dirname "$0")/.."

# 為 ETL subprocess 載入 FINMIND_TOKEN 等 secrets
[ -f "$HOME/.zshenv" ] && source "$HOME/.zshenv"
# Prod auth：ADMIN_EMAIL / CORS_ORIGINS
[ -f .env ] && set -a && source .env && set +a

source .venv/bin/activate
exec uvicorn api.main:app --host 0.0.0.0 --port 8765
