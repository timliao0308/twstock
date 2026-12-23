# 總經面 — Domain Knowhow 筆記

這個資料夾收錄總經相關的「**為什麼這樣判讀**」、「**討論結果**」、「**決議記錄**」。

跟 `開發筆記` 的分工：
- `開發筆記` 只放程式碼會直接用到的規則（門檻、公式、quirk、訊號邏輯）。
- `docs/macro/` 放推導過程、實例、討論共識、未來想法 — 不影響程式但對判讀有用的東西。

## 目錄

| 檔案 | 主題 |
|---|---|
| [risk-dashboard.md](risk-dashboard.md) | VIX × US10Y 風險儀表板：4 種狀態的詳細推導、歷史案例、邊界情況 |
| [dollar-strength.md](dollar-strength.md) | DXY × USDTWD divergence：為什麼 DXY 不夠、台灣資金流訊號 |
| [yen-as-risk-gauge.md](yen-as-risk-gauge.md) | 日圓的四條故事線：避險貨幣、carry trade、日經反向、BOJ 政策 |
| [pe-vs-yield.md](pe-vs-yield.md) | 折現率敏感度：殖利率 ↔ PE 的數學關係、PE 區間敏感度、台股實例 |
| [decisions.md](decisions.md) | 每次討論後的決議流水帳（日期 + 結論 + 理由 + 後續） |

## 寫筆記的指引

- **以「為什麼」為主，不寫「是什麼」。** 「是什麼」翻 開發筆記 或 codebase 就有了。
- **記錄反例。** 訊號什麼時候會誤判、什麼情境下要忽略。
- **記錄想過但放棄的方案。** 半年後常會被自己重新發明，留個 breadcrumb。
- **每個結論盡量綁時間。** 市場行為會變，2026-04 的判讀邏輯到 2027-04 可能要重檢。
- **指向程式碼。** 提到判斷邏輯時，附上 `web/src/pages/MacroPage.tsx::combinedRiskSignal` 之類的錨，方便對照。
