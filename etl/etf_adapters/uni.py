"""統一投信（ezmoney.com.tw）ETF 持股 adapter。

乾淨的 POST JSON API（純 HTTP 可行，不需瀏覽器）：

    POST /ETF/Transaction/GetPCF
    body {"fundCode": "49YTW", "date": "115/08/04", "specificDate": false}
    → pcf[]   PCFCode/Amount 的 key-value 清單（NAV / OUT_UNIT / P_UNIT …）
      asset[] AssetCode 'ST'(股票) / 'GD'(期貨名目本金)，各自帶 Details[]
              Details: {DetailCode 代號, DetailName 名稱, Share 股數, NavRate 權重%, Amount 金額}
      fund    {sStockCode…, sStockNo: '00981A'}  ← 內部 fundCode ↔ 證券代號

**日期是民國年格式**（`115/08/04`）。`specificDate: false` 時傳哪一天都回同一份最新
資料（實測 115/08/03 與 115/08/04 回傳完全相同），所以直接用今天。實際部位日期以
回傳的 `TranDate` 為準。

fundCode 對照表不在 PCF 頁的靜態 HTML（那頁的 select 是 JS 塞的），改從 ETF 首頁
`/ETF` 的連結解出來（`fundCode=49YTW` + 證券代號同時出現在同一段 HTML）。

**現金推算**：回傳沒有現金欄位。用 NAV − 股票市值，但**要排除「期貨(名目本金)」**
—— 那是名目金額不是投入資本（00981A 實測台指期 1,940 口名目 167 億，佔 NAV 5.6%，
把它算進去會低估現金）。所以這裡的 cash 實際語意是「現金及其他非股票部位（含期貨
保證金）」，比群益/元大那種純現金寬鬆一點。

涵蓋：00981A。
"""
from __future__ import annotations

import re
from datetime import date as _date
from typing import Optional

import requests

from etl.etf_adapters.base import EtfHolding, EtfSnapshot

BASE = "https://www.ezmoney.com.tw"
PCF_API = f"{BASE}/ETF/Transaction/GetPCF"
LIST_PAGE = f"{BASE}/ETF"
TIMEOUT = 30
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
    "Content-Type": "application/json",
    "Referer": f"{BASE}/ETF/Transaction/PCF",
}

# fundCode=49YTW ... 00981A 主動統一台股增長
_MAP_RE = re.compile(r"fundCode=([0-9]{2}YTW)[^>]*>\s*([0-9]{4,6}[A-Z]?)\s+([^<]{2,20})")

STOCK_ASSET = "ST"
NOTIONAL_ASSETS = {"GD"}   # 期貨(名目本金) —— 名目金額，不能當投入資本扣


def _roc_today() -> str:
    t = _date.today()
    return f"{t.year - 1911:03d}/{t.month:02d}/{t.day:02d}"


def _iso(s: Optional[str]) -> Optional[str]:
    """'2026-08-03T00:00:00' → '2026-08-03'。"""
    if not s:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", str(s))
    return m.group(0) if m else None


class UniAdapter:
    name = "uni"

    def __init__(self) -> None:
        self._codes: Optional[dict[str, str]] = None

    def supported_codes(self) -> dict[str, str]:
        if self._codes is None:
            r = requests.get(LIST_PAGE, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=TIMEOUT)
            r.raise_for_status()
            self._codes = {
                stock_no.strip(): fund_code
                for fund_code, stock_no, _name in _MAP_RE.findall(r.text)
            }
        return self._codes

    def fetch(self, etf_code: str) -> Optional[EtfSnapshot]:
        fund_code = self.supported_codes().get(etf_code)
        if not fund_code:
            return None

        r = requests.post(
            PCF_API,
            json={"fundCode": fund_code, "date": _roc_today(), "specificDate": False},
            headers=HEADERS,
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        data = r.json() or {}

        assets = data.get("asset") or []
        stock_block = next((a for a in assets if a.get("AssetCode") == STOCK_ASSET), None)
        if not stock_block:
            return None
        details = stock_block.get("Details") or []
        if not details:
            return None

        holdings = [
            EtfHolding(
                stock_no=str(d.get("DetailCode") or "").strip(),
                stock_name=(d.get("DetailName") or "").strip() or None,
                weight=d.get("NavRate"),
                shares=d.get("Share"),
            )
            for d in details
            if str(d.get("DetailCode") or "").strip()
        ]

        date = _iso(details[0].get("TranDate"))
        if not date:
            return None

        pcf_map = {
            x.get("PCFCode"): x.get("Amount")
            for x in (data.get("pcf") or [])
            if x.get("PCFCode")
        }
        nav = pcf_map.get("NAV")

        # 現金 = NAV − 股票 − 其他「實體」資產；期貨名目本金不扣（見 module docstring）
        non_notional = sum(
            (a.get("Value") or 0)
            for a in assets
            if a.get("AssetCode") not in NOTIONAL_ASSETS
        )
        cash = (nav - non_notional) if nav else None
        if cash is not None and cash < 0:
            cash = None

        return EtfSnapshot(
            etf_code=etf_code,
            date=date,
            pcf_date=_iso(details[0].get("PostDate")),
            nav=nav,
            total_units=pcf_map.get("OUT_UNIT"),
            cash=cash,
            holdings=holdings,
            adapter=self.name,
        )
