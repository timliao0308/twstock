# 訊號、五模式評分與參考資訊


## Signal logic (canonical in `api/services.py::analyze`)

> **2026-05 update**: the bouncing-signal narrative is no longer the homepage primary view. The watchlist dashboard (`/`) shows enriched per-stock data (`/api/watchlist/dashboard`); the old signal logic is in a collapsible 「進階訊號條件」 panel using `/api/signals`. The rule below is still authoritative for that endpoint and panel.

All three must hold for ⚠️:
1. `near_support`: |last_close − min(low over 6M)| / support ≤ `near_support_pct` (default 3%)
2. `bouncing` — three sub-conditions, all required:
   - **recent touch**: any bar in the last `bounce_lookback_days` (default 5) had `low ≤ support × (1 + near_support_pct/100)`
   - **bull candle**: `closes[-1] > opens[-1]`
   - **upward**: `closes[-1] > closes[-2]`
3. `fundamentals_ok`: avg of last `revenue_lookback_months` (default 3) monthly revenue YoY > `revenue_yoy_threshold` (default 0%). **If no revenue rows (e.g. ETF) → treated as pass, not fail.**

`volume_confirms` is reported alongside but **does not gate the signal** — it's `last_volume > avg of previous volume_ma_window (default 10) volumes`. Used as an informational column ("量增") in the UI; `null` when there isn't enough volume history. Rationale: volume on Taiwan small/mid caps is too noisy to be a hard rule, but縮量止跌+放量反彈 is a useful eyeball check.

Defaults live on `Thresholds` in `api/services.py`. The API exposes them as query params; the UI persists overrides in `localStorage` (key `thresholds.v2`). `check.py` calls `services.analyze` directly so CLI and Web stay in sync.

**Historical note:** the previous rule used `trending_down` (MA10 linear-regression slope < 0). It triggered while a stock was still falling toward support — caught the knife. Replaced 2026-04 with the bounce rule above. `ma_slope`/`trending_down` no longer appear in any API response; the MA10 line is still rendered on the chart for visual context only.

## Picks scoring (five modes — canonical in `api/services.py`)

Five independent screeners — see `api/services.py` for the full scoring implementation.

| Mode | Function | Endpoint | market cap | Weights | Tag |
|---|---|---|---|---|---|
| 波段回檔 (Swing) | `weekly_picks` | `/api/picks` | ≥100 億 | fund 0.4 / tech 0.3 / chips 0.3 | 75 / 60 / 60 |
| 核心價值 (Core-Value) | `weekly_core_picks` | `/api/picks/core` | ≥1000 億 | fund 0.5 / val 0.3 / tech 0.2 + ETF +20 | 75 / 60 / 60 |
| 核心成長 (Core-Growth) | `weekly_growth_picks` | `/api/picks/growth` | ≥500 億 | fund 0.4 / val 0.4 / tech 0.2 | 75 / 60 / 60 |
| 強勢創高 (Breakout) | `weekly_breakout_picks` | `/api/picks/breakout` | ≥100 億 | fund 0.4 / tech 0.3 / chips 0.3 | 85 / 70 / 70 |
| 初升成長 (Emerging) | `weekly_emerging_picks` | `/api/picks/emerging` | 50–500 億 | fund 0.4 / val 0.35 / tech 0.25 + chips +15 | 80 / 60 / 55 |

**初升成長 (Emerging，2026-06)**：抓「小中型 + 基本面剛轉強加速 + 估值還沒 re-rate + 股價剛起漲未過熱」的早期成長，補前四模式因市值門檻 + 估值紀律看不到的缺口（catch 8358 在 500億、還便宜、還沒噴的階段）。獨有：**市值上限 500 億**（≥500 億交給 Core-Growth）、**排除金融股**（保險/銀行波動獲利讓 PEG 失真）、PEG 低基期 cap 時最高只給 +30、技術面要「未過熱」（距 12M 高 10–40% + 4 週漲 0–30%，刻意跟 Breakout 創高相反）。helper：`_score_emerging_fund/valuation/tech` + `_build_emerging_reasons` + `_score_emerging_for_code`。

**Naming quirk**：endpoint `/api/picks` 與 `score_stock` response 的 `momentum` key 都保留向後相容，但 2026-05 起底層完全是波段回檔哲學（不含殖利率 / FCF / 強勢位階等舊版動能因子），跟字面上的「動能」已無關。前端 UI 文案都已換成「波段回檔」。helper 函數叫 `_score_swing_fund/tech/chips` + `_build_swing_reasons`。

Single-stock查分（不限 universe）：`score_stock` returns all five (`{momentum, core_value, core_growth, breakout, emerging}` + a backward-compat `core` alias mirroring core_value). 每個模式帶 `in_universe`（該檔市值是否落在該模式的 universe 區間，emerging 是 50–500 億）。 The `_compute_momentum_top25_threshold(conn)` helper is shared between Core-Growth (which gates "top 25% 4w 動能") and `watchlist_dashboard` (which precomputes once and passes to per-row `score_stock` calls to avoid N× universe scans).

**Core-Value v2 (2026-05)** 4 大引擎：
- **雙引擎財務面**：`_is_financial(industry)` 分流 — 工業股走 `_score_core_fund`（ROE 8% / 3M YoY / 負債比 / FCF / TTM 淨利 各 +20），金融股走 `_score_core_fin_fund`（ROE 10% +40 / ROA > 0.5% +30 / 3M YoY +15 / TTM 淨利 +15）。`details.fundamental.engine` 帶 routing 結果。
- **Value-Trap Veto**：yoy_3m < 0 且 yoy_1m < 0 → 自身歷史 90 分（殖利率 + PER + PBR）全歸 0，避免景氣循環股主跌段的「假高息陷阱」。peer rank 不受影響。
- **技術面收緊**：距 12M 高 <25% (was <35%)、收>MA20 + MA20 五日斜率走平或向上 (was 收>MA60)、距 12M 低 >10% (was >20%)。
- **ETF chips bonus +20**：殖利率 ≥ 4% + (投信 2w net > 0 OR 投信連買 ≥ 3 日) → +20 直接加到 weighted total (cap 100)，**不污染 3 維度**。設計動機：tag 要求每維 ≥ 60，bonus 塞進 valuation 會掩蓋估值不及格、誤發 strong tag。

**波段回檔 vs 強勢創高** 容易混淆（兩者同 universe 100 億 + 同 weight 0.4/0.3/0.3）：
- 波段回檔：**左側交易**，距 12M 高在 10–25% 健康回檔、量縮、bouncing / 近低 / MA60±3% 支撐區、外資未連賣 5 日。chips 計入 dealer。
- 強勢創高：**右側交易**，距 12M 高 < 5% 含創新高、爆量（5d 均量 > 20d ×1.5）、5 日急買集中度。chips 剔除 dealer 提升純度。
- 兩者位階互補（< 5% Breakout / 5–10% 都不算 / 10–25% Swing / > 25% 都不算），量能要求相反。

**Core-Growth 防護網（2026-05，SPEC §13.3 / 13.4）**：
- PEG **數學防呆**：最終成長率 ≤ 0 → PEG 0 分。
- PEG **商業防呆 (OpInc 否決)**：EPS fallback 失敗 + fallback 2 OpInc YoY < 0 → PEG 0 分，且不再 fallback 3。避免「降價搶單假成長」代工廠。
- PEG **超低基期防呆**：成長率先 `min(rate, 100)` cap 後才算 PEG。避免 EPS 0.05 → 2.00 (+3900% YoY) 這種轉機股無腦拿滿 40 分。details 帶 `growth_rate_capped=true`。
- Capex 改用 **TTM YoY** 而非單季 YoY，平滑掉「Q1 蓋廠 / Q2 沒花錢」塊狀現金流雜訊。需要 ≥ 8 季資料。
- Capex **處分資產防呆**：FinMind `PropertyAndPlantAndEquipment` 是 net（購買 − 處分）；正值期視為 0（不是 `abs()`）。避免衰退靠賣廠房求生的公司在 `abs()` 後看起來 Capex 暴增虛拿 30 分。
- OCF / TTM 淨利 **時間軸對齊**：兩 series 入庫時點在財報季可能差一季，TTM 視窗先對齊到「兩者都有的最新共同季」再各取 4 季。ROE 不影響（`_financial_health` 內建對齊）。
- 籌碼 **veto**（在 `_strength_tag` 之後 override）：外資連賣 ≥ 5 日 + 4 週 −0.5% 流通量 → tag 上限 watch；同時跌破 MA60 → ref。response 帶 `tag_base` 供前端對照。
- Tech **divergence bonus (+20)**：距 12M 高 ∈ [15%, 25%) + 收盤在 MA60 ±3% + 外資+投信 2 週 net buy > 0 → 抓「散戶恐慌殺盤、大戶低檔承接」的右側洗盤結束點。
- **per_latest 滯後 / +1SD guard**：`weekly_growth_picks` bulk path 不能在 SQL 加 `AND per > 0`（否則虧損股最新一日整列被濾掉、per_latest 卡在數週前的舊正值）；改在 Python 拆 per_hist（正值 only）/ per_latest（永遠最新）。`_score_growth_valuation` PE +1SD 加 `per_now > 0` guard，否則虧損股 FinMind PER 存 0、`0 <= ceiling` 永遠為 true，會送 +30。
- **核心價值 percentile 過濾**：`weekly_core_picks` + `score_stock` 自身 24M PER / PBR percentile 都要 `> 0` 過濾（同業 `_compute_peer_ranks_bulk` 那邊本來就有）。
- **自身歷史 percentile 最小樣本 120 天**（`MIN_SELF_PCTL_SAMPLES` / `_self_history_percentile`，2026-09-08）：低於半年的資料算「24M 區間位階」只是把幾天幾乎相同的數字排序，位階純屬雜訊，而下游會據此發「PER 在 24M 區間下 1/4 → +30」。擴大 `per_pbr` scope 時暴露（新納入的股票當天只有 15 天歷史），但**不是擴 scope 造成的** —— 既有股票剛跨進 universe、或新上市不久時本來就會中（實測有 12 檔有價格資料但 PER 歷史 < 120 天，多為 78xx 系列的近期 IPO）。**只用於「跟自己的過去比」**；跨股票的同儕 PR 走 `_percentile` + `PEER_MIN_N=5`，兩者意義與量級都不同，別混用。

**Core-Growth known gap (2026-05):** FinMind `taiwan_stock_financial_statement` doesn't split R&D out of `OperatingExpenses` for Taiwan stocks. The original spec's "研發費用率前 50% +10" lives merged into Capex YoY (+30 instead of +20). If a future R&D source is added (TWSE XBRL etc.), see `_score_growth_valuation` to split it back.

## Reference info (NOT signal-gating)

The signal table and stock-detail page surface several extra columns / panels that are **purely informational**:

- **量增** (`volume_confirms`): see above.
- **法人** (`institutional`): in `analyze`, summed over `bounce_lookback_days` — `foreign_sum`, `trust_sum`, `dealer_sum`, `total_sum` (張) plus `foreign_streak` (consecutive net-buy days from latest, signed). On the stock-detail page, `institutional.days[]` provides the full daily series for the stacked bar chart.
- **估值** (`valuation`, stock-detail only): `latest` PER/PBR/dividend_yield + `range` over `lookback_months` + full `days[]` series + `peer`（同產業中位數 / p25 / p75 / self_rank / vs_median_pct，PER + PBR + 殖利率 各一份）。
- **體質** (`health`, stock-detail only): ROE / ROA / debt_ratio / FCF / `is_financial` flag. `_financial_health` in `services.py`. ROE/ROA use **trailing 4-quarter sum** of `IncomeAfterTaxes` (single-quarter values; see quirk below) ÷ latest balance-sheet equity/assets. **金融股 fallback**：`IncomeAfterTax`（單數）= `IncomeAfterTaxes`（複數）。FCF = `CashFlowsFromOperatingActivities + PropertyAndPlantAndEquipment` (CapEx is stored negative). `fcf_period` is `"年度"` when latest quarter month=12, otherwise `"YTD {n}M"`. **金融股的負債比設為 None**（金融機構存款本就是負債，跟工業股不可比）。
- **法說會** (`ConferencePanel`, 觀察清單儀表板): three sections（即將舉行 / 待補資料 / 已完成），背後是 `/api/conferences`。Admin 可上傳 PDF（pdfplumber + Gemini 摘要），所有人可看摘要。
- **現金品質提示 + 跨模式 veto** (`ocf`, 2026-06): `_ocf_quality(conn, code)` 近 4 季 TTM **營業現金流 vs 稅後淨利**（`_ttm_ocf_income` 對齊兩 series 最新共同季）。`severe`（OCF≤0 但淨利>0 → 賺帳面不賺現金）/ `weak`（`ocf_to_net < 0.5`）/ 無。排除結構性負 OCF 產業（金融 / 建材營造 / 電子通路 / 租賃）。前端 `OcfBadge`。**這個會影響評分**（非純提示）：`_apply_ocf_veto` 在五模式 picks + `score_stock` 把 `severe` 的 **strong 降為 watch**（補「賺帳面不賺現金在各模式都沒被 strong 推薦」，原本只有核心成長 fund 維度獎勵 OCF>淨利）；`weak` 僅 badge 不 veto。
- **業外/一次性獲利提示** (`nonop`, 2026-06，個股頁 + 查分卡): `_nonop_earnings(conn, code)` in `services.py`。近 4 季 TTM **營業利益 vs 稅後淨利**:`pure`（營業利益≤0 但淨利>0 → 獲利全來自業外/處分/匯兌,最不可持續）/ `high`（`op_to_net < 0.5`,本業 < 半數淨利）/ 無。金融股排除(`_is_financial`,業外/投資收益是其本業)。前端 `NonOpBadge`,tooltip 提醒「控股/轉投資公司屬正常,否則留意一次性灌 EPS」。**純提示、不影響評分**。陷阱:稅後淨利含業外 → 模型用淨利會被「假便宜 PER」騙。**2026-10 補兩件事**:(a) 第三個 level `spike` = 近 4 季判定沒過、但**最近一季**業外佔稅前 > 30%(`_NONOP_QUARTER_SHARE_WARN`,與年化 PER 警示共用門檻)—— TTM 會把單季一次性處分利益攤薄到看不見,3037 欣興 op/net=0.53 剛好躲過 0.5 門檻、但 2026Q2 業外佔 57%;全市場多標約 81 檔。(b) 回傳 `quarters`(近 4 季 本業/業外/稅前 億 + 業外佔稅前)、`ttm_nonop_share`,**不論是否 flagged 都回**,個股頁體質 panel 的 `NonOpBreakdown` 常駐顯示;季財報表多「業外損益 / 稅前淨利 / 業外佔稅前」三列;三層聯動 tooltip 帶業外 %。業外一律用 `_nonop_split` = 稅前 − 營業利益(不用 FinMind `TotalNonoperatingIncomeAndExpense`,因為 `financials_prelim` 沒那欄)。**單位坑**:`ttm_op_b`/`ocf_ttm_b` 等 `_b` 欄是**十億**,前端 badge 原本直接標「億」少了 10 倍(已修);新欄位一律用 `_yi`(億)。
- **近期年化 PER** (`valuation.annualized`, 2026-08，個股頁估值 panel): `_annualized_per(conn, code, industry)` in `services.py`。把 `financials_quarterly` 的**單季 EPS** 年化當分母，回三個口徑並排：`ttm`（近4季，等同 `per_pbr_daily.per` 的口徑）/ `q2`（近2季×2）/ `q1`（近1季×4）。**存在理由**：trailing PER 分母含一年前的舊獲利，對獲利陡升的公司系統性判貴 —— 實證 3037 欣興 2026Q2（毛利率一年內 13.1%→24.8%）trailing 64.6 倍、近1季年化只有 29.6 倍，而核心成長模式只給它 watch，估值維度就是被 trailing 拖累的。**不是 forward P/E**（沒有賣方預估數字，這只是「最近一季獲利延續一整年」的假設），所以**純對照、不影響評分**。反向陷阱：年化會把單季一次性業外放大 4 倍 → 一律附帶「最近一季業外佔稅前 > 30%」警示（`_ANNUALIZED_NONOP_WARN`，3037 那季 57% 就被標了）；金融股不算業外佔比（比照 `_nonop_earnings`）。年化 EPS ≤ 0 時 `per` 回 None，前端顯示「虧損」而非破折號 —— 那正是 trailing 最會騙人的情境（4123：TTM 還有 23.9 倍看似便宜，近兩季其實已在虧）。前端 `AnnualizedPerLine`。
- **景氣循環提示** (`cyclical`, 2026-06，個股頁 + 查分卡): `_cyclical_position(conn, code)` in `services.py`。primary tag 在 `CYCLICAL_TAGS`（記憶體/面板/鋼鐵/塑化/化工/水泥/海運/被動元件/LED/橡膠輪胎/造紙/紡織/半導體材料）才算循環股；用**自身近 ~16 季毛利率百分位**判 `position`：`peak`（≥80 百分位→毛利歷史高檔，低 PER 是循環陷阱，南亞科/創見案例）/ `trough`（≤20→低檔，可能逆勢佈局，如海運運價低點）/ `mid` / `null`（< 8 季資料）。前端 `CyclicalBadge`。**純提示、不影響評分**（補 Value-Trap Veto 只防下行段、防不了峰值的盲點）。要調族群清單改 `CYCLICAL_TAGS`。

These are deliberately **not** gates so the user can see context without losing signals. Promote one to a gate only after enough usage shows the correlation matters.
