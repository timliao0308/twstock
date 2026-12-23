"""MOPS 公告內文 → Gemini 跨公司影響抽取。

對一篇公告做 LLM 分析，輸出該公告**對其他上市公司**的影響清單：
  [{ name, stock_id, relationship_type, direction, summary, confidence }, ...]

設計重點:
- LLM 不一定知道台股代號，所以 stock_id 是 optional；caller 用 stock_universe.stock_name
  做 name→code 解析；解析不到的（境外子公司、未上市同名公司）就 drop。
- relationship_type / direction / confidence 都用 enum 強制合法值。
- 「對 source 公司自己的影響」**刻意不抽** —— 那是 news_analyzer 的 sentiment 工作。
  這裡只關心「source 公告會不會牽動別檔股票」。

憑證 LLM_BASE_URL / LLM_API_KEY 在專案 .env。失敗 raise；caller 應 catch + 寫
impacts_analyze_error，不擋整批。
"""
from __future__ import annotations

import json
from typing import TypedDict

from api import llm

# 後端走 api.llm → llm-gateway 的 `bulk` 別名（見 LLM_ALIAS_JSON）。
LLM_TEMPERATURE = 0.0
LLM_MAX_OUTPUT_TOKENS = 4096

# 內文截 8000 字（MOPS 說明欄極少超過此值）
CONTENT_MAX_CHARS = 8000

# 跟 schema 對齊。新增類型時也改 etl/db.py 的 comment + frontend filter
RELATIONSHIP_ENUM = [
    "處分股權",     # source 出脫 affected 的股票
    "取得股權",     # source 買入 affected 的股票 / 增資 / 入股
    "合資",         # source 與 affected 共同投資 / 設新公司
    "採購承諾",     # source 向 affected 下大單 / 簽長約
    "併購",         # source 收購 affected（含母子合併）
    "上下游",       # 客戶 / 供應商關係的揭露
    "其他",
]
DIRECTION_ENUM = ["利多", "中性", "利空"]
CONFIDENCE_ENUM = ["高", "中", "低"]


class Impact(TypedDict, total=False):
    name: str
    stock_id: str | None
    relationship_type: str
    direction: str
    summary: str
    confidence: str


class AnnouncementAnalysis(TypedDict, total=False):
    impacts: list[Impact]
    self_sentiment: str   # 利多/中性/利空（對 source 自己股價的判斷）
    self_summary: str     # 一句話解讀（給 source 自家投資人）
    analyzer_model: str   # 實際服務的後端（gateway 的 deployment id，如 bulk-local）


PROMPT_TEMPLATE = """你是台股研究員。下面是「{src_stock_id} {src_company_name}」於 MOPS 發布的一篇重大訊息。

【任務 1：source 自身影響 (self_sentiment + self_summary)】
判斷這篇公告對「{src_company_name}」自家股價的影響：
- self_sentiment: 利多 / 中性 / 利空
- self_summary: 一句話中文解讀（30 字內），給 {src_company_name} 投資人看的核心 takeaway

語意原則：
- 訂單 / 業績利多 / 重大里程碑 / 大額處分股權獲利 → 利多
- 訴訟 / 罰款 / 重大火災 / 主要客戶流失 / 大股東減持 → 利空
- 例行公告（董事會決議股利、發債、子公司債券買賣、董事改選）→ 中性
- 臨床試驗類：完成關鍵 milestone (LPI / 數據解盲) / 達標 → 利多；未達標 / 受試者異常 → 利空
- 寧可中性也不要錯標：不確定就 中性

【任務 2：跨股影響 (impacts list)】
判斷這篇公告是否提到、影響、或牽動**其他上市/上櫃公司**。如果有，逐筆抽出：
- name: 被影響公司的中文名（**保留原文用字**，不要改寫）
- stock_id: 4 碼台股代號（你確定才填，不確定就留空字串 ""，**不要猜**）
- relationship_type: 從清單選一個 — 處分股權 / 取得股權 / 合資 / 採購承諾 / 併購 / 上下游 / 其他
- direction: 從**被影響公司股東的角度**判斷利多/中性/利空
- summary: 給「被影響公司」投資人的一句話解讀（30 字內）
- confidence: 高 / 中 / 低（你抽得多有把握）

【判斷規則】
**核心原則：只抽公告內文「明確點到名」的公司**。
不要從常識或產業知識去猜「這種案子大概會用 XX 公司的設備/服務」——那是 inference，不是抽取。

- ✓ 「本公司公告處分世界先進積體電路股份有限公司股票」→ affected=世界先進，處分股權，**利空**（大股東出脫），confidence=高
- ✓ 「本公司董事會核准增資子公司 TSMC Arizona」→ TSMC Arizona 非上市 → **不要抽**，因為投資人查不到
- ✓ 「主辦承銷商：XX 證券。受託人：XX 銀行」→ 公告明列的合作機構**可抽**，但 confidence 設「中」、relationship_type=其他；
   若名單超過 3 家就只抽前 3 家最重要的，避免列表爆炸
- ✗ 「本公司董事會核准機器設備資本預算案」**沒列具體供應商**→ 回 impacts=[]
   （不要靠常識想「機器設備大概會跟 XX、XX 採購」自己列）
- ✗ **列表型公告**：公告把 5 家以上公司併列（例：「A 公司、B 公司、C 公司...等 N 家公司」），
   這是通用供應商清單而非針對性交易 → 回 impacts=[]，**整段直接放棄**
   （理由：使用者看了沒幫助，且這種清單年年大同小異）
- ✗ **論壇 / 法說會 / 研討會 / 投資說明會類**：例如「受邀參加 XX 證券舉辦之科技日論壇」、
   「參加 OO 銀行投資論壇」→ 對主辦的證券/銀行只是場地+業務行銷，**沒實質股價影響** →
   回 impacts=[]。即使公告點到承辦機構名稱，**這類關係不算 cross-stock impact**
- ✗ 「本公司代子公司 TSMC Global Ltd. 公告取得固定收益證券」→ 純債券，沒任何上市公司被影響 → **回空 impacts=[]**
- ✗ 「公告本公司董事會決議辦理限制員工權利新股收回註銷減資事宜」→ source 自己內部 → 不抽
- ✗ 「本公司董事會決議股利分派」→ source 自己內部 → 不抽
- ✗ 過去歷史交易回顧、母公司財務報告 → 不抽

**impacts list 只放別檔股票**，不放 source 自身（self_sentiment 才是 source 自身）。
**impacts list 上限 5 筆**，多的丟。寧可少抽，不要編造。
**impacts 與 self_sentiment 互不影響**：即使 impacts=[]，self_sentiment 仍要判斷。

【公告內文】
標題: {subject}

\"\"\"
{content}
\"\"\"
"""


def _build_response_schema() -> dict:
    return {
        "type": "OBJECT",
        "properties": {
            "self_sentiment": {"type": "STRING", "enum": DIRECTION_ENUM},
            "self_summary": {"type": "STRING"},
            "impacts": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "name": {"type": "STRING"},
                        "stock_id": {"type": "STRING"},
                        "relationship_type": {
                            "type": "STRING", "enum": RELATIONSHIP_ENUM,
                        },
                        "direction": {"type": "STRING", "enum": DIRECTION_ENUM},
                        "summary": {"type": "STRING"},
                        "confidence": {"type": "STRING", "enum": CONFIDENCE_ENUM},
                    },
                    "required": [
                        "name", "relationship_type", "direction",
                        "summary", "confidence",
                    ],
                },
            },
        },
        "required": ["self_sentiment", "self_summary", "impacts"],
    }


def analyze_announcement(
    *,
    src_stock_id: str,
    src_company_name: str,
    subject: str,
    content: str,
) -> AnnouncementAnalysis:
    """打 Gemini → 回 impacts list（可能為空 array）。

    Raises RuntimeError on permanent API error / invalid response. ETL caller
    應該 try/except 並記 impacts_analyze_error，不擋其他公告。
    """
    truncated = content[:CONTENT_MAX_CHARS] if content else ""
    prompt = PROMPT_TEMPLATE.format(
        src_stock_id=src_stock_id,
        src_company_name=src_company_name or "(未提供)",
        subject=subject or "(無標題)",
        content=truncated,
    )

    # 後端走 api.llm gateway（NIM / Gemini 可切換）。retry / schema 轉換 / enum
    # 驗證在 gateway 內。
    # 用 *_with_model：`llm.current_model()` 只回別名（bulk），看不出實際落在
    # 哪顆後端。要記進 DB 的 analyzer_model 得用這裡拿到的那個。
    parsed, used_model = llm.complete_json_with_model(
        prompt,
        _build_response_schema(),
        ("impacts",),
        temperature=LLM_TEMPERATURE,
        max_tokens=LLM_MAX_OUTPUT_TOKENS,
    )
    parsed["analyzer_model"] = used_model

    impacts = parsed.get("impacts")
    if not isinstance(impacts, list):
        raise RuntimeError(f"impacts not a list: {parsed}")

    # 後處理：stock_id 空字串 → None；strip 空白
    for imp in impacts:
        sid = (imp.get("stock_id") or "").strip()
        imp["stock_id"] = sid if sid else None
        imp["name"] = (imp.get("name") or "").strip()
    self_sentiment = (parsed.get("self_sentiment") or "").strip()
    self_summary = (parsed.get("self_summary") or "").strip()
    if self_sentiment not in DIRECTION_ENUM:
        self_sentiment = "中性"
    return {
        "impacts": impacts,
        "self_sentiment": self_sentiment,
        "self_summary": self_summary,
        # ⚠️ 一定要帶出去：`parsed["analyzer_model"]` 上面設了，但這個 return 是
        # 重建 dict，漏掉它 caller 的 `result.get("analyzer_model")` 永遠是 None，
        # 就會靜靜退回 `llm.current_model()`（別名，不是實際後端）。
        # 2026-09-03 遷 gateway 時才發現這條一直是斷的。
        "analyzer_model": used_model,
    }


# ====== CLI 驗證工具 — 不打 DB，純測 LLM extraction 品質 ======
def main() -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description="Test announcement analyzer on one row from DB (no write)."
    )
    parser.add_argument("--date", required=True, help="announce_date YYYY-MM-DD")
    parser.add_argument("--stock-id", required=True, help="source stock_id")
    parser.add_argument("--serial", type=int, required=True, help="serial_number")
    args = parser.parse_args()

    from etl.db import connect

    conn = connect()
    row = conn.execute(
        """SELECT stock_id, company_name, subject, content
           FROM announcements
           WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
        (args.date, args.stock_id, args.serial),
    ).fetchone()
    conn.close()
    if not row:
        print("公告找不到", file=sys.stderr)
        return 1
    sid, cname, subj, content = row
    if not content:
        print("該公告 content 為 NULL，請先跑 update_announcement_content", file=sys.stderr)
        return 1
    try:
        result = analyze_announcement(
            src_stock_id=sid,
            src_company_name=cname or "",
            subject=subj or "",
            content=content,
        )
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
