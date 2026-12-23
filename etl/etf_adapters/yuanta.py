"""元大投信（yuantaetfs.com）ETF 持股 adapter。

跟群益不同，元大**沒有可用的 JSON API**（`etfapi.yuantaetfs.com` 那支 GetProductInformation
從外部打會回 ResultCode 1），也沒有 CSV/Excel 下載（檔案下載頁只有 PDF 公開說明書）。
持股是 server-render 進頁面的 `window.__NUXT__`，所以走 `etl/etf_adapters/nuxt.py` 的
純 Python 解析（不綁瀏覽器 / node —— 理由見該模組 docstring）。

payload 位置：
    FundWeights.StockWeights[] {code, name, ename, weights(%), qty}
    FundWeights.Summary       {fundsize, stkvalues, futvalues, etfvalues, bndvalues}
    trandate                  部位基準日 'YYYYMMDD'（純台股基金沒有 InvestArea 時用它）
    InvestArea[]              國別/現金比重（海外基金才有；含 TRAN_DATE）

現金：payload 沒有直接給金額，用 fundsize − (stk+fut+etf+bnd) 推算。實測與頁面
「非商品資產」及 InvestArea 的現金 HOLD_RTO 一致（00990A：4.89%）。

**注意事項**
1. `code` 可能是外國代號（'AMD US' / '5706 JP'）—— 00990A 是全球型，持有美日德韓股。
   照原樣存，由讀取端決定要不要只看台股（穿透式曝險只 join 得到台股）。
2. **槓桿型（00631L）的 StockWeights 會嚴重誤導**：它主要部位是期貨（實測
   futvalues 4,134 億 vs stkvalues 1,038 億），股票只有 1 筆。呼叫端要看
   `EtfSnapshot.nav` 與股票合計權重自行判斷，不要把它當一般持股型 ETF。

涵蓋家庭持股：0050 / 0056 / 00713 / 00940 / 00990A / 00631L（6 檔，最多的一家）。
"""
from __future__ import annotations

import re
from typing import Optional

import requests

from etl.etf_adapters.base import EtfHolding, EtfSnapshot
from etl.etf_adapters.nuxt import js_object_to_python, parse_nuxt, pick

PAGE = "https://www.yuantaetfs.com/product/detail/{code}/ratio"
TIMEOUT = 30
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

# 從任一產品頁的 payload 就能撈到全部 54 檔的代號，不需要維護靜態清單
_SEED_CODE = "0050"
_STK_CD_RE = re.compile(r'STK_CD\s*:\s*("([^"]*)"|[A-Za-z_$][\w$]*)')


def _ymd(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    s = str(s).strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return None


class YuantaAdapter:
    name = "yuanta"

    def __init__(self) -> None:
        self._codes: Optional[dict[str, str]] = None

    def _get_page(self, code: str) -> str:
        r = requests.get(PAGE.format(code=code), headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        return r.text

    def supported_codes(self) -> dict[str, str]:
        if self._codes is None:
            html = self._get_page(_SEED_CODE)
            parsed = parse_nuxt(html)
            vm = parsed["varmap"]
            found: set[str] = set()
            for m in _STK_CD_RE.finditer(parsed["body"]):
                tok = m.group(1)
                val = m.group(2) if tok.startswith('"') else vm.get(tok)
                if isinstance(val, str) and val.strip():
                    found.add(val.strip())
            # 元大用證券代號直接當 URL path，不需要內部 id
            self._codes = {c: c for c in found}
        return self._codes

    def fetch(self, etf_code: str) -> Optional[EtfSnapshot]:
        html = self._get_page(etf_code)
        parsed = parse_nuxt(html)
        body, vm = parsed["body"], parsed["varmap"]

        raw_sw = pick(body, "StockWeights")
        if not raw_sw:
            return None
        stocks = js_object_to_python(raw_sw, vm) or []

        summary = {}
        raw_sum = pick(body, "Summary")
        if raw_sum:
            summary = js_object_to_python(raw_sum, vm) or {}

        # 部位基準日：優先 trandate，退回 InvestArea 的 TRAN_DATE
        date = None
        m = re.search(r"(?<![\w$])trandate\s*:\s*(\"([^\"]*)\"|[A-Za-z_$][\w$]*)", body)
        if m:
            tok = m.group(1)
            date = _ymd(m.group(2) if tok.startswith('"') else vm.get(tok))
        if not date:
            raw_ia = pick(body, "InvestArea")
            if raw_ia:
                ia = js_object_to_python(raw_ia, vm) or []
                if ia:
                    date = _ymd(ia[0].get("TRAN_DATE"))
        if not date:
            return None

        nav = summary.get("fundsize")
        invested = sum(
            summary.get(k) or 0
            for k in ("stkvalues", "futvalues", "etfvalues", "bndvalues")
        )
        # payload 不直接給現金 → 用 淨值 − 已投資部位 推算。
        # 實測 00990A 得 4.89%，與該頁 InvestArea 的現金 HOLD_RTO 完全一致；
        # 0050 得 ~0%（殘差幾乎都是 futvalues），也對得上頁面的 99.74%/0.26%。
        #
        # 但**槓桿型會失效**：00631L 的 futvalues 是期貨「名目」金額（4,134 億）而非
        # 實際投入資本，遠大於淨值（2,584 億），相減會得到 -100% 這種沒有意義的數字。
        # 這種情況回 None —— 寧可沒有數字，也不要在 UI 上顯示一個假的現金比重。
        cash = (nav - invested) if nav else None
        if cash is not None and cash < 0:
            cash = None

        holdings = [
            EtfHolding(
                stock_no=str(s.get("code") or "").strip(),
                stock_name=(s.get("name") or "").strip() or None,
                weight=s.get("weights"),
                shares=s.get("qty"),
            )
            for s in stocks
            if str(s.get("code") or "").strip()
        ]

        return EtfSnapshot(
            etf_code=etf_code,
            date=date,
            pcf_date=None,          # 元大頁面不提供 PCF 生效日
            nav=nav,
            total_units=None,       # 這頁的 payload 沒有；不硬湊
            cash=cash,
            holdings=holdings,
            adapter=self.name,
        )
