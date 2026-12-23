"""把 FinMind taiwan_stock_info 給的 industry tag 正規化成單一名稱。

來源 quirk：FinMind 把 TWSE / TPEx 兩交易所**各自的官方分類名**直接灌進來。
TPEx 的命名習慣加「類」尾、有些跟 TWSE 用不同字（例：`金融業` vs `金融保險`），
還有錯字（`創新版` vs `創新板`）跟舊名（`觀光事業` 已併入 `觀光餐旅`）。

Peer 比較 / 分類顯示一定要先 normalize，不然同類別會被分散成 2-3 個小桶，
中位數 / 計數都失真。

Mapping 是 read-time normalizer 跟 ETL write-time normalizer 共用，所以
DB 跟 read 路徑保持一致。
"""
from __future__ import annotations

# Canonical name → list of TPEx / 舊名 / typo aliases
INDUSTRY_ALIASES: dict[str, list[str]] = {
    "數位雲端": ["數位雲端類"],
    "運動休閒": ["運動休閒類"],
    "居家生活": ["居家生活類"],
    "綠能環保": ["綠能環保類"],
    "其他電子業": ["其他電子類"],
    "金融保險": ["金融業"],
    "觀光餐旅": ["觀光事業"],          # 觀光事業是舊分類名，已併入觀光餐旅
    "創新板股票": ["創新版股票"],       # 創新「板」才是正字（TWSE 創新板）
}

# Build reverse lookup once at import time.
_NORMALIZE_MAP: dict[str, str] = {
    alias: canonical
    for canonical, aliases in INDUSTRY_ALIASES.items()
    for alias in aliases
}


def normalize(industry: str | None) -> str | None:
    """Map raw FinMind industry tag → canonical name.
    Pass-through for unknown tags so we don't accidentally drop new categories.
    """
    if industry is None:
        return None
    return _NORMALIZE_MAP.get(industry, industry)
