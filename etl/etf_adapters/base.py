"""ETF 持股 adapter 的共用型別與協定。

為什麼要 adapter 層：ETF 成分沒有任何一個統一來源（實測 2026-08 — FinMind 沒有這個
dataset、TWSE OpenAPI 只有基金基本資料、ETFortune 頁面只給股價/規模/淨值）。法規強制
揭露的地方是**各投信自己的官網**，而每家的形式都不同：

    群益 capital  POST JSON API，最乾淨（已實測純 HTTP 可行，不需瀏覽器）
    元大 yuanta   獨立 API host etfapi.yuantaetfs.com
    復華 fhtrust  站內 /api/*
    統一 uni      server-render HTML，需要解 DOM

所以每家一個 adapter，全部吐同一組 dataclass 給 ETL 落地。新增一家只要實作
`EtfAdapter` 並註冊到 `etl/etf_adapters/__init__.py` 的 ADAPTERS。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol


@dataclass
class EtfHolding:
    stock_no: str
    stock_name: Optional[str]
    weight: Optional[float]      # 佔基金淨值 %
    shares: Optional[float]      # 股數


@dataclass
class EtfSnapshot:
    """一檔 ETF 某一天的完整持股。

    **date 的語意在所有 adapter 必須一致 = 「部位基準日」**（持股反映哪一天收盤的
    狀態），否則穿透式曝險把多檔 ETF join 起來時會對到不同日子。各家欄位對應：

        群益  pcf.date2（淨值基準日）  ← 不是 date1，date1 是 PCF 生效日
        元大  trandate / InvestArea.TRAN_DATE（頁面顯示的「交易日期」）

    `pcf_date`（PCF 生效日 = 這份籃子供哪一天申購買回用）只有部分投信提供，純記錄。

    **注意 date 會跨投信、甚至同投信跨基金差一天**：各檔 ETF 的 PCF 更新時點不同
    （實測 2026-08-03 元大同一天：00713/00631L 已標 08-03，0050/0056/00940 還是
    07-31）。所以讀取端要用「每檔各自的 MAX(date)」，**不要求所有 ETF 對到同一天**，
    否則會系統性漏掉當天還沒更新的基金。
    """
    etf_code: str
    date: str                    # 部位基準日 YYYY-MM-DD（跨 adapter 一致）
    pcf_date: Optional[str] = None       # PCF 生效日（通常是 date 的下一個交易日）
    nav: Optional[float] = None          # 基金淨資產總額（元）
    total_units: Optional[float] = None  # 已發行受益權單位總數
    cash: Optional[float] = None         # 現金（元）
    holdings: list[EtfHolding] = field(default_factory=list)
    adapter: str = ""

    @property
    def stock_weight_pct(self) -> Optional[float]:
        ws = [h.weight for h in self.holdings if h.weight is not None]
        return round(sum(ws), 4) if ws else None

    @property
    def cash_pct(self) -> Optional[float]:
        if self.cash is None or not self.nav:
            return None
        return round(self.cash / self.nav * 100, 4)


class EtfAdapter(Protocol):
    """一家投信一個 adapter。"""

    name: str

    def supported_codes(self) -> dict[str, str]:
        """回傳 {ETF 證券代號: 該投信內部 id}。允許打網路（結果由 caller 快取）。"""
        ...

    def fetch(self, etf_code: str) -> Optional[EtfSnapshot]:
        """抓一檔的最新 PCF。查無資料回 None；網路/解析錯誤 raise 讓 caller 記 failed。"""
        ...
