"""ETF 持股 adapter registry。

新增一家投信：實作 `base.EtfAdapter`（`name` / `supported_codes()` / `fetch()`），
然後把 instance 加進 ADAPTERS。ETL 會自動用 `supported_codes()` 決定哪些代號歸誰，
不需要在別處維護第二份對照表。

目前狀態（2026-08）:
    capital  群益  ✅ 已上線（純 HTTP JSON API）— 涵蓋 00992A / 00919
    yuanta   元大  ✅ 已上線（Nuxt SSR payload 解析）— 涵蓋 0050/0056/00713/00940/00990A/00631L
    fhtrust  復華  ❌ **查不到個股持股**。`/api/ETFPcf?fundID=ETF23&pcfDate=…` 是對的端點
                     （參數叫 pcfDate 不是 qDate），但回傳的股票籃 `result` 一律是空陣列
                     ——00991A(主動) 與 00929(被動) 三個日期實測皆然，看來是純現金申購
                     買回、PCF 不含一籃子股票。`/api/assets` 只有資產類別彙總
                     （股票總市值 / 現金餘額），沒有個股。要做得另尋管道（投資月報 PDF
                     或公開說明書），成本高很多。
    uni      統一  ✅ 已上線（POST JSON API，民國年日期）— 涵蓋 00981A
    cathay   國泰  ❌ **找不到資料端點**。官網對 WebFetch 回 403；用瀏覽器 UA 抓
                     `funds/etf/pcf.aspx?fc=AD` 有 200/1MB 但內容不含任何個股，頁面也
                     解不出基金選單或 ajax/ashx 端點。需要更深入逆向才做得動。
"""
from __future__ import annotations

from etl.etf_adapters.base import EtfAdapter, EtfHolding, EtfSnapshot
from etl.etf_adapters.capital import CapitalAdapter
from etl.etf_adapters.uni import UniAdapter
from etl.etf_adapters.yuanta import YuantaAdapter

ADAPTERS: list[EtfAdapter] = [
    CapitalAdapter(),
    YuantaAdapter(),
    UniAdapter(),
]


def resolve(etf_codes: list[str]) -> tuple[dict[str, EtfAdapter], list[str]]:
    """把代號分派給 adapter。

    回傳 ({代號: adapter}, 沒有任何 adapter 支援的代號)。
    每個 adapter 的 supported_codes() 只會被打一次（adapter 自己快取）。
    """
    assigned: dict[str, EtfAdapter] = {}
    for ad in ADAPTERS:
        try:
            supported = ad.supported_codes()
        except Exception as e:  # noqa: BLE001 — 一家掛掉不該讓其他家整批失敗
            print(f"  [{ad.name}] supported_codes 失敗，跳過: {e}")
            continue
        for c in etf_codes:
            if c not in assigned and c in supported:
                assigned[c] = ad
    unsupported = [c for c in etf_codes if c not in assigned]
    return assigned, unsupported


__all__ = ["ADAPTERS", "resolve", "EtfAdapter", "EtfHolding", "EtfSnapshot"]
