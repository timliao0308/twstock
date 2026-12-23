# 決議流水帳

每次討論完做了什麼決定、為什麼、後續可能怎麼改。

格式：
```
## YYYY-MM-DD — 標題
- **決定**：…
- **理由**：…
- **替代方案（沒採用）**：…
- **後續**：…
```

---

## 2026-05-05 — 總經頁從單一 VIX 擴成 5 指標 + 風險儀表板 + 美元強度疊圖

- **決定**：
  - `etl/update_macro.py::SERIES_SPEC` 加 4 檔 → US10Y / DXY / USDTWD / USDJPY，全用 yfinance。
  - MacroPage 由單一 VIX 改成「風險儀表板（VIX × US10Y）+ VIX 圖 + US10Y 圖 + 美元強度疊圖（DXY × USDTWD 雙 Y 軸）+ USDJPY 圖」。
  - 每個 panel 標題旁放 `?` 按鈕，預設收起說明，點開展開。
  - 5 個指標**全部留作 info、不 gate signal**。
- **理由**：
  - yfinance 已用，無需多接 FRED 增加複雜度（ticker 都齊、免 token）。
  - 兩維象限（VIX × 10Y）比單看 VIX 能分辨「哪一種下跌」，對選股有實際區分意義。
  - DXY 對台股投資人不夠 — TWD 不在 DXY 籃子裡，要自己算 USDTWD divergence 才看得到台灣特定資金面。
  - 「先 info、用過再升格 gate」是 開發筆記 的既定方針，沿用。
- **替代方案（沒採用）**：
  - **FRED API**：要 token + 多一個 provider，目前需要的指標 yfinance 都有，等真要 CPI/Fed Funds 再說。
  - **JPY/TWD 交叉率單獨抓**：用 USDTWD / USDJPY 算就好，少一檔 ticker、少一條失敗路徑。
  - **USDJPY 跟 DXY 合併**：JPY 有自己的故事（BOJ、carry trade），跟 DXY 常脫鉤，合併會混淆。
  - **把 PE 解釋寫進 UI 的 `?` tooltip**：試過後覺得太亂，改寫進 `docs/macro/pe-vs-yield.md` + 開發筆記。
- **後續**：
  - 看一陣子後決定要不要把某個總經訊號升格為 signal gate（候選：「⚠️ 股債雙壓」時整體打折扣 / 「台幣額外弱勢」時減持外資敏感標的）。
  - 是否要增加 1M / 3M 短期 divergence 視角。
  - 是否在個股頁加 PE 視覺提示（PE 在 12M 高檔時紅字）。

---

## 模板（複製用）

```markdown
## YYYY-MM-DD — 標題

- **決定**：
- **理由**：
- **替代方案（沒採用）**：
- **後續**：
```
