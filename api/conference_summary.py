"""PDF → 文字 → Gemini 摘要 pipeline for 法說會 simplified.

Sync flow（總共 ~5-10 秒，可以在 HTTP request 內跑完）：
1. pdfplumber 抽 PDF 文字（typical 投影片 deck < 30 頁，~10s）
2. Gemini 2.5 Flash 摘要（~3s）

Token 預算：80 頁以上的 PDF 可能超過 Flash context 限制。截到前 60K
字（約 30-40 頁簡報文字量）以保險。

後端走 api.llm → llm-gateway 的 `chat-smart` 別名（摘要值得讓模型想一下，
而 chat-smart 是唯一預設不關 thinking 的別名）。憑證是 LLM_BASE_URL /
LLM_API_KEY，在專案 .env；沒設就 raise，前端會收到 500 + 錯誤訊息。
"""
from __future__ import annotations

from pathlib import Path
from typing import TypedDict

import pdfplumber

from api import llm

MAX_TEXT_CHARS = 60_000  # ~12-15K tokens; leaves headroom in 1M ctx models


class SummaryResult(TypedDict, total=False):
    text: str
    pages: int
    char_count: int
    model: str


def extract_pdf_text(pdf_path: Path) -> tuple[str, int]:
    """Return (text, page_count). 每頁文字以 \\n\\n 分隔；空白頁忽略。"""
    chunks: list[str] = []
    with pdfplumber.open(pdf_path) as pdf:
        page_count = len(pdf.pages)
        for page in pdf.pages:
            t = page.extract_text() or ""
            t = t.strip()
            if t:
                chunks.append(t)
    return "\n\n".join(chunks), page_count


PROMPT_TEMPLATE = """你是台股研究員。下面是一場法說會的簡報文字（已從 PDF 抽出）。
請用「中文」整理一份摘要給投資人，結構固定如下；缺資料的段落寫「未提及」。
段落之間空一行；每段 3-6 個 bullet，每個 bullet 不超過 50 字。

## 重點
（這場會議最重要的 3-5 件事）

## 關鍵數字
（營收 / 毛利率 / 出貨量 / 成長率，附對應期間。沒寫具體數字就不要編。）

## Forward guidance
（公司對下季 / 下半年 / 全年的展望、訂單能見度）

## 風險與不確定性
（公司明確提到的逆風、需求疑慮、法規 / 訴訟、原物料）

## 一句話結論
（這場會傳達的 sentiment：偏多 / 偏空 / 中性 + 為什麼，30 字內）

法說會內容：
\"\"\"
{text}
\"\"\"
"""


def gemini_summarize(text: str) -> str:
    """產生法說會摘要字串。後端走 api.llm gateway（NIM / Gemini 可切換）。
    Raises on API error。函式名保留向後相容。"""
    truncated = text[:MAX_TEXT_CHARS]
    prompt = PROMPT_TEMPLATE.format(text=truncated)
    # 中文 token 密度高，1500 tokens 大概只能寫 ~600 字（不到 5 段摘要的篇幅）。
    # 4000 對應 ~1500 字，足以撐完五段。
    return llm.complete_text(prompt, temperature=0.3, max_tokens=4000)


def summarize_pdf(pdf_path: Path) -> SummaryResult:
    """Full pipeline: PDF → text → LLM summary. Returns metadata + summary."""
    text, pages = extract_pdf_text(pdf_path)
    if not text:
        raise RuntimeError(f"PDF has no extractable text (image-only deck?): {pdf_path.name}")
    summary = gemini_summarize(text)
    return {
        "text": summary,
        "pages": pages,
        "char_count": len(text),
        "model": llm.current_model(),
    }
