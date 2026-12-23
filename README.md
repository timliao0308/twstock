# twstock — 台股篩選與研究平台

自動彙整台股的股價、籌碼、財報、估值、公告與新聞，每天從全市場篩出值得進一步研究的標的。涵蓋資料管線、評分引擎、回測框架與 Web 介面的全端個人專案。

**線上站台**：<https://twstock.tcoredata.com>（需登入）

> 本專案使用 [mlouielu/twstock](https://github.com/mlouielu/twstock) 套件抓取部分股價，與該套件沒有隸屬關係。

## 主要功能

- **五種選股模式**：依技術面、籌碼、基本面與估值評分，並列出每檔的評分理由
- **個股研究頁**：價格、本益比河流圖、月營收、季財報、三大法人與同業估值位階
- **總經與市場儀表板**：VIX、美債殖利率、匯率、期貨籌碼、融資與市場寬度
- **公告與新聞分析**：以 LLM 做結構化抽取，並交叉驗證模型回傳的股票代號
- **ETL 監控**：記錄每次執行的狀態、耗時與部分失敗
- **帳號與角色**：bcrypt 密碼雜湊、簽章 cookie、依角色控管頁面與 API

## 架構

```text
TWSE / TPEx / MOPS / FinMind / yfinance / 投信官網
                    │
                    ▼
        etl/  Python 排程（限流、重試、可重複執行）
                    │
                    ▼
                  SQLite
              ┌─────┴─────┐
              ▼           ▼
   api/  FastAPI 評分引擎   backtest/  時點資料回測
              │
              ▼
   web/  React + TypeScript
```

| 層級 | 技術 |
|---|---|
| 前端 | React 18、TypeScript、Vite、Recharts |
| 後端 | Python、FastAPI、Pydantic |
| 資料 | SQLite、FinMind、TWSE／TPEx 公開資料 |
| LLM | OpenAI 相容端點、JSON Schema 結構化輸出 |

## 工程重點

- **回測與線上共用同一套評分程式**：以同名的 SQLite 暫存 view 限制資料時點，不必改寫查詢就能避免偷看未來資料（[`api/asof.py`](api/asof.py)）
- **跨程序 API 限流**：多個 ETL 共用同一個滑動視窗，避免超過資料源額度（[`etl/finmind_throttle.py`](etl/finmind_throttle.py)）
- **誠實的回測結論**：五年回測顯示，沒有任何模式能可靠地打敗大盤，因此評分只作為研究篩選工具（[回測報告](docs/BACKTEST.md)）

## 本機執行

需要 Python 3.9 以上與 Node.js。

```bash
git clone https://github.com/timliao0308/twstock.git
cd twstock
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
(cd web && npm ci && npm run build)
SITE_AUTH_DEV_BYPASS=1 uvicorn api.main:app --host 127.0.0.1 --port 8765
```

開啟 <http://localhost:8765>。`SITE_AUTH_DEV_BYPASS=1` 會跳過登入，只能用於本機開發。其他設定見 [`.env.example`](.env.example)。

Repo 不含市場資料，初次使用要先跑 ETL，例如：

```bash
python -m etl.init.universe
python -m etl.update_prices --backfill
python -m etl.update_fundamentals
python -m etl.update_chips
python -m etl.update_valuation
```

## 目錄

| 路徑 | 內容 |
|---|---|
| `etl/` | 資料擷取、限流、執行紀錄與資料表結構 |
| `api/` | FastAPI、評分引擎、LLM 分析與登入 |
| `backtest/` | 回測執行、評估與報表 |
| `web/` | React 前端 |
| `scripts/` | macOS launchd 排程與維運工具 |
| `docs/` | [回測](docs/BACKTEST.md)、[評分邏輯](docs/reference/SCORING.md)、[總經筆記](docs/macro/README.md) |

## 免責聲明

本專案僅供研究與學習，不構成投資建議。
