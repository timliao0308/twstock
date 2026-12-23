"""News article → Gemini structured analysis pipeline.

對一篇個股新聞做 unified LLM 分析，一次回傳：
  - summary:           一句話中文摘要
  - category:          enum（訂單能見度/法說會/高層異動/股利/併購/產品/法律/工廠產能/大盤評論/其他）
  - sentiment:         enum（利多/中性/利空）
  - forward_statements: 結構化的「公司給的未來預估」list
       [{period, metric, direction, value, confidence}, ...]
       — 真正有 alpha 的部分，給 guidance change detection 用

設計重點:
- 用 Gemini structured output（responseSchema）+ enum 強制合法值，避免 hallucination
- 用 unified call 同時拿 4 個欄位，cost 跟只拿 1 個一樣（~$0.003/篇）
- 「LLM 預測股價」**刻意不放進來**——sentiment 是 coarse 輔助標籤，不是 trade signal

憑證 LLM_BASE_URL / LLM_API_KEY 在專案 .env。失敗時 raise；caller 在 ETL pipeline 應該 catch + 記
analyze_error，不擋整批 article 處理流程。
"""
from __future__ import annotations

import json
from typing import Any, TypedDict

from api import llm

# 後端走 api.llm → llm-gateway 的 `bulk` 別名（見 LLM_ALIAS_JSON）。
LLM_TEMPERATURE = 0.2
LLM_MAX_OUTPUT_TOKENS = 2048

# 文章內文截到 8000 字，避免超長 article (e.g. 法說會逐字稿) 撐爆 prompt。
# 多數新聞 < 3000 字，截斷影響極小。
ARTICLE_MAX_CHARS = 8000

# 封閉 vocabulary — 跟 schema 對齊。改這裡記得也改 etl/db.py
CATEGORY_ENUM = [
    "訂單能見度",  # 公司獲得新訂單 / 訂單能見度延長
    "法說會",       # 季報、法說會、財測公告
    "高層異動",     # CEO/CFO/董事 變動
    "股利政策",     # 除權息、現金股利、股票股利
    "併購投資",     # M&A、JV、轉投資、出售子公司
    "產品發表",     # 新產品上市、技術突破
    "法律訴訟",     # 被告、罰款、調查、和解
    "工廠產能",     # 擴建、停工、火災、地震災損
    "大盤評論",     # 外資/分析師看好/看壞、目標價
    "其他",
]
SENTIMENT_ENUM = ["利多", "中性", "利空"]
DIRECTION_ENUM = ["增加", "減少", "持平", "未說明"]
CONFIDENCE_ENUM = ["確定", "預估", "可能", "聽說"]
# metric / period 用 free-text 不限制 enum（避免 LLM 在邊角 case 被框住）


class ForwardStatement(TypedDict):
    period: str       # "2026 Q3" / "2026 全年" / "下季"
    metric: str       # "營收" / "毛利率" / "出貨量" / ...
    direction: str    # 必須來自 DIRECTION_ENUM
    value: str | None # "+20%" / "150 億" / null
    confidence: str   # 必須來自 CONFIDENCE_ENUM


class NewsAnalysis(TypedDict, total=False):
    summary: str
    category: str
    sentiment: str
    forward_statements: list[ForwardStatement]


PROMPT_TEMPLATE = """你是台股研究員。分析以下這篇關於「{stock_id}」的新聞報導，輸出結構化 JSON。

【任務】
1. 一句話中文摘要（30 字內，描述新聞核心）
2. 分類（從清單選一個）
3. 對該股票股價的 sentiment（從清單選一個）
4. 抽出公司**給出的未來預估數字**（forward statements）

【特別注意 forward_statements】
這是最重要的部分。只抽「公司或管理層**自己**說出的、關於**未來**的數字或方向」。
- ✓ 「公司預估 Q3 毛利率回升到 6.5%」 → {{period: "2026 Q3", metric: "毛利率", direction: "增加", value: "6.5%", confidence: "預估"}}
- ✓ 「展望下半年訂單能見度可達 90 億」 → {{period: "2026 H2", metric: "訂單金額", direction: "未說明", value: "90 億", confidence: "預估"}}
- ✓ 「CEO 表示未來三年資本支出將翻倍」 → {{period: "2026-2028", metric: "Capex", direction: "增加", value: "翻倍", confidence: "確定"}}
- ✗ 過去已發生的數字（"Q1 EPS 為 2.5"）→ 不抽，這是歷史
- ✗ 媒體 / 分析師的預測（"外資看好 EPS 上看 30 元"）→ 不抽，這是別人說的
- ✗ 模糊願景（"看好未來成長"）→ 不抽，沒具體 metric

無 forward_statements 就回空陣列。寧可少抽，**不要編造**。

【新聞內文】
標題: {title}
發布時間: {published_at}
來源: {source}

\"\"\"
{content}
\"\"\"
"""


def _build_response_schema() -> dict:
    """Gemini OPENAPI-subset schema（types 大寫）+ enum 強制合法值。"""
    return {
        "type": "OBJECT",
        "properties": {
            "summary": {
                "type": "STRING",
                "description": "30 字內中文摘要",
            },
            "category": {
                "type": "STRING",
                "enum": CATEGORY_ENUM,
            },
            "sentiment": {
                "type": "STRING",
                "enum": SENTIMENT_ENUM,
            },
            "forward_statements": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "period": {"type": "STRING"},
                        "metric": {"type": "STRING"},
                        "direction": {"type": "STRING", "enum": DIRECTION_ENUM},
                        "value": {"type": "STRING"},
                        "confidence": {"type": "STRING", "enum": CONFIDENCE_ENUM},
                    },
                    "required": ["period", "metric", "direction", "confidence"],
                },
            },
        },
        "required": ["summary", "category", "sentiment", "forward_statements"],
    }


def analyze_article(
    *,
    stock_id: str,
    title: str,
    content: str,
    source: str,
    published_at: str,
) -> NewsAnalysis:
    """打 Gemini 一次，回傳 unified 分析結果（含 forward_statements）。

    Raises RuntimeError on permanent API error or invalid response. ETL caller
    應該 try/except 並記 analyze_error，不擋其他 article。

    內建 503/429/JSON-decode retry（同 tag_stocks 模式），exponential backoff。
    """
    truncated_content = content[:ARTICLE_MAX_CHARS] if content else ""
    prompt = PROMPT_TEMPLATE.format(
        stock_id=stock_id,
        title=title or "(無標題)",
        published_at=published_at or "(未知)",
        source=source or "(未知)",
        content=truncated_content,
    )

    # 後端走 api.llm gateway（NIM / Gemini 可切換）。retry / schema 轉換 / enum
    # 驗證在 gateway 內。
    # 用 *_with_model：provider 失效切換後 `llm.current_model()` 只會回主用，
    # 記進 DB 的 analyzer_model 會是錯的。這裡拿到實際產出的那顆。
    parsed, used_model = llm.complete_json_with_model(
        prompt,
        _build_response_schema(),
        ("summary", "category", "sentiment", "forward_statements"),
        temperature=LLM_TEMPERATURE,
        max_tokens=LLM_MAX_OUTPUT_TOKENS,
    )
    parsed["analyzer_model"] = used_model

    # forward_statements 每筆補 value default None（schema required 沒列 value，
    # 模型沒給值時應省略，這邊保險統一回 dict shape）
    fwds = parsed.get("forward_statements") or []
    for fs in fwds:
        if "value" not in fs:
            fs["value"] = None

    return parsed  # type: ignore[return-value]


# ====== CLI 驗證工具 — 不打 DB，純測 LLM extraction 品質 ======
def main() -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description="Test news analyzer with one article (no DB write)."
    )
    parser.add_argument("--stock-id", required=True, help="股票代號 (e.g. 2330)")
    parser.add_argument("--title", required=True)
    parser.add_argument("--content", required=True, help="文章內文（或 - 從 stdin 讀）")
    parser.add_argument("--source", default="manual")
    parser.add_argument("--published-at", default="2026-05-21")
    args = parser.parse_args()

    content = args.content if args.content != "-" else sys.stdin.read()
    try:
        result = analyze_article(
            stock_id=args.stock_id,
            title=args.title,
            content=content,
            source=args.source,
            published_at=args.published_at,
        )
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
