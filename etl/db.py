from __future__ import annotations

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "stocks.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS price_daily (
    code   TEXT NOT NULL,
    date   TEXT NOT NULL,
    open   REAL,
    high   REAL,
    low    REAL,
    close  REAL,
    volume INTEGER,
    PRIMARY KEY (code, date)
);
CREATE INDEX IF NOT EXISTS idx_price_daily_date ON price_daily(date);
CREATE INDEX IF NOT EXISTS idx_price_daily_code ON price_daily(code);

CREATE TABLE IF NOT EXISTS stock_info (
    code       TEXT PRIMARY KEY,
    name       TEXT,
    industry   TEXT,
    market     TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS revenue_monthly (
    code          TEXT NOT NULL,
    year          INTEGER NOT NULL,
    month         INTEGER NOT NULL,
    revenue       REAL,         -- 當月營收（元）
    announce_date TEXT,         -- 公告日期
    PRIMARY KEY (code, year, month)
);
CREATE INDEX IF NOT EXISTS idx_revenue_code ON revenue_monthly(code);

CREATE TABLE IF NOT EXISTS financials_quarterly (
    code        TEXT NOT NULL,
    quarter_end TEXT NOT NULL,  -- 季末日 'YYYY-MM-DD'
    metric      TEXT NOT NULL,  -- e.g. EPS, Revenue, GrossProfit, OperatingIncome, IncomeAfterTaxes
    value       REAL,
    PRIMARY KEY (code, quarter_end, metric)
);
CREATE INDEX IF NOT EXISTS idx_fin_code ON financials_quarterly(code);

-- 由 MOPS「董事會通過季合併財報」重訊推算的單季財報（2026-10）。
-- 形狀刻意與 financials_quarterly 相同（long format、同 metric 名稱、同單位），
-- 讓 financials_effective 可以直接 UNION。流量科目 = 公告累計值 − 前幾季單季值；
-- 資產負債表科目 = 期末值；Equity = 總資產 − 總負債。全量重建，見
-- etl/extract_announcement_financials.py::derive_prelim_quarters。
-- 已被 FinMind 涵蓋的季也照存（view 會濾掉），留著是為了持續對帳。
CREATE TABLE IF NOT EXISTS financials_prelim (
    code          TEXT NOT NULL,
    quarter_end   TEXT NOT NULL,
    metric        TEXT NOT NULL,
    value         REAL,
    announce_date TEXT NOT NULL,     -- 來源公告日（as-of 回測的可見日）
    serial_number INTEGER NOT NULL,  -- 來源公告 PK 的一部分
    derived_at    TEXT NOT NULL,
    PRIMARY KEY (code, quarter_end, metric)
);

-- Legacy 全域 watchlist（2026-06 起退役）：viewer-mode 重構後寫入路徑已移除、
-- save_watchlist 也成死碼，凍結在歷史資料。改用 per-user 的 user_watchlist；ETL
-- scope 由 load_watchlist() 改讀全體 user_watchlist 聯集。本表保留當 dead backup，
-- 不再被讀寫。
CREATE TABLE IF NOT EXISTS watchlist (
    code     TEXT PRIMARY KEY,
    added_at TEXT
);

-- Per-user 關注清單（2026-06）：取代前端純 localStorage 的 watchlist，綁登入帳號、
-- 跨裝置同步、清快取不掉。匿名訪客仍走 localStorage（viewer 模式）。
-- ETL（news / 法說會 / snapshot）scope = 全體 user_watchlist 聯集（load_all_watchlist_codes）。
CREATE TABLE IF NOT EXISTS user_watchlist (
    user_id  INTEGER NOT NULL,
    code     TEXT NOT NULL,
    added_at TEXT NOT NULL,
    held     INTEGER NOT NULL DEFAULT 0,  -- 2026-06: 已買進（持有）flag；儀表板依此分組置頂
    note     TEXT,                        -- 2026-06: 自由備註（成本/目標價等），純顯示
    PRIMARY KEY (user_id, code),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_user_watchlist_user ON user_watchlist(user_id);

-- 使用者的實際持股快照（2026-06）。每日由 etl/sync_portfolio.py 從另一專案
-- ExpenseTracker 的 expense.db（holding_snapshots 最新 as_of + stock_cost_basis）
-- 同步而來。只存「當前持股」一份（PK=stock_no，sync 時整批 replace，自動處理已賣出的）。
-- 損益用 et_close（ExpenseTracker 的 TWSE 收盤，含主動式 ETF）× shares − avg_cost × shares 算；
-- 分析疊加（五模式 tag / badge）走本專案 price_daily（ETF 無基本面則略過）。
-- admin-only（/api/portfolio + /portfolio 頁），單一使用者（repo owner）。
-- owner = 持有人（self=本人 / spouse=配偶），對齊 ExpenseTracker holding_snapshots.owner。
-- 同一檔可被兩人各持一份 → PK (owner, stock_no)。持股頁依 owner 分區塊顯示。
CREATE TABLE IF NOT EXISTS portfolio_holdings (
    owner            TEXT NOT NULL DEFAULT 'self',
    stock_no         TEXT NOT NULL,      -- 證券代號（個股 4 碼 / ETF 含英數，如 00990A）
    name             TEXT,
    shares           REAL NOT NULL,      -- 持有股數
    avg_cost         REAL,               -- 成交均價（stock_cost_basis）；缺則 NULL → 不算損益
    as_of            TEXT NOT NULL,      -- 來源快照日期（ExpenseTracker holding_snapshots.as_of）
    et_close         REAL,               -- 快照當日收盤（ExpenseTracker）
    et_market_value  REAL,               -- 快照市值 = et_close × shares
    currency         TEXT NOT NULL DEFAULT 'TWD',
    source           TEXT,               -- ExpenseTracker holding_snapshots.source（twse 等）
    synced_at        TEXT NOT NULL,      -- 本專案這次 sync 寫入時間
    PRIMARY KEY (owner, stock_no)
);

-- ETF 每日持股明細（2026-08 加）。來源 = 各投信官網的「申購買回清單 (PCF)」。
-- 主動式 ETF 依法規**必須每日揭露完整持股**，被動式同樣公布 PCF，兩者共用這張表。
--
-- 為什麼不用 FinMind / TWSE：兩者都沒有 ETF 成分資料（實測 2026-08：FinMind 無此
-- dataset；TWSE OpenAPI 只有基金基本資料彙總表，ETFortune 頁面的 ajax 只有股價/規模/
-- 淨值）。聚合站（Yahoo 等）一個 adapter 可吃全部但資料會落後（實測落後 9 天），
-- 故走投信官方 + 一家一個 adapter（見 etl/etf_adapters/）。
--
-- **日期語意（跨 adapter 必須一致）**：`date` = 部位基準日，也就是持股反映哪一天
-- 收盤的狀態（群益取 pcf.date2、元大取 trandate）。不能用 PCF 生效日當 date ——
-- 各家對「生效日」的定義不同，穿透式曝險把多檔 ETF join 起來時會對到不同日子。
-- `pcf_date` = 這份籃子供哪一天申購買回（只有部分投信提供，純記錄）。
CREATE TABLE IF NOT EXISTS etf_holdings (
    etf_code    TEXT NOT NULL,          -- ETF 證券代號，如 '00992A'
    date        TEXT NOT NULL,          -- PCF 生效日 YYYY-MM-DD
    stock_no    TEXT NOT NULL,          -- 成分股代號
    stock_name  TEXT,
    weight      REAL,                   -- 佔基金淨值 %（投信原始值，未 round）
    shares      REAL,                   -- 持有股數
    PRIMARY KEY (etf_code, date, stock_no)
);
CREATE INDEX IF NOT EXISTS idx_etf_hold_code_date ON etf_holdings(etf_code, date DESC);
-- 反向查詢用（穿透式曝險：某檔個股被哪些 ETF 持有）
CREATE INDEX IF NOT EXISTS idx_etf_hold_stock ON etf_holdings(stock_no, date DESC);

-- ETF 每日 PCF 彙總（1 row/ETF/day）。跟 etf_holdings 拆開是因為現金部位、淨值、
-- 受益權單位數不是「成分股」，塞進明細表會變成假的一列。
-- **現金比重對主動式 ETF 特別有意義**：經理人手上留多少現金 = 攻守態度，只有拿到
-- PCF 才看得到（2026-08-03 實測 00992A 現金 10.5%、股票僅 92.2%）。
CREATE TABLE IF NOT EXISTS etf_pcf_daily (
    etf_code         TEXT NOT NULL,
    date             TEXT NOT NULL,     -- 同 etf_holdings.date
    pcf_date         TEXT,              -- PCF 生效日（通常是 date 的下一交易日；部分投信無）
    nav              REAL,              -- 基金淨資產總額（元）
    total_units      REAL,              -- 已發行受益權單位總數
    stock_count      INTEGER,           -- 成分股檔數
    stock_weight_pct REAL,              -- 股票合計權重 %
    cash             REAL,              -- 現金（元）
    cash_pct         REAL,              -- 現金 / nav × 100
    adapter          TEXT,              -- 抓這筆的 adapter 名（capital / yuanta / ...）
    fetched_at       TEXT,
    PRIMARY KEY (etf_code, date)
);

CREATE TABLE IF NOT EXISTS per_pbr_daily (
    code           TEXT NOT NULL,
    date           TEXT NOT NULL,
    per            REAL,
    pbr            REAL,
    dividend_yield REAL,
    PRIMARY KEY (code, date)
);
CREATE INDEX IF NOT EXISTS idx_per_pbr_code ON per_pbr_daily(code);

CREATE TABLE IF NOT EXISTS institutional_daily (
    code         TEXT NOT NULL,
    date         TEXT NOT NULL,
    foreign_net  INTEGER,        -- 外資淨買 (張)
    trust_net    INTEGER,        -- 投信淨買 (張)
    dealer_net   INTEGER,        -- 自營商淨買 (張，自行+避險)
    total_net    INTEGER,        -- 三大法人合計淨買 (張)
    PRIMARY KEY (code, date)
);
CREATE INDEX IF NOT EXISTS idx_inst_code ON institutional_daily(code);
CREATE INDEX IF NOT EXISTS idx_inst_date ON institutional_daily(date);

CREATE TABLE IF NOT EXISTS foreign_shareholding (
    -- 外資持股比率（2026-06 加）。Source: FinMind TaiwanStockShareholding（每日，逐檔）。
    -- 跟 institutional_daily（每日買賣超流量，張）不同：這是「累計持股佔股本 %」的存量。
    code              TEXT NOT NULL,
    date              TEXT NOT NULL,
    foreign_ratio     REAL,         -- 外資持股比率 % (ForeignInvestmentSharesRatio)
    foreign_shares    INTEGER,      -- 外資持股股數 (ForeignInvestmentShares)
    upper_limit_ratio REAL,         -- 外資投資上限 % (ForeignInvestmentUpperLimitRatio)
    shares_issued     INTEGER,      -- 已發行股數 (NumberOfSharesIssued)
    PRIMARY KEY (code, date)
);
CREATE INDEX IF NOT EXISTS idx_foreignhold_code ON foreign_shareholding(code, date DESC);

CREATE TABLE IF NOT EXISTS macro_daily (
    series TEXT NOT NULL,        -- e.g. 'VIX', 'US10Y', 'USDTWD'
    date   TEXT NOT NULL,
    value  REAL,
    PRIMARY KEY (series, date)
);
CREATE INDEX IF NOT EXISTS idx_macro_series ON macro_daily(series);

-- 期貨三大法人 (2026-05-27 起加，Tier 1 大盤 sentiment overlay 用)
-- 來源：TAIFEX 官方 CSV (https://www.taifex.com.tw/cht/3/futContractsDateDown)
-- Phase 1 只抓 TX (臺股期貨大型)；未來可加 MTX / TE / TF
-- institution：對齊現股 institutional_daily 命名（foreign / trust / dealer）
-- 口數 = lots、金額 千元；未平倉 (OI) = 期末 snapshot、交易 (volume) = daily flow
CREATE TABLE IF NOT EXISTS futures_daily (
    date          TEXT NOT NULL,        -- YYYY-MM-DD
    contract      TEXT NOT NULL,        -- 'TX' (臺股期貨大型); 未來擴 'MTX' / 'TE' / 'TF'
    institution   TEXT NOT NULL,        -- 'foreign' (外資及陸資) / 'trust' (投信) / 'dealer' (自營商)
    -- 當日交易 (daily flow)
    long_volume   INTEGER,               -- 多方交易口數
    short_volume  INTEGER,               -- 空方交易口數
    net_volume    INTEGER,               -- 多空交易口數淨額（= long - short）
    -- 未平倉 (OI snapshot 收盤時)
    long_oi       INTEGER,               -- 多方未平倉口數
    short_oi      INTEGER,               -- 空方未平倉口數
    net_oi        INTEGER,               -- 多空未平倉口數淨額（= long - short；正 = 法人偏多、負 = 偏空）
    PRIMARY KEY (date, contract, institution)
);
CREATE INDEX IF NOT EXISTS idx_futures_date ON futures_daily(date);
CREATE INDEX IF NOT EXISTS idx_futures_contract_date ON futures_daily(contract, date DESC);

CREATE TABLE IF NOT EXISTS futures_price_daily (
    -- 期貨每日行情（近月、日盤 = 「一般」session）。Source: TAIFEX futDataDown
    -- (commodity_id=TX，Big5 CSV)。給期現價差 basis（close − macro_daily.TWII）+
    -- 期貨自身報酬用。盤後(夜盤) session 不存（避免跨日歸屬混淆）；近月 = 當日所有
    -- 到期月份中最近的未到期契約。
    date            TEXT NOT NULL,        -- YYYY-MM-DD
    contract        TEXT NOT NULL,        -- 'TX'
    expiry_month    TEXT,                 -- 近月契約到期月份 'YYYYMM'（記錄用，結算日附近會 roll）
    open            REAL,
    high            REAL,
    low             REAL,
    close           REAL,                 -- 日盤收盤價
    settle          REAL,                 -- 結算價（TAIFEX 公布；偶為 NULL）
    change_pct      REAL,                 -- 當日漲跌 %（TAIFEX 提供）
    volume          INTEGER,              -- 成交量（口）
    oi              INTEGER,              -- 未沖銷契約數（該近月）
    PRIMARY KEY (date, contract)
);
CREATE INDEX IF NOT EXISTS idx_futprice_contract_date ON futures_price_daily(contract, date DESC);

CREATE TABLE IF NOT EXISTS market_institutional_daily (
    -- 全市場三大法人每日買賣超 (TWSE+TPEx 合計，元 amount)。Source: FinMind
    -- TaiwanStockTotalInstitutionalInvestors，1 row/day（內部 5 個 FinMind name
    -- aggregate 成 3 大類：foreign / trust / dealer）。
    --
    -- 為什麼跟 institutional_daily 並存：
    --   institutional_daily 是個股級 × 張數 × 681 檔 ETL scope。
    --   market_institutional_daily 是市場級 × 元金額 × 全市場（含 ETF）。
    --   兩者單位不同、scope 不同、用途不同；給 futures_sentiment cross-check
    --   用的「外資現股大盤態度」要用本表（精準）取代舊 SUM(institutional) proxy。
    date          TEXT PRIMARY KEY,
    foreign_buy   INTEGER,                  -- 外資及陸資買進 (元)
    foreign_sell  INTEGER,                  -- 外資及陸資賣出 (元)
    foreign_net   INTEGER,                  -- = buy - sell (元；正 = 買超)
    trust_buy     INTEGER,                  -- 投信買進 (元)
    trust_sell    INTEGER,
    trust_net     INTEGER,
    dealer_buy    INTEGER,                  -- 自營商買進（自行 + 避險）合計 (元)
    dealer_sell   INTEGER,
    dealer_net    INTEGER,
    total_net     INTEGER                   -- 三大法人合計 net (元)
);
CREATE INDEX IF NOT EXISTS idx_market_inst_date ON market_institutional_daily(date DESC);

-- 選擇權 Put/Call 比（2026-08 加）。Source: TAIFEX /cht/3/pcRatio（POST，回 HTML 表格，
-- 不吃 FinMind quota）。大盤 regime 的「恐慌極值獨立確認」維度 —— 跟 market_breadth_daily
-- （寬度）、margin_daily（散戶槓桿）互補，三者來源完全獨立。
--
-- 慣例：TAIFEX 的「比率」是 賣權/買權 × 100（%），>100 = 賣權較多（偏空/避險）。
-- 成交量比率反映當日情緒，未平倉比率反映部位結構，後者較慢但雜訊少。
--
-- 註：**臺指選擇權波動率指數（TAIWAN VIX）沒有納入** —— TAIFEX 的歷史資料要跟
-- edatashop 付費購買，免費只有當月的分鐘檔（/cht/7/vixMinNew），做不出可回測的日序列。
CREATE TABLE IF NOT EXISTS option_pc_ratio_daily (
    date            TEXT PRIMARY KEY,
    put_volume      INTEGER,          -- 賣權成交量（口）
    call_volume     INTEGER,          -- 買權成交量（口）
    pc_volume_ratio REAL,             -- 買賣權成交量比率 %（賣權/買權×100）
    put_oi          INTEGER,          -- 賣權未平倉量（口）
    call_oi         INTEGER,          -- 買權未平倉量（口）
    pc_oi_ratio     REAL              -- 買賣權未平倉量比率 %
);

-- 大盤成交統計（2026-08 加）。Source: TWSE FMTQIK（免費 JSON，一次回整個月）。
-- 存在理由：**爆量下跌 vs 縮量下跌意義完全相反**，先前只有個股 volume，大盤層看不出來。
-- 跟 market_breadth_daily 一起看才能分辨「多殺多」與「無量陰跌」。
CREATE TABLE IF NOT EXISTS market_turnover_daily (
    date          TEXT PRIMARY KEY,
    turnover      INTEGER,            -- 成交金額（元）
    volume_shares INTEGER,            -- 成交股數
    trades        INTEGER,            -- 成交筆數
    taiex_close   REAL,               -- 發行量加權股價指數（TWSE 官方收盤，跟 macro_daily.TWII 的 yfinance 值互為對照）
    taiex_change  REAL                -- 漲跌點數
);

CREATE TABLE IF NOT EXISTS market_breadth_daily (
    -- 市場寬度（2026-08 加）。純從 price_daily 衍生、零 API 成本，由
    -- etl/update_market_breadth.py 每日重算。scope = stock_universe.category='common'。
    --
    -- 為什麼要這張表：既有的大盤訊號（VIX / US10Y / DXY / USDTWD）都是「全球風險
    -- regime」等級的慢訊號，對台股內部的短期去槓桿事件零靈敏度（2026-07 那波
    -- TWII 峰谷 -12.5%，VIX 全程 15.7~20.7 幾乎沒動）。寬度是唯一在當下就打到
    -- 極端值的指標（2026-07-30 pct_above_ma20 = 14.5%、pct_net_new_high = -12.2）。
    --
    -- 每個比率都配自己的分母，不共用 quote_count：MA20 / MA60 / 120日高低
    -- 各自要求不同的歷史長度，共用分母會在歷史起點與新上市股身上系統性偏低。
    date               TEXT PRIMARY KEY,   -- YYYY-MM-DD（= price_daily 的交易日）
    quote_count        INTEGER,            -- 當日有收盤價的 common 股數
    -- 騰落（跟前一個有報價交易日比）
    adv_count          INTEGER,            -- 上漲家數
    dec_count          INTEGER,            -- 下跌家數
    unch_count         INTEGER,            -- 平盤家數
    pct_advancing      REAL,               -- adv / (adv+dec+unch) × 100
    -- 均線位階
    ma20_count         INTEGER,            -- 有 >= 20 筆歷史的股數（分母）
    above_ma20_count   INTEGER,
    pct_above_ma20     REAL,
    ma60_count         INTEGER,            -- 有 >= 60 筆歷史的股數（分母）
    above_ma60_count   INTEGER,
    pct_above_ma60     REAL,
    -- 120 日新高 / 新低
    hl120_count        INTEGER,            -- 有 >= 120 筆歷史的股數（分母）
    new_high_count     INTEGER,
    new_low_count      INTEGER,
    pct_net_new_high   REAL                -- (new_high - new_low) / hl120_count × 100
);

CREATE TABLE IF NOT EXISTS margin_daily (
    -- 全市場信用交易餘額（2026-08 加）。Source: FinMind
    -- taiwan_stock_margin_purchase_short_sale_total（免費方案可用，1 call 可抓
    -- 整段歷史、回溯到 2015）。
    --
    -- 為什麼重要：台股「大跌又大漲」最常見的機制是融資斷頭 → 強制賣壓 → 洗乾淨
    -- → 反彈。融資餘額單日暴減 + 指數暴跌 = 洗盤（可能結束），跟「基本面轉空的
    -- 慢跌」是完全不同的兩件事，而這是美股 VIX 看不到、台股獨有的觀測點。
    -- 2026-07-27~30 融資餘額 4 天掉 653,378 張（-7.0%），7/29 單日 -331,140 張。
    --
    -- 單位：張（lots）；金額欄位單位為元。FinMind 的 name 分三類：
    --   MarginPurchase      → margin_*（融資，張）
    --   MarginPurchaseMoney → margin_balance_amt（融資，元）
    --   ShortSale           → short_*（融券，張）
    date                TEXT PRIMARY KEY,
    margin_balance      INTEGER,           -- 融資餘額（張，當日）
    margin_balance_prev INTEGER,           -- 融資餘額（張，前一日；FinMind YesBalance）
    margin_buy          INTEGER,           -- 融資買進（張）
    margin_sell         INTEGER,           -- 融資賣出（張）
    margin_return       INTEGER,           -- 融資現金償還（張）
    margin_balance_amt  INTEGER,           -- 融資餘額（元）
    short_balance       INTEGER,           -- 融券餘額（張，當日）
    short_balance_prev  INTEGER,           -- 融券餘額（張，前一日）
    short_buy           INTEGER,           -- 融券買進 = 回補（張）
    short_sell          INTEGER,           -- 融券賣出（張）
    short_return        INTEGER            -- 融券現券償還（張）
);

CREATE TABLE IF NOT EXISTS stock_universe (
    stock_id      TEXT PRIMARY KEY,
    stock_name    TEXT NOT NULL,
    market        TEXT NOT NULL,        -- 'twse' / 'tpex'  (emerging excluded)
    industry      TEXT,
    category      TEXT NOT NULL,        -- 'common' | 'etf' | 'reit' | 'preferred'
    snapshot_date TEXT NOT NULL         -- date this row was last refreshed
);
CREATE INDEX IF NOT EXISTS idx_universe_market ON stock_universe(market);
CREATE INDEX IF NOT EXISTS idx_universe_industry ON stock_universe(industry);
CREATE INDEX IF NOT EXISTS idx_universe_category ON stock_universe(category);

CREATE TABLE IF NOT EXISTS shares_outstanding (
    stock_id     TEXT PRIMARY KEY,
    shares       INTEGER NOT NULL,        -- 流通在外股數
    common_stock REAL,                    -- 股本 (TWD)
    par_value    REAL NOT NULL DEFAULT 10,-- 面額；台股絕大多數為 NT$10
    quarter_end  TEXT NOT NULL,           -- 來源財報季末
    updated_at   TEXT NOT NULL
);

-- 歷史股本序列（2026-08）。`shares_outstanding` 只存最新一季，回測要算
-- **當時**的市值就不能用它 —— 實測 24 檔抽樣中 38% 的股本五年內變動 > 10%
-- （極端者 +470%），用現值回推等於拿未來的增資決定過去的 universe 成員資格。
CREATE TABLE IF NOT EXISTS shares_history (
    stock_id     TEXT NOT NULL,
    quarter_end  TEXT NOT NULL,           -- 財報季末（該季資產負債表的股本）
    shares       INTEGER NOT NULL,        -- 流通在外股數 = common_stock / par_value
    common_stock REAL,                    -- 股本 (TWD)
    par_value    REAL NOT NULL DEFAULT 10,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (stock_id, quarter_end)
);
CREATE INDEX IF NOT EXISTS idx_shares_hist_q ON shares_history(quarter_end);

CREATE TABLE IF NOT EXISTS market_cap_snapshot (
    stock_id      TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    market_cap    INTEGER,                -- TWD; NULL if inputs missing
    close         REAL,                   -- 收盤價（來源：TWSE / TPEx 全市場日報）
    shares        INTEGER,                -- 用來計算的股數
    source        TEXT NOT NULL,          -- e.g. 'twse_close+finmind_shares'
    PRIMARY KEY (stock_id, snapshot_date)
);
CREATE INDEX IF NOT EXISTS idx_mcap_date ON market_cap_snapshot(snapshot_date);
CREATE INDEX IF NOT EXISTS idx_mcap_value ON market_cap_snapshot(market_cap);

-- 個股 4 模式評分每日快照（2026-05-23 起）
-- 給「歷史評分趨勢」panel 用，user 能看到一檔在過去 60 天的 strong/watch/ref 變化。
-- snapshot 由 etl/snapshot_picks.py 每天 daily ETL 後跑。
-- 保留 60 天 rolling (cron 自動 prune)。
CREATE TABLE IF NOT EXISTS picks_score_history (
    snapshot_date TEXT NOT NULL,
    code          TEXT NOT NULL,
    mode          TEXT NOT NULL,    -- momentum / core_value / core_growth / breakout
    total         REAL,
    fundamental   REAL,
    valuation     REAL,
    technical     REAL,
    chips         REAL,             -- momentum / breakout 才有
    peer_bonus    REAL,
    chips_bonus   REAL,
    tag           TEXT,             -- strong / watch / ref
    tag_base      TEXT,             -- veto 套用前的原始 tag (Core-Growth chips veto)
    in_universe   INTEGER,          -- 0/1
    PRIMARY KEY (snapshot_date, code, mode)
);
CREATE INDEX IF NOT EXISTS idx_psh_code ON picks_score_history(code, snapshot_date DESC);

-- 4 模式 Top 30 list 每日快照（保留排名順序）
CREATE TABLE IF NOT EXISTS picks_list_history (
    snapshot_date TEXT NOT NULL,
    mode          TEXT NOT NULL,
    rank          INTEGER NOT NULL, -- 1..30
    code          TEXT NOT NULL,
    PRIMARY KEY (snapshot_date, mode, rank)
);
CREATE INDEX IF NOT EXISTS idx_plh_code ON picks_list_history(code, snapshot_date DESC);

CREATE TABLE IF NOT EXISTS announcements (
    announce_date TEXT NOT NULL,        -- 西元 YYYY-MM-DD
    announce_time TEXT NOT NULL,        -- HH:MM
    stock_id      TEXT NOT NULL,
    company_name  TEXT,                 -- companyAbbreviation
    subject       TEXT NOT NULL,
    serial_number INTEGER NOT NULL,     -- url.parameters.serialNumber，當日去重 key
    fetched_at    TEXT NOT NULL,
    -- MOPS 重訊「說明」全文（mopsov.twse.com.tw/mops/web/ajax_t05st01 step=2 抓回）
    -- NULL = 尚未抓內文。fetched_at 不夠，因為 listing 與 detail 是兩階段
    content              TEXT,
    content_fetched_at   TEXT,
    content_error        TEXT,          -- 抓內文失敗時填，避免一直重試
    PRIMARY KEY (announce_date, stock_id, serial_number)
);
CREATE INDEX IF NOT EXISTS idx_ann_date ON announcements(announce_date);
CREATE INDEX IF NOT EXISTS idx_ann_stock ON announcements(stock_id);
-- idx_ann_no_content (partial index on content + content_error) 在 _migrate() 建，
-- 因為這兩個 column 在舊 DB 是後加的，SCHEMA 直接建會找不到 column

-- 跨公司影響（Plan C）：source 公司的某篇公告，明確點到 / 隱含影響另一檔股票
-- 例：2330 公告處分 5347 股權 → source=2330 + affected=5347 + direction=利空
-- 由 LLM 從 announcements.content 抽出。每篇 source 公告可產生 0..N 筆。
-- affected_stock_id 不一定在 stock_universe（可能境外子公司），所以不加 FK constraint
CREATE TABLE IF NOT EXISTS cross_stock_impacts (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    -- 來源公告（FK 拆成 3 個 column 對應 announcements PK）
    src_announce_date  TEXT NOT NULL,
    src_stock_id       TEXT NOT NULL,
    src_serial_number  INTEGER NOT NULL,
    -- 被影響的股票
    affected_stock_id  TEXT NOT NULL,
    affected_name      TEXT,                 -- LLM 抽到的公司名（給 debug / UI 顯示）
    relationship_type  TEXT NOT NULL,        -- 處分股權/減資/合資/採購承諾/併購/上下游/其他
    direction          TEXT NOT NULL,        -- 利多/中性/利空
    summary            TEXT,                 -- 給 affected 立場的一句話解讀
    confidence         TEXT,                 -- 高/中/低（LLM 自評）
    analyzer_model     TEXT,                 -- gemini-2.5-flash etc.
    analyzed_at        TEXT NOT NULL,
    FOREIGN KEY (src_announce_date, src_stock_id, src_serial_number)
        REFERENCES announcements(announce_date, stock_id, serial_number) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_csi_affected
    ON cross_stock_impacts(affected_stock_id, src_announce_date DESC);
CREATE INDEX IF NOT EXISTS idx_csi_src
    ON cross_stock_impacts(src_stock_id, src_announce_date DESC);
-- 同一篇公告對同一被影響股 + 同 relationship_type，只留一筆（重跑 LLM 用 INSERT OR REPLACE）
CREATE UNIQUE INDEX IF NOT EXISTS idx_csi_dedupe ON cross_stock_impacts(
    src_announce_date, src_stock_id, src_serial_number, affected_stock_id, relationship_type
);

-- ETL run history（每次 ETL 跑一筆。寫入邏輯見 etl/run_log.py）
CREATE TABLE IF NOT EXISTS etl_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name        TEXT NOT NULL,        -- prices/chips/valuation/fundamentals/macro/announcements/universe/market_cap_snapshot/shares_outstanding
    source          TEXT,                 -- 'twstock' | 'finmind' | 'yfinance' | 'mops' | 'twse_tpex' — 該 ETL 主要資料來源
    triggered_by    TEXT NOT NULL,        -- 'cron' | 'manual' | 'cli' | 'unknown'
    started_at      TEXT NOT NULL,        -- ISO8601
    finished_at     TEXT,                 -- NULL = 跑到一半（process killed）
    duration_sec    INTEGER,
    status          TEXT NOT NULL,        -- 'running' | 'success' | 'error' | 'cancelled' | 'interrupted'(reconcile 標)
    returncode      INTEGER,
    pid             INTEGER,              -- 該 run 的 OS process id；給 reconcile_orphans 判 process 是否還活著
    args            TEXT,                 -- 完整 sys.argv[1:] 例如 '--from-universe 100'
    rows_inserted   INTEGER,              -- 該次新插入或更新的列數
    codes_attempted INTEGER,
    codes_succeeded INTEGER,
    codes_failed    INTEGER,
    codes_skipped   INTEGER,              -- pre-scan 判定資料已最新而跳過 FinMind call 的代碼數
    failed_codes    TEXT,                 -- JSON array, e.g. '["7822","7828"]'
    finmind_calls   INTEGER,              -- 該次跑期間 throttle 記到的 FinMind call 數
    finmind_waits   INTEGER,              -- 撞 cap 被 throttle sleep 的累計秒數（min_gap 的 1s 不算）
    error_msg       TEXT,                 -- top-level exception 時填
    llm_usage       TEXT,                 -- JSON，該次 run 的 LLM provider 用量（2026-09 加，見 _migrate 註解）
                                          -- '{"primary":"local","calls":{"local":26,"gemini":1,"nvidia":0}}'
                                          -- 0 次的 provider 也會列出 —— 「今天完全沒走地端」要看得見才有意義
    log_tail        TEXT                  -- Phase 1 暫不填；想看細節 grep data/logs/*.log
);
CREATE INDEX IF NOT EXISTS idx_etl_runs_started ON etl_runs(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_etl_runs_job_started ON etl_runs(job_name, started_at DESC);

-- 使用者帳號（2026-05-16 新增，搭配自架 auth 取代 CF Access）
-- 兩個 role：friend（看即時薦股清單）/ admin（看資料更新 + ETL 監控 + friend 所有頁面）
-- 密碼用 bcrypt 雜湊存，cookie 用 itsdangerous signed token，不需 sessions 表
CREATE TABLE IF NOT EXISTS users (
    user_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    username       TEXT UNIQUE NOT NULL,
    password_hash  TEXT NOT NULL,
    role           TEXT NOT NULL CHECK(role IN ('friend','admin','family')),
    created_at     TEXT NOT NULL,
    last_login_at  TEXT,
    portfolio_owner TEXT            -- 對應 portfolio_holdings.owner（self=本人 / spouse=配偶）；
                                    -- NULL = 此帳號沒綁持股 → 關注清單無自動持有判定。2026-06。
);

-- 法說會 PDF + AI 摘要（人工 upload 觸發；schedule 從 announcements 即時 join 取，不冗餘）
CREATE TABLE IF NOT EXISTS investor_conference_uploads (
    stock_id              TEXT NOT NULL,
    source_serial         INTEGER NOT NULL,        -- announcements.serial_number
    source_announce_date  TEXT NOT NULL,           -- announcements.announce_date（denormalize 加速 query）
    pdf_filename          TEXT,                    -- 原始檔名，供顯示
    pdf_size_bytes        INTEGER,
    pdf_pages             INTEGER,
    pdf_uploaded_at       TEXT NOT NULL,
    summary               TEXT,                    -- Gemini 摘要（重點 / 數字 / forward / 風險）
    summary_model         TEXT,                    -- 例 'gemini-2.5-flash'
    summary_generated_at  TEXT,
    summary_error         TEXT,                    -- 摘要失敗時填，前端可顯示
    PRIMARY KEY (stock_id, source_serial)
);
CREATE INDEX IF NOT EXISTS idx_ic_uploads_stock ON investor_conference_uploads(stock_id);
CREATE INDEX IF NOT EXISTS idx_ic_uploads_date ON investor_conference_uploads(source_announce_date DESC);

-- 產業 / 概念 tag vocabulary（合法 tag 清單，封閉詞彙）
-- level=2: 子產業 peer group（每檔股票最多一個 is_primary=1 的 Level 2 tag，用於 peer rank）
-- level=3: 概念股 overlay（可疊加，純 UI filter 用）
-- 透過 etl/init/seed_tags.py 灌入；改 vocabulary 要 bump VOCABULARY_VERSION
CREATE TABLE IF NOT EXISTS tag_vocabulary (
    tag         TEXT PRIMARY KEY,
    level       INTEGER NOT NULL CHECK(level IN (2, 3)),
    group_name  TEXT,                       -- UI 分組用：半導體 / 電子零組件 / AI / 綠能 ...
    description TEXT,
    version     TEXT NOT NULL,              -- vocabulary schema 版本，e.g. 'v1.0'
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tag_vocab_level ON tag_vocabulary(level);
CREATE INDEX IF NOT EXISTS idx_tag_vocab_group ON tag_vocabulary(group_name);

-- 股票 ↔ tag 多對多。Level 2 透過 is_primary=1 唯一性 index 強制每檔最多一個主分類
-- source: 'gemini' (LLM 打標) / 'manual' (人工 override，最高優先) / 'seed' (一次性 batch)
CREATE TABLE IF NOT EXISTS stock_tags (
    code         TEXT NOT NULL,
    tag          TEXT NOT NULL,
    is_primary   INTEGER NOT NULL DEFAULT 0, -- 1 = primary Level 2 (peer rank 用)，Level 3 永遠 0
    source       TEXT NOT NULL,
    confidence   REAL DEFAULT 1.0,           -- gemini 打標時的信心；manual = 1.0
    notes        TEXT,
    -- 這列是用哪一版 tag_vocabulary 標的（= seed_tags.VOCABULARY_VERSION）。
    -- 給「vocab-drift re-tag」用：gemini row 的 vocab_version 落後當前版即視為過期、
    -- 下次 batch 自動重標。manual / seed row 不靠此欄判斷（可為 NULL）。
    -- 既有 DB 遷移時 gemini row 回填 'legacy'，強制一次性重標到已知版本。
    vocab_version TEXT,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (code, tag),
    FOREIGN KEY (tag) REFERENCES tag_vocabulary(tag)
);
CREATE INDEX IF NOT EXISTS idx_stock_tags_tag ON stock_tags(tag);
CREATE INDEX IF NOT EXISTS idx_stock_tags_code ON stock_tags(code);
-- 每檔股票最多一個 primary tag（partial unique index）
CREATE UNIQUE INDEX IF NOT EXISTS idx_stock_tags_primary
    ON stock_tags(code) WHERE is_primary = 1;

-- Tag drift 提案（Stage C，2026-05-29）：detect_tag_drift.py 用 judge 取向
-- 問 LLM「現有 primary 對嗎」，高信心反對時寫一筆提案給人工核准 / 駁回。
-- 補 confidence-gated 審核清單看不到的「高信心但標錯」盲點。
-- 一檔最多一個 open proposal（code PK）；status: pending / applied / dismissed。
-- dismissed 的同建議不會被重偵測復活（detect ETL 內處理）。
CREATE TABLE IF NOT EXISTS tag_change_proposals (
    code          TEXT PRIMARY KEY,
    current_tag   TEXT NOT NULL,                       -- 偵測當下的 primary
    suggested_tag TEXT NOT NULL,                       -- LLM 建議的新 primary
    confidence    REAL,                                -- judge 對「應改」的信心
    reason        TEXT,                                -- 一句話理由
    status        TEXT NOT NULL DEFAULT 'pending',     -- pending / applied / dismissed
    detected_at   TEXT NOT NULL,
    resolved_at   TEXT,
    FOREIGN KEY (suggested_tag) REFERENCES tag_vocabulary(tag)
);
CREATE INDEX IF NOT EXISTS idx_tag_proposals_status
    ON tag_change_proposals(status);

-- 新聞文章（2026-05 起）：除了 MOPS 法定公告（announcements）之外，從鉅亨/
-- Yahoo 等媒體爬來的「報導性新聞」。每篇先存原文，再由 LLM (Gemini)
-- 抽取出 summary / category / sentiment / forward_statements。同篇文章
-- 若涉及多檔股票，目前 v1 只關聯到主 stock_id（單一外鍵）；未來需要 N:N
-- 再加 join table。
-- analyzed_at IS NULL 表示尚未跑 LLM 分析（ETL 拉下原文後可分批 analyze）。
CREATE TABLE IF NOT EXISTS news_articles (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    stock_id      TEXT NOT NULL,
    source        TEXT NOT NULL,      -- cnyes / yahoo / udn / ...
    source_id     TEXT,               -- 來源平台的原始 article id（用來 dedupe）
    url           TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    published_at  TEXT NOT NULL,      -- ISO8601
    content       TEXT,               -- 原文（保留可 re-analyze；可能很長）
    fetched_at    TEXT NOT NULL,

    -- LLM 分析結果（NULL = 尚未分析）
    summary       TEXT,                -- 一句話摘要
    category      TEXT,                -- 訂單能見度/法說會/高層異動/股利/併購/產品/法律/工廠產能/大盤評論/其他
    sentiment     TEXT,                -- 利多/中性/利空
    analyzer_model TEXT,               -- gemini-2.5-flash etc.
    analyzed_at   TEXT,                -- LLM 處理完成時間
    analyze_error TEXT                 -- 分析失敗時記原因
);
CREATE INDEX IF NOT EXISTS idx_news_stock ON news_articles(stock_id, published_at DESC);
CREATE INDEX IF NOT EXISTS idx_news_unanalyzed ON news_articles(analyzed_at) WHERE analyzed_at IS NULL;

-- 結構化抽取的 forward statements（一篇文章 0..N 筆）。
-- 真正有 alpha 的訊號層：「公司給的數字怎麼變」可以做 guidance change detection。
-- 例：article_id=42 公司預估 Q3 毛利 6.5%，後面又有一篇 article_id=99 修正 5.5%
-- → query 兩篇就能 detect guidance 被下調。
CREATE TABLE IF NOT EXISTS news_forward_statements (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id    INTEGER NOT NULL,
    stock_id      TEXT NOT NULL,
    period        TEXT NOT NULL,        -- "2026 Q3" / "2026 全年" / "下季" / "未來 3 個月"
    metric        TEXT NOT NULL,        -- 營收/毛利率/營益率/EPS/出貨量/訂單金額/Capex/股利/訂單能見度/其他
    direction     TEXT NOT NULL,        -- 增加/減少/持平/未說明
    value         TEXT,                 -- "+20%" / "150 億" / NULL（公司只給方向沒給數字）
    confidence    TEXT NOT NULL,        -- 確定/預估/可能/聽說
    extracted_at  TEXT NOT NULL,
    FOREIGN KEY (article_id) REFERENCES news_articles(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_fs_stock_period ON news_forward_statements(stock_id, period, metric, extracted_at DESC);
CREATE INDEX IF NOT EXISTS idx_fs_article ON news_forward_statements(article_id);
"""


WATCHLIST_TXT = DB_PATH.parent.parent / "watchlist.txt"


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    _migrate(conn)
    _ensure_views(conn)
    return conn


# 「某季 FinMind 的損益表到了沒」的錨點。不能用「該季有任何一列」：FinMind 會先上
# 部分欄位（2026-08 實證 17 檔 2026Q2 只有 EPS + 資產負債 + 現金流、損益表本體缺），
# 用任一列判斷會讓 pre-scan 當成已入庫、從此不再重抓，effective view 也會拿殘缺的
# FinMind 蓋掉完整的重訊推算。稅後淨利在正常季份 100% 覆蓋（含金融股的單數欄），
# EPS 反而常缺（約 4%），所以錨點是稅後淨利不是 EPS。
INCOME_ANCHOR_METRICS = ("IncomeAfterTaxes", "IncomeAfterTax")
INCOME_ANCHOR_SQL = "('IncomeAfterTaxes', 'IncomeAfterTax')"

# 評分端讀的財報 = FinMind（canonical）∪ 重訊推算（financials_prelim）。
# **以「季 × 報表」為單位**決定來源（2026-10，原本以季為單位）：
#   - 損益表類：FinMind 該季有稅後淨利（錨點）→ 用 FinMind；否則用 prelim
#   - 資產負債類（TotalAssets / Liabilities / Equity）：FinMind 該季有 TotalAssets → FinMind
# 同一份報表內不混源；被 prelim 取代的 FinMind 殘列（如只先上的 EPS）從結果中排除，
# 每個 (code, quarter_end, metric) 永遠只有一列。FinMind 補齊後自動接手。
# prelim 沒有現金流，所以現金流永遠是 FinMind。
# 寫成 unqualified 名稱是刻意的：api/asof.py 用同一段 SELECT 建 TEMP view，
# 名稱會解析到它的 as-of 遮蔽 view，回測因此不會穿透到真實資料（look-ahead）。
# 什麼該讀 effective、什麼該讀 canonical：評分 / 圖表讀 effective；ETL pre-scan、
# data_freshness、個股頁財報表格與「法定公告快照」判斷讀 financials_quarterly。
_PRELIM_BALANCE_METRICS_SQL = "('TotalAssets', 'Liabilities', 'Equity')"
_PRELIM_IS_LIVE = f"""NOT EXISTS (
    SELECT 1 FROM financials_quarterly a
    WHERE a.code = p.code AND a.quarter_end = p.quarter_end
      AND (
        (p.metric IN {_PRELIM_BALANCE_METRICS_SQL} AND a.metric = 'TotalAssets')
        OR (p.metric NOT IN {_PRELIM_BALANCE_METRICS_SQL} AND a.metric IN {INCOME_ANCHOR_SQL})
      )
)"""
FINANCIALS_EFFECTIVE_SELECT = f"""
SELECT f.code, f.quarter_end, f.metric, f.value, 'finmind' AS source
FROM financials_quarterly f
WHERE NOT EXISTS (
    SELECT 1 FROM financials_prelim p
    WHERE p.code = f.code AND p.quarter_end = f.quarter_end AND p.metric = f.metric
      AND {_PRELIM_IS_LIVE}
)
UNION ALL
SELECT p.code, p.quarter_end, p.metric, p.value, 'prelim' AS source
FROM financials_prelim p
WHERE {_PRELIM_IS_LIVE}
""".strip()


def _ensure_views(conn: sqlite3.Connection) -> None:
    """建立 / 更新 view。定義有變才重建 —— 每次 connect 都 DROP+CREATE 會在
    多 process 並行時不斷觸發 schema change。"""
    want = f"CREATE VIEW financials_effective AS\n{FINANCIALS_EFFECTIVE_SELECT}"
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='view' AND name='financials_effective'"
    ).fetchone()
    if row and row[0] == want:
        return
    conn.execute("DROP VIEW IF EXISTS financials_effective")
    conn.execute(want)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Lightweight schema migrations for tables that already existed before
    later columns were added (CREATE TABLE IF NOT EXISTS skips existing tables)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(etl_runs)").fetchall()}
    if cols and "source" not in cols:
        conn.execute("ALTER TABLE etl_runs ADD COLUMN source TEXT")
        conn.commit()
    # 2026-05-26: codes_skipped 給 pre-scan optimization 用 — 該 run 因「資料已最新」
    # 跳過 FinMind call 的代碼數。codes_attempted + codes_skipped 才是完整 scope。
    if cols and "codes_skipped" not in cols:
        conn.execute("ALTER TABLE etl_runs ADD COLUMN codes_skipped INTEGER")
        conn.commit()
    # 2026-06-04: pid 給 reconcile_orphans 用。重開機或 watchdog 砍掉 ETL 後，該 run 的
    # finish_run 不會被呼叫 → row 永遠卡 status='running'。下次 start_run 開頭跑 reconcile，
    # 靠「started_at < 系統開機時間」或「pid 已不存在」判定孤兒，標成 'interrupted'。
    if cols and "pid" not in cols:
        conn.execute("ALTER TABLE etl_runs ADD COLUMN pid INTEGER")
        conn.commit()
    # 2026-09-03: llm_usage — 該次 run 每個 LLM provider 實際成交幾次（JSON）。
    # 動機：`api/llm.py` 的 provider fallback 原本完全靜默 —— 主用（地端 gateway）
    # 打不通時自動退到 gemini，ETL log 一個字都沒有、etl_runs 也沒記，只有事後去翻
    # `news_articles.analyzer_model` 才看得出來。2026-09-03 實證：當天 27 篇新聞
    # 全走 gemini、地端 0 次，而 ETL 回報 success，監控頁全綠。
    # 這跟 2026-08「ETL 天天 success 但資料在缺」是同一個病，只是退化的是 provider。
    if cols and "llm_usage" not in cols:
        conn.execute("ALTER TABLE etl_runs ADD COLUMN llm_usage TEXT")
        conn.commit()

    # 2026-05-29: stock_tags.vocab_version — 記錄該列用哪版 vocabulary 標的，給
    # vocab-drift re-tag 用。既有 gemini row 回填 'legacy'（未知版本 → 視為過期），
    # 下次 `tag_stocks --all` 會把它們重標到當前 VOCABULARY_VERSION。
    tag_cols = {r[1] for r in conn.execute("PRAGMA table_info(stock_tags)").fetchall()}
    if tag_cols and "vocab_version" not in tag_cols:
        conn.execute("ALTER TABLE stock_tags ADD COLUMN vocab_version TEXT")
        conn.execute(
            "UPDATE stock_tags SET vocab_version = 'legacy' "
            "WHERE source = 'gemini' AND vocab_version IS NULL"
        )
        conn.commit()

    # 2026-06: user_watchlist 加 held（已買進 flag，儀表板「持有狀態」分組用）+ note
    # （自由備註）。既有列 held 預設 0 = 純關注。
    wl_cols = {r[1] for r in conn.execute("PRAGMA table_info(user_watchlist)").fetchall()}
    if wl_cols and "held" not in wl_cols:
        conn.execute(
            "ALTER TABLE user_watchlist ADD COLUMN held INTEGER NOT NULL DEFAULT 0"
        )
        conn.execute("ALTER TABLE user_watchlist ADD COLUMN note TEXT")
        conn.commit()

    # 2026-06: portfolio_holdings 加 owner 欄（self=本人 / spouse=配偶）+ PK 改 (owner, stock_no)。
    # 舊表 PK 是 stock_no（單人），SQLite 無法 ALTER PK → 直接 DROP 重建（只是每日同步的快取，
    # 下次 sync_portfolio 立即重灌，掉資料無妨）。重建走 executescript（新 schema 的 CREATE IF NOT EXISTS）。
    ph_cols = {r[1] for r in conn.execute("PRAGMA table_info(portfolio_holdings)").fetchall()}
    if ph_cols and "owner" not in ph_cols:
        conn.execute("DROP TABLE portfolio_holdings")
        conn.commit()
        conn.executescript(SCHEMA)  # 重建 portfolio_holdings（新 owner 形態）；其餘表 IF NOT EXISTS 跳過
        conn.commit()

    # 2026-06: users.role 的 CHECK 放寬加 'family'（看家庭持股頁但非 friend）。
    # SQLite 無法 ALTER CHECK → rename + 重建 + 搬資料。偵測舊 CHECK（sql 不含 'family'）才做。
    urow = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if urow and urow[0] and "'family'" not in urow[0]:
        conn.executescript(
            """
            ALTER TABLE users RENAME TO users_old;
            CREATE TABLE users (
                user_id        INTEGER PRIMARY KEY AUTOINCREMENT,
                username       TEXT UNIQUE NOT NULL,
                password_hash  TEXT NOT NULL,
                role           TEXT NOT NULL CHECK(role IN ('friend','admin','family')),
                created_at     TEXT NOT NULL,
                last_login_at  TEXT
            );
            INSERT INTO users SELECT * FROM users_old;
            DROP TABLE users_old;
            """
        )
        conn.commit()

    # 2026-06: users.portfolio_owner — 帳號 ↔ portfolio_holdings.owner 對應，給關注清單
    # 「持有」自動判定用（held = 該 owner 在 portfolio_holdings 持有此檔，不再手動標）。
    # NULL = 沒綁持股。帳號對應 owner 由 `python -m etl.users set-owner` 設定。
    u_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if u_cols and "portfolio_owner" not in u_cols:
        conn.execute("ALTER TABLE users ADD COLUMN portfolio_owner TEXT")
        conn.commit()

    news_cols = {r[1] for r in conn.execute("PRAGMA table_info(news_articles)").fetchall()}
    if news_cols and "analyze_attempts" not in news_cols:
        # 2026-08 事故修補：原本失敗時同時寫 analyze_error + analyzed_at，而待辦查詢是
        # `analyzed_at IS NULL AND analyze_error IS NULL` → 失敗一次就永久除名，
        # LLM 修好也不會回頭補（1,106 篇因此損失）。改成只記錄次數，達上限才放棄。
        conn.execute(
            "ALTER TABLE news_articles ADD COLUMN analyze_attempts "
            "INTEGER NOT NULL DEFAULT 0"
        )
        # 既有的「失敗且被誤標完成」的列：清掉 analyzed_at 讓它們重新排隊。
        # 判斷依據是 analyze_error IS NOT NULL AND summary IS NULL —— 有 summary 的
        # 是「曾失敗但後來成功」，不能動。
        conn.execute(
            "UPDATE news_articles SET analyzed_at = NULL "
            "WHERE analyze_error IS NOT NULL AND summary IS NULL"
        )
        conn.commit()

    ann_cols = {r[1] for r in conn.execute("PRAGMA table_info(announcements)").fetchall()}
    if ann_cols:
        if "content" not in ann_cols:
            conn.execute("ALTER TABLE announcements ADD COLUMN content TEXT")
        if "content_fetched_at" not in ann_cols:
            conn.execute("ALTER TABLE announcements ADD COLUMN content_fetched_at TEXT")
        if "content_error" not in ann_cols:
            conn.execute("ALTER TABLE announcements ADD COLUMN content_error TEXT")
        # impacts_analyzed_at IS NULL → LLM 還沒分析（即使結果是空 impact 也會寫時間戳，避免重跑）
        if "impacts_analyzed_at" not in ann_cols:
            conn.execute("ALTER TABLE announcements ADD COLUMN impacts_analyzed_at TEXT")
        if "impacts_analyze_error" not in ann_cols:
            conn.execute("ALTER TABLE announcements ADD COLUMN impacts_analyze_error TEXT")
        # 公告本身對 source 公司的影響（LLM 從 content 抽，跟 cross_stock_impacts 同次呼叫產出）
        # 給「本檔近期公告」panel 用：sentiment + 一句話摘要。
        # 必須先於下方的 attempts 遷移建立，因為那段 UPDATE 會讀 self_summary。
        if "self_sentiment" not in ann_cols:
            conn.execute("ALTER TABLE announcements ADD COLUMN self_sentiment TEXT")
        if "self_summary" not in ann_cols:
            conn.execute("ALTER TABLE announcements ADD COLUMN self_summary TEXT")
        # 2026-08：LLM 分析失敗次數。**失敗不再標 impacts_analyzed_at**，改用這個
        # 計數器決定何時放棄，這樣 gateway 層的故障（模型 EOL、response_format 不相容）
        # 修好後，積壓會自動被下一輪 cron 撿回去重跑。見 `analyze_announcements.py`。
        if "impacts_analyze_attempts" not in ann_cols:
            conn.execute(
                "ALTER TABLE announcements ADD COLUMN impacts_analyze_attempts "
                "INTEGER NOT NULL DEFAULT 0"
            )
            # 同 news：把「失敗且沒留下任何分析產出」的列重新排隊。self_summary
            # 有值代表那次其實成功過，不能碰。
            conn.execute(
                "UPDATE announcements SET impacts_analyzed_at = NULL "
                "WHERE impacts_analyze_error IS NOT NULL AND self_summary IS NULL"
            )
            conn.commit()
        # 用來組 MOPS detail GET URL（mopsov ajax_t05st01 step=2 接受 GET，但需 seq_no + HHMMSS）
        # 跟我們的 serial_number / announce_time(HH:MM) 不一樣；ETL 在抓 content 時順手存
        if "mops_seq_no" not in ann_cols:
            conn.execute("ALTER TABLE announcements ADD COLUMN mops_seq_no INTEGER")
        if "mops_spoke_time" not in ann_cols:
            conn.execute("ALTER TABLE announcements ADD COLUMN mops_spoke_time TEXT")
        # 季合併財報董事會通過公告：MOPS 格式高度標準化（每家 13 欄位），regex 即可抽
        # 用途：FinMind 入庫前 0.5-3 天的 Q 報快照 (preview)。Canonical 仍以 financials_quarterly
        # 為準；UI 只在 financials_quarterly 缺最新季時 surface 此 preview + 標 badge。
        # 累計到本期止（YTD），單位千元，EPS 元。
        for col, typ in [
            ("prelim_period_end", "TEXT"),         # e.g. "2026-03-31"
            ("prelim_revenue", "REAL"),            # 累計營業收入（千元）
            ("prelim_gross_profit", "REAL"),       # 累計營業毛利
            ("prelim_op_income", "REAL"),          # 累計營業利益
            ("prelim_pretax_income", "REAL"),      # 累計稅前淨利
            ("prelim_net_income", "REAL"),         # 累計本期淨利
            ("prelim_parent_net_income", "REAL"),  # 累計歸屬母公司業主淨利
            ("prelim_eps", "REAL"),                # 累計基本每股盈餘（元）
            ("prelim_total_assets", "REAL"),       # 期末總資產
            ("prelim_total_liabilities", "REAL"),  # 期末總負債
            ("prelim_parent_equity", "REAL"),      # 期末歸屬母公司業主權益
            ("prelim_extracted_at", "TEXT"),
            ("prelim_extract_error", "TEXT"),
        ]:
            if col not in ann_cols:
                conn.execute(f"ALTER TABLE announcements ADD COLUMN {col} {typ}")
        conn.commit()
        # partial index 必須在 column 存在之後才能建
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ann_no_content "
            "ON announcements(announce_date) "
            "WHERE content IS NULL AND content_error IS NULL"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ann_no_analyze "
            "ON announcements(announce_date) "
            "WHERE content IS NOT NULL AND impacts_analyzed_at IS NULL"
        )
        conn.commit()


def load_user_watchlist(user_id: int, conn: sqlite3.Connection | None = None) -> list[str]:
    """單一使用者的關注清單 codes（per-user，綁登入帳號）。"""
    own = conn is None
    if own:
        conn = connect()
    try:
        return [
            r[0]
            for r in conn.execute(
                "SELECT code FROM user_watchlist WHERE user_id = ? ORDER BY added_at, code",
                (user_id,),
            ).fetchall()
        ]
    finally:
        if own:
            conn.close()


def load_user_watchlist_items(
    user_id: int, conn: sqlite3.Connection | None = None
) -> list[dict]:
    """單一使用者的關注清單（含 per-code metadata）。
    回 [{code, held, note, added_at}]，順序同 load_user_watchlist。"""
    own = conn is None
    if own:
        conn = connect()
    try:
        return [
            {"code": r[0], "held": bool(r[1]), "note": r[2], "added_at": r[3]}
            for r in conn.execute(
                "SELECT code, held, note, added_at FROM user_watchlist "
                "WHERE user_id = ? ORDER BY added_at, code",
                (user_id,),
            ).fetchall()
        ]
    finally:
        if own:
            conn.close()


def set_user_watchlist_meta(
    user_id: int,
    code: str,
    held: bool | None = None,
    note: str | None = None,
    *,
    set_note: bool = False,
    conn: sqlite3.Connection | None = None,
) -> bool:
    """更新某使用者某檔的 metadata。held=None 表不動；note 因為「清空備註」是合法
    操作（存 NULL），用 set_note 旗標區分「沒給」vs「要設成 None」。
    回 False = code 不在該使用者清單（caller 應回 404）。"""
    sets: list[str] = []
    params: list = []
    if held is not None:
        sets.append("held = ?")
        params.append(1 if held else 0)
    if set_note:
        sets.append("note = ?")
        params.append(note.strip() if isinstance(note, str) and note.strip() else None)
    if not sets:
        return True  # 沒東西要改，視為成功 no-op
    own = conn is None
    if own:
        conn = connect()
    try:
        cur = conn.execute(
            f"UPDATE user_watchlist SET {', '.join(sets)} WHERE user_id = ? AND code = ?",
            [*params, user_id, code.strip()],
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        if own:
            conn.close()


def add_user_watchlist_code(
    user_id: int, code: str, conn: sqlite3.Connection | None = None
) -> None:
    """把單一代號加進某使用者的關注清單（idempotent；已在清單則保留原 added_at / note）。

    **刻意沒有「整批覆寫」版本**（2026-09 移除 `save_user_watchlist`）：整批覆寫讓
    任何持有過時清單的 client（另一台電腦、沒重新整理的分頁）一改動就把使用者早已
    移除的股票寫回來 —— 典型 lost update。單檔 add / remove 彼此可交換、可重送，
    舊畫面最多只能影響它「這次」點的那一檔。"""
    code = code.strip()
    if not code:
        return
    from datetime import date

    own = conn is None
    if own:
        conn = connect()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO user_watchlist (user_id, code, added_at) VALUES (?, ?, ?)",
            (user_id, code, date.today().isoformat()),
        )
        conn.commit()
    finally:
        if own:
            conn.close()


def remove_user_watchlist_code(
    user_id: int, code: str, conn: sqlite3.Connection | None = None
) -> None:
    """從某使用者的關注清單移除單一代號（idempotent；不在清單則 no-op）。"""
    own = conn is None
    if own:
        conn = connect()
    try:
        conn.execute(
            "DELETE FROM user_watchlist WHERE user_id = ? AND code = ?",
            (user_id, code.strip()),
        )
        conn.commit()
    finally:
        if own:
            conn.close()


def load_all_watchlist_codes(conn: sqlite3.Connection | None = None) -> list[str]:
    """全體使用者 user_watchlist 的聯集 — 給 ETL（news / 法說會 / snapshot）當 scope，
    任何使用者關注的股票都會被涵蓋。"""
    own = conn is None
    if own:
        conn = connect()
    try:
        return [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT code FROM user_watchlist ORDER BY code"
            ).fetchall()
        ]
    finally:
        if own:
            conn.close()


def load_watchlist(conn: sqlite3.Connection | None = None) -> list[str]:
    """ETL / CLI scope。2026-06 起改讀「全體 user_watchlist 聯集」（原本讀已退役的
    legacy watchlist 表）。保留此函數名 + 簽名，既有 caller（check.py / update_news /
    update_announcement_content / snapshot_picks / analyze_announcements / cli.py）不必改。"""
    return load_all_watchlist_codes(conn)


def load_portfolio_codes(conn: sqlite3.Connection | None = None) -> list[str]:
    """全體持股代號（`portfolio_holdings` DISTINCT stock_no，含 ETF / 主動型 ETF）。
    給 price ETL 把「家庭實際持有的標的」也納入抓價 scope —— watchlist 多為個股、
    ETF 不在其中，但持股頁要顯示 ETF 價/損益，所以 price scope 要 ∪ 這份。"""
    own = conn is None
    if own:
        conn = connect()
    try:
        return [r[0] for r in conn.execute(
            "SELECT DISTINCT stock_no FROM portfolio_holdings ORDER BY stock_no"
        ).fetchall()]
    finally:
        if own:
            conn.close()


def load_followed_common_codes(conn: sqlite3.Connection | None = None) -> list[str]:
    """有人在看的普通股 = (全體 user_watchlist ∪ portfolio_holdings) ∩ category='common'。

    給 `--from-universe N` 併入 scope 用：市值門檻是「選股母體」的界線，不該決定
    「使用者正在看的股票要不要更新」。2026-10 事故：5236 凌陽創新（實際持有）市值
    5 月跌破 100 億後財報 / 月營收從此停更，而 ETL 不視為失敗、監控全綠。
    ETF 等非 common 排除 —— 沒有財報，送進 FinMind 逐檔 ETL 只是白打 call
    （抓價那邊需要 ETF，`update_prices` 自己另外併 `load_portfolio_codes`）。"""
    own = conn is None
    if own:
        conn = connect()
    try:
        return [r[0] for r in conn.execute(
            """
            SELECT code FROM (
                SELECT code FROM user_watchlist
                UNION SELECT stock_no FROM portfolio_holdings
            ) f
            JOIN stock_universe u ON u.stock_id = f.code AND u.category = 'common'
            ORDER BY code
            """
        ).fetchall()]
    finally:
        if own:
            conn.close()


def get_user_portfolio_owner(
    user_id: int, conn: sqlite3.Connection | None = None
) -> str | None:
    """該帳號綁定的 portfolio_holdings.owner（self / spouse），未綁回 None。
    給關注清單「持有」自動判定用。舊 DB 無 portfolio_owner 欄時也安全回 None。"""
    own = conn is None
    if own:
        conn = connect()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "portfolio_owner" not in cols:
            return None
        row = conn.execute(
            "SELECT portfolio_owner FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row[0] if row and row[0] else None
    finally:
        if own:
            conn.close()


def load_portfolio_codes_for_owner(
    owner: str, conn: sqlite3.Connection | None = None
) -> list[str]:
    """單一 owner（self=本人 / spouse=配偶）目前持有的代號（DISTINCT stock_no，含 ETF）。
    給該 owner 對應帳號的關注清單把實際持股自動判為「持有」用。"""
    own = conn is None
    if own:
        conn = connect()
    try:
        return [r[0] for r in conn.execute(
            "SELECT DISTINCT stock_no FROM portfolio_holdings WHERE owner = ? ORDER BY stock_no",
            (owner,),
        ).fetchall()]
    finally:
        if own:
            conn.close()


def set_user_portfolio_owner(
    username: str, owner: str | None, conn: sqlite3.Connection | None = None
) -> bool:
    """設定帳號的 portfolio_owner（self / spouse / None=解除）。回 False = 帳號不存在。"""
    own = conn is None
    if own:
        conn = connect()
    try:
        cur = conn.execute(
            "UPDATE users SET portfolio_owner = ? WHERE username = ?", (owner, username)
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        if own:
            conn.close()


def load_common_universe_codes(conn: sqlite3.Connection | None = None) -> list[str]:
    """全市場普通股代號（`stock_universe.category='common'`），不看市值。

    給「市場級 bulk 端點」的 ETL 當廣度 scope 用：TWSE/TPEx 的全市場端點反正
    一次就回整個市場，把它裁到 `--from-universe 100` 的 660 檔只是白白丟掉
    已經拿到手的資料。**不要拿它當 FinMind 逐檔 ETL 的 scope** —— 那是 2,100
    次呼叫、全域額度 600/hr，見 開發筆記「FinMind 額度是綁 IP 不是綁帳號」。

    依市值排序（無市值快照的排最後），讓中斷時先完成的是權值股。
    """
    own = conn is None
    if own:
        conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT u.stock_id
              FROM stock_universe u
              LEFT JOIN market_cap_snapshot m
                ON m.stock_id = u.stock_id
               AND m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
             WHERE u.category = 'common'
             ORDER BY COALESCE(m.market_cap, -1) DESC
            """
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        if own:
            conn.close()


def load_universe_by_market_cap(min_cap_yi: float, conn: sqlite3.Connection | None = None) -> list[str]:
    """Return stock codes from latest market_cap_snapshot with market_cap >= min_cap_yi (億 TWD).

    Used by `--from-universe N` flag in ETL scripts to backfill the whole 100億+ universe
    instead of just the watchlist. Sorted by market_cap desc so the heaviest names
    finish first if the run is interrupted.
    """
    own = conn is None
    if own:
        conn = connect()
    try:
        threshold = int(min_cap_yi * 100_000_000)
        rows = conn.execute(
            """
            SELECT stock_id FROM market_cap_snapshot
            WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
              AND market_cap >= ?
            ORDER BY market_cap DESC
            """,
            (threshold,),
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        if own:
            conn.close()


def save_manual_tags(
    conn: sqlite3.Connection,
    code: str,
    primary: str,
    level3: list[str],
) -> int:
    """人工 override 一檔的 tag（source='manual'，最高優先）。

    語意（單一 transaction）:
      1. 清掉該 code 既有 source='manual' row（整批重設，避免殘留舊人工選擇）
      2. 刪掉與「即將寫入的 manual tag」在 (code, tag) 撞 PK 的非 manual row
         —— manual 取代 gemini 同 tag 的版本
      3. 刪掉殘存的非 manual is_primary=1（舊 gemini 主分類）—— 確保
         idx_stock_tags_primary partial unique index 下只剩 manual 那一個 primary。
         用 DELETE 而非降級 is_primary=0：舊主分類是個 Level 2 tag，若只降級會
         殘留成 is_primary=0 的列，被 read path 當成假的 Level 3 概念標籤。
      4. 寫入 manual：primary → is_primary=1、level3 → is_primary=0，
         confidence=1.0、vocab_version=NULL（manual 不靠版本判斷 drift）

    呼叫端負責 validate primary/level3 是合法 vocabulary tag、以及 conn 的開關。
    回傳寫入的 row 數。
    """
    from datetime import datetime

    now = datetime.now().isoformat(timespec="seconds")

    # 去重 + 保證 primary 不重複出現在 level3
    rows: list[tuple] = [(code, primary, 1, "manual", 1.0, None, None, now)]
    seen = {primary}
    for tag in level3:
        if tag in seen:
            continue
        seen.add(tag)
        rows.append((code, tag, 0, "manual", 1.0, None, None, now))

    new_tags = [r[1] for r in rows]

    # 1. 清舊 manual
    conn.execute("DELETE FROM stock_tags WHERE code = ? AND source = 'manual'", (code,))
    # 2. 刪掉與新 manual tag 撞 PK 的非 manual row（manual 取代之）
    conn.executemany(
        "DELETE FROM stock_tags WHERE code = ? AND tag = ? AND source != 'manual'",
        [(code, t) for t in new_tags],
    )
    # 3. 刪掉殘存非 manual primary（舊 gemini 主分類；DELETE 而非降級，避免殘留成假 level3）
    conn.execute(
        "DELETE FROM stock_tags WHERE code = ? AND is_primary = 1 AND source != 'manual'",
        (code,),
    )
    # 4. 寫入 manual
    cur = conn.executemany(
        """INSERT INTO stock_tags
           (code, tag, is_primary, source, confidence, notes, vocab_version, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    return cur.rowcount or 0
