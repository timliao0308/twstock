"""Parse 法說會 metadata out of a MOPS announcement subject string.

MOPS 重大訊息 subjects are short summaries — often the only structured
data we have for upcoming/recent investor conferences (the actual body
is behind the new SPA's gated API). Most subjects follow a few
patterns from which we can extract:

- conference_date  : YYYY-MM-DD if explicitly mentioned, else None
- host_type        : '受邀'（invited）/ '自辦'（self-held）/ None
- host_broker      : 主辦券商名稱 if 受邀, else None
- season           : '2026Q1' if mentioned, else None
- is_conference    : True if subject looks like a 法說會 announcement

Conservative — when in doubt, return None for that field rather than
guess. Caller falls back to None / 'unknown' rather than fabricating.
"""
from __future__ import annotations

import re
from typing import Optional, TypedDict


class ConferenceMeta(TypedDict, total=False):
    is_conference: bool
    conference_date: Optional[str]   # YYYY-MM-DD
    host_type: Optional[str]         # '受邀' | '自辦'
    host_broker: Optional[str]
    season: Optional[str]            # 'YYYYQ1' / 'YYYYQ4' / 'YYYYAR'


# 主標：subject 需要至少含一個關鍵字才算
CONFERENCE_KEYWORDS = ("法人說明會", "法說會", "投資人說明會", "投資論壇")

# 受邀 vs 自辦
INVITED_PAT = re.compile(r"受邀(參加)?")
SELF_HELD_PAT = re.compile(r"召開.{0,15}?(法人說明會|法說會|投資人說明會)")

# 主辦券商：subject 通常是「(本公司)?受邀參加 + X證券 + 舉辦/主辦」。
# 用 (?<=參加|舉辦) 起點 + 限制不可含「公司/受邀/參加」等噪音字
# 名稱常見尾綴：證券 / 證券投資顧問 / 投顧 / 投信
BROKER_PAT = re.compile(
    r"(?:參加|主辦)\s*([^公本受邀參加\s]{2,8}(?:綜合證券|證券投資顧問|證券|投顧|投信))"
)

# 民國日期：115/05/15 或 115/5/15 或 115年5月15日
ROC_DATE_PAT = re.compile(r"(?:民國)?(\d{2,3})[/\-年](\d{1,2})[/\-月](\d{1,2})")
# 西元日期：2026/05/15 或 2026-05-15
WESTERN_DATE_PAT = re.compile(r"(20\d{2})[/\-](\d{1,2})[/\-](\d{1,2})")

# 季別：(115年第1季)、第一季、Q1、第3季、115Q4
SEASON_PAT = re.compile(r"(\d{2,4})\s*年?\s*第?\s*([1-4一二三四])\s*季|Q([1-4])|([1-4一二三四])\s*季")
CHINESE_DIGIT = {"一": 1, "二": 2, "三": 3, "四": 4}
ANNUAL_PAT = re.compile(r"年度|全年|年報")


def _to_iso_date(year: int, month: int, day: int) -> Optional[str]:
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    if year < 100:  # 民國年（兩位數）
        year += 1911
    elif year < 1911:  # 民國年（三位數）
        year += 1911
    if not (1990 <= year <= 2099):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _extract_date(subject: str) -> Optional[str]:
    # ROC 日期優先（115/05/15 比 2026/05/15 常見）
    m = ROC_DATE_PAT.search(subject)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        # 兩三位數先按民國解；若解出來年份在 2090+，可能誤把西元視為民國
        iso = _to_iso_date(y, mo, d)
        if iso:
            return iso
    m = WESTERN_DATE_PAT.search(subject)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        return _to_iso_date(y, mo, d)
    return None


def _extract_season(subject: str) -> Optional[str]:
    m = SEASON_PAT.search(subject)
    if m:
        year_str, q_cn1, q_num, q_cn2 = m.groups()
        q_raw = q_num or q_cn1 or q_cn2
        if not q_raw:
            return None
        if q_raw in CHINESE_DIGIT:
            q = CHINESE_DIGIT[q_raw]
        else:
            try:
                q = int(q_raw)
            except ValueError:
                return None
        if year_str:
            year = int(year_str)
            if year < 100:
                year += 1911
            elif year < 1911:
                year += 1911
            return f"{year}Q{q}"
        return f"Q{q}"
    if ANNUAL_PAT.search(subject):
        return "年度"
    return None


def parse(subject: str) -> ConferenceMeta:
    """Return a ConferenceMeta dict; is_conference=False ⇒ everything else None."""
    if not subject:
        return {"is_conference": False}
    if not any(k in subject for k in CONFERENCE_KEYWORDS):
        return {"is_conference": False}

    host_type: Optional[str] = None
    if INVITED_PAT.search(subject):
        host_type = "受邀"
    elif SELF_HELD_PAT.search(subject):
        host_type = "自辦"

    host_broker = None
    if host_type == "受邀":
        bm = BROKER_PAT.search(subject)
        if bm:
            host_broker = bm.group(1)

    return {
        "is_conference": True,
        "conference_date": _extract_date(subject),
        "host_type": host_type,
        "host_broker": host_broker,
        "season": _extract_season(subject),
    }
