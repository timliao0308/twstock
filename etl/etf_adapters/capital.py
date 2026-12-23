"""群益投信（capitalfund.com.tw）ETF 持股 adapter。

實測 2026-08-03：純 HTTP 可行，不需要瀏覽器。兩支 POST JSON API：

    POST /CFWeb/api/etf/items    body {}                      → [{stockNo, fundNo, shortName}]
    POST /CFWeb/api/etf/buyback  body {"fundId": "500", "date": null}
        → data.pcf     {date1(PCF生效日), date2(淨值基準日), nav, totUnit, ...}
          data.stocks  [{stocNo, stocName, weight, share}]      ← 完整持股
          data.assets  [{asDesc: '現金'|'應收付證券款'|'應付贖回款', asMoney: 'TWD 3,982,902,001.00'}]
          data.bonds / futures / rps  （股票型 ETF 通常空陣列）

坑：body 的欄位名是 **fundId**（不是 fundNo，雖然 items API 回傳的欄位叫 fundNo）；
用錯會回 IIS 的 big5 編碼 500 錯誤頁而不是 JSON。

涵蓋：00992A、00919。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

import requests

from etl.etf_adapters.base import EtfHolding, EtfSnapshot

BASE = "https://www.capitalfund.com.tw/CFWeb/api"
TIMEOUT = 25
HEADERS = {
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.capitalfund.com.tw/etf/",
}


def _money(s: Optional[str]) -> Optional[float]:
    """'TWD 3,982,902,001.00' → 3982902001.0；'TWD -148,960,904.00' → 負數。"""
    if not s:
        return None
    m = re.search(r"-?[\d,]+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _date(s: Optional[str]) -> Optional[str]:
    """接受 '2026-08-03' 或 '2026/8/3 上午 12:00:00' → '2026-08-03'。"""
    if not s:
        return None
    s = s.strip()
    m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    try:
        return datetime(y, mo, d).date().isoformat()
    except ValueError:
        return None


class CapitalAdapter:
    name = "capital"

    def __init__(self) -> None:
        self._codes: Optional[dict[str, str]] = None

    def supported_codes(self) -> dict[str, str]:
        if self._codes is None:
            r = requests.post(f"{BASE}/etf/items", json={}, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            data = r.json().get("data") or []
            self._codes = {
                str(x["stockNo"]).strip(): str(x["fundNo"]).strip()
                for x in data
                if x.get("stockNo") and x.get("fundNo")
            }
        return self._codes

    def fetch(self, etf_code: str) -> Optional[EtfSnapshot]:
        fund_id = self.supported_codes().get(etf_code)
        if not fund_id:
            return None

        r = requests.post(
            f"{BASE}/etf/buyback",
            json={"fundId": fund_id, "date": None},   # 注意是 fundId，不是 fundNo
            headers=HEADERS,
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        data = (r.json() or {}).get("data") or {}
        pcf = data.get("pcf") or {}

        # date = 部位基準日（date2 淨值基準日），不是 date1。date1 是 PCF 生效日，
        # 通常是 date2 的下一個交易日；跨 adapter 對齊要用部位基準日（見 base.py）。
        date = _date(pcf.get("date2")) or _date(pcf.get("date1"))
        if not date:
            return None

        holdings: list[EtfHolding] = []
        for s in data.get("stocks") or []:
            code = str(s.get("stocNo") or "").strip()
            if not code:
                continue
            holdings.append(EtfHolding(
                stock_no=code,
                stock_name=(s.get("stocName") or "").strip() or None,
                weight=s.get("weight"),
                shares=s.get("share"),
            ))

        # assets 是 label/金額的自由文字列，用關鍵字挑現金那筆
        cash = None
        for a in data.get("assets") or []:
            if "現金" in (a.get("asDesc") or ""):
                cash = _money(a.get("asMoney"))
                break

        return EtfSnapshot(
            etf_code=etf_code,
            date=date,
            pcf_date=_date(pcf.get("date1")),
            nav=pcf.get("nav"),
            total_units=pcf.get("totUnit"),
            cash=cash,
            holdings=holdings,
            adapter=self.name,
        )
