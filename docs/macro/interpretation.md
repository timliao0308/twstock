# 總經頁判讀說明


## Macro page interpretation notes

The 總經 page (`web/src/pages/MacroPage.tsx`) shows VIX / US10Y / DXY / USDTWD / USDJPY plus a top "風險儀表板" combining VIX × US10Y. Series live in `macro_daily` (key, date, value); series keys are defined in `etl/update_macro.py::SERIES_SPEC`.

> **Deep notes & decision log:** `docs/macro/` — risk-dashboard推導 / dollar-strength推導 / PE-vs-yield 數學 / 決議流水帳。開發筆記 只放程式直接用到的規則，討論結果寫在那邊。

**Risk dashboard combined signal — the four states (and what they mean for stock picking):**

| State | Trigger | Meaning |
|---|---|---|
| 🟢 風險偏好佳 | VIX<20 + 10Y in bottom 60% of 12M range | Friendly liquidity; default risk-on. |
| 🟡 估值壓力 | VIX<20 + 10Y in top 40% of 12M range | Market calm but discount rate elevated → high-PE names quietly compress. |
| 🟡 純避險 | VIX≥20 + 10Y in bottom 40% of 12M range | Risk-off, money flowing into bonds; classic flight-to-safety. |
| ⚠️ 股債雙壓 | VIX≥20 + 10Y in top 40% of 12M range | Stocks AND bonds selling off; the dangerous combo. |

**Why "估值壓力" specifically warns about high-PE positions:** stock fair value ≈ Σ(future earnings) / discount rate. The risk-free leg of the discount rate is the US 10Y yield, so when 10Y rises, fair value falls. The hit is **larger for higher-PE stocks** because their price reflects earnings far in the future — those distant cashflows get discounted more times, so a small yield move multiplies into a big price hit. Rough sensitivity guide:

- PE < 12 (金融、傳產、原物料): barely affected
- PE 15–25 (台積、聯電、鴻海等大型權值): mild compression
- PE > 30 (AI 概念、生技、未獲利成長股): significant hit
- PE > 50 / 未獲利: severe

When the dashboard shows 🟡 估值壓力, check the stock-detail "估值" panel (PER) on existing positions — the broad index may still look calm while high-PE names are already correcting. This does **not** currently gate the signal; it's a manual portfolio-review prompt.

**Dollar-strength panel (DXY × USDTWD overlay):** dual-Y-axis chart that overlays DXY (left axis, broad USD strength) and USDTWD (right axis, TWD weakness). The panel computes a divergence = `pct_change_12M(USDTWD) − pct_change_12M(DXY)`:

| Divergence | Label | Meaning |
|---|---|---|
| > +1pp | ⚠️ 台幣額外弱勢 | TWD depreciating *more* than the broad USD is strengthening → likely foreign capital outflow on top of pure USD-strength → 股匯雙殺 risk |
| −1pp ~ +1pp | 🟡 同步 | TWD moves track DXY; pure USD-driven, no idiosyncratic TWD pressure |
| < −1pp | 🟢 台幣相對抗跌 | TWD weaker by less than DXY's gain → exports doing well or CBC intervention; foreign-flow pressure is mild |

Why DXY alone is not enough for Taiwan investors: DXY is dollar-vs-basket (EUR/JPY/GBP/CAD/SEK/CHF); TWD isn't in it. So DXY tells you about USD globally, but USDTWD tells you about Taiwan-specific capital flows. The divergence is the Taiwan-specific signal — the part of TWD's move that *isn't* explained by general USD strength.

**USDJPY** is shown as a standalone panel because JPY has four independent stories that decouple from DXY:
1. **Safe-haven currency** — JPY spikes on global risk events (2008 / 2011 / 2020 / 2024-08-05). USDJPY dropping > 2% in a day is a strong risk-off warning that typically hits Taiwan stocks the same day.
2. **Carry-trade bellwether** — JPY is the world's cheapest funding currency; when USDJPY reverses (yen strengthens), forced unwinding cascades through global risk assets. The 2024-08-05 sell-off was a textbook case.
3. **Inverse correlation with Nikkei** — Japanese exporters (Toyota, Tokyo Electron etc.) benefit when JPY weakens; Nikkei tends to track Taiwan via the semi supply chain, so USDJPY → Nikkei → Taiwan is a common transmission.
4. **High correlation with US10Y** — driven by US-Japan yield differential. Useful cross-check: US10Y + USDJPY both falling → genuine flight-to-safety.

Deeper notes (with historical cases, watch signals, application scenarios): `docs/macro/yen-as-risk-gauge.md`.
