"""LLM 客戶端 —— 全專案的 LLM 呼叫收斂於此，後端統一走自架 llm-gateway。

## 2026-09-03：從「自建 provider 鏈」遷成「gateway 別名」

本檔原本是一個 857 行的迷你 gateway：三個 provider、RPM 節流、冷卻換手鏈、
per-provider 的關 thinking 方言、json_schema 不支援時自動降級。那些全部搬到
`llm-gateway`（LiteLLM Proxy）了，這裡只剩「一個 base_url + 一個別名」。

搬走的東西與它現在的歸屬：

| 原本在這裡 | 現在在哪 |
|---|---|
| `local → gemini → nvidia` 換手鏈 + 冷卻 | gateway 的 `fallbacks`（`bulk → bulk-t2 → bulk-t3`）|
| `_PROVIDERS[*]["thinking_off"]`（地端 `chat_template_kwargs` / NIM `nvext`）| gateway 的 `litellm_params.extra_body`，per-deployment（CONTRACT §2.5）|
| `NVIDIA_RPM=38` sliding-window 節流 | gateway 的 per-deployment `rpm: 38`（CONTRACT §5.1）|
| enum 驗證 + self-correction 重打 | gateway 承諾 `json_schema` 硬遵守（CONTRACT §2.4），由它的契約測試把關 |
| `_is_model_gone()` 換手（模型 EOL）| gateway 的事；換模型只改它的 config |
| `_STRUCTURED_FALLBACK` 降級成 json_object | 不再需要 —— 12 顆 deployment 全支援 json_schema |

**別名不要寫成廠商模型名**（`qwen3-27b`、`gemini-2.5-flash`…）。別名承諾的是
能力與取捨，後端有幾家、誰在前誰在後是 gateway 的事。完整契約見
`llm-gateway/docs/CONTRACT.md`。

env（專案 `.env`）：
  LLM_BASE_URL     gateway 位址（Tailscale 私網，不進 repo）
  LLM_API_KEY      本專案專屬 virtual key（`專案專屬`）
  LLM_ALIAS_JSON   結構化輸出用的別名，預設 `bulk`（批次抽取／分類／摘要）
  LLM_ALIAS_TEXT   自由文字用的別名，預設 `chat-smart`（法說會摘要要會推理）

對外函式（簽名與遷移前相同，呼叫端不動）：
  current_model()                          目前使用的別名
  complete_json(prompt, schema, req_keys)  強制 JSON，回 parsed dict
  complete_json_with_model(...)            回 `(parsed, 實際後端)`，寫 DB 用後者
  complete_text(prompt)                    free-text，回字串
  ProviderUnavailable                      gateway 側暫時不可用（呼叫端不累加 attempts）

## 為什麼 `bulk` 而不是 `chat-fast`

stock 的 LLM 工作全是「批次抽取／分類／摘要、沒有工具、沒有圖、可以排隊」——
那正是 `bulk` 的定義。`chat-fast` 承諾的低延遲我們不需要（跑在 cron 裡），
而它的雲端順位刻意用了跟 `bulk` 不同的 Gemini 版本以錯開限流配額。
法說會摘要走 `chat-smart`：它是唯一承諾「複雜推理」、也是唯一預設**不關**
thinking 的別名，而摘要正是讓模型想一下會更好的任務。
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI

# ── 預設值 ────────────────────────────────────────────────────────
DEFAULT_TEMPERATURE = 0.0
DEFAULT_MAX_TOKENS = 4096
# 重試只處理 CONTRACT §4 說「可以重試」的那幾種（429 / 503 / 504 / 連線失敗）。
# 後端限流、後端 5xx、模型 EOL 都在 gateway 內部被換手掉了，不會走到這裡 ——
# 所以 4 輪足夠，不需要遷移前那種為了撐過整條 provider 鏈的長重試。
RETRY_MAX = 4
RETRY_BASE_SLEEP_SEC = 2.0
# 429 = **我們自己這把 key 超額**（CONTRACT §4：後端限流不會變成我們看到的 429）。
# 退避要夠長才等得到 rpm 視窗滑掉，2/4/8s 對分鐘級視窗沒有意義。
RETRY_RATE_LIMIT_BASE_SLEEP_SEC = 15.0
RETRY_RATE_LIMIT_MAX_SLEEP_SEC = 120.0
# CONTRACT §5：gateway 預設逾時 120 秒，client 建議設 180 留換手餘裕。
HTTP_TIMEOUT = 180

ALIAS_JSON_DEFAULT = "bulk"
ALIAS_TEXT_DEFAULT = "chat-smart"

_client_lock = threading.Lock()
_client: OpenAI | None = None


def _alias_json() -> str:
    return os.environ.get("LLM_ALIAS_JSON", "").strip() or ALIAS_JSON_DEFAULT


def _alias_text() -> str:
    return os.environ.get("LLM_ALIAS_TEXT", "").strip() or ALIAS_TEXT_DEFAULT


def current_model(alias: str | None = None) -> str:
    """目前使用的**別名**。

    遷移前這裡回的是廠商模型名（`qwen3-27b`）；現在回別名（`bulk`）——
    實際是哪顆後端由 gateway 決定，而且會換。要記進 DB 的話用
    `complete_json_with_model()` 回的第二個值（那才是實際後端）。
    """
    return alias or _alias_json()


def client() -> OpenAI:
    global _client
    with _client_lock:
        if _client is None:
            base_url = os.environ.get("LLM_BASE_URL")
            api_key = os.environ.get("LLM_API_KEY")
            if not base_url or not api_key:
                raise RuntimeError(
                    "LLM_BASE_URL / LLM_API_KEY 沒設 —— 它們在專案 .env（gateway 位址與 "
                    "專案專屬 virtual key）。排程腳本要記得 source .env，"
                    "不是只 source ~/.zshenv。"
                )
            _client = OpenAI(base_url=base_url, api_key=api_key, timeout=HTTP_TIMEOUT)
        return _client


class ProviderUnavailable(RuntimeError):
    """gateway 側暫時不可用（429 / 503 / 504 / 連不上），**跟輸入內容無關**。

    呼叫端據此區分「這篇分析失敗」與「這次根本沒分析到」：後者不該累加
    `analyze_attempts`，否則一次限流風暴就會把大批文章推向永久放棄 ——
    那是 2026-08 事故的核心教訓，遷移後照樣成立（只是失效的那一層換了位置）。
    """


# ── 用量統計 + 服務者可見性 ────────────────────────────────────────
# 2026-09-03 加（遷移前是為了看「主用 provider 有沒有被靜默跳過」）。遷移後路由是
# gateway 的責任、契約也明說「不承諾同一別名由同一顆模型服務」，所以這裡**不再
# 做降級判斷**，只忠實記錄「這次 run 各後端各服務幾次」：ETL 監控頁看得到，
# 要看錢與趨勢則去 gateway 的 Admin UI（那才是權威）。
_usage_lock = threading.Lock()
_BACKEND_CALLS: dict[str, int] = {}
_last_backend: str | None = None


def _log(msg: str) -> None:
    """一律走 stderr —— ETL 的 stdout 常被拿去接管道/解析，別污染它。"""
    print(f"[llm] {msg}", file=sys.stderr, flush=True)


def _note_backend(backend: str) -> None:
    """記一次成交。**服務者換人時才印 log**，否則 28 篇文章會印 28 行。"""
    global _last_backend
    with _usage_lock:
        _BACKEND_CALLS[backend] = _BACKEND_CALLS.get(backend, 0) + 1
        prev, _last_backend = _last_backend, backend
    if prev is None:
        _log(f"gateway 別名 {_alias_json()}，本次由 {backend} 服務")
    elif prev != backend:
        _log(f"gateway 改由 {backend} 服務（前一次是 {prev}）")


def usage_summary() -> dict[str, int]:
    """本 process 至今各後端 deployment 的成交次數（如 `{"bulk-local": 26}`）。"""
    with _usage_lock:
        return dict(_BACKEND_CALLS)


def usage_json() -> str | None:
    """寫進 `etl_runs.llm_usage` 的 JSON；完全沒打過 LLM 時回 None。

    形狀 `{"alias": "bulk", "calls": {"bulk-local": 26, "bulk-gemini": 1}}`。
    遷移前那個 `primary` 欄位拿掉了 —— 它是用來標「主用 provider 掛零 = 靜默降級」
    的，而換手現在是 gateway 的正常行為、不是異常（CONTRACT §3 明說不承諾同一
    別名由同一顆模型服務）。留下分佈本身當觀測資料就好，不做判斷。
    """
    calls = usage_summary()
    if not calls:
        return None
    return json.dumps({"alias": _alias_json(), "calls": calls}, sort_keys=True)


def reset_usage() -> None:
    """給測試 / 同一 process 內跑多支 ETL 時歸零。"""
    global _last_backend
    with _usage_lock:
        _BACKEND_CALLS.clear()
        _last_backend = None


def run_source() -> str:
    """給 `run_log.start_run(source=...)` 用的標籤，例如 `gateway:bulk`。"""
    return f"gateway:{_alias_json()}"


# ── schema：Gemini 大寫 OPENAPI subset → JSON Schema（response_format 吃小寫）──
# 這層**刻意留在 client**：它是本專案沿用 Gemini 舊格式的歷史包袱，不是後端的
# 怪癖，gateway 沒有理由替我們轉（llm-gateway 的 MIGRATION §0 有記）。等哪天把
# 五份 schema 都改寫成標準小寫就能整段刪掉；在那之前它是 idempotent 的，
# 已經是小寫的傳進來也安全。
_TYPE_MAP = {
    "OBJECT": "object",
    "STRING": "string",
    "ARRAY": "array",
    "NUMBER": "number",
    "INTEGER": "integer",
    "BOOLEAN": "boolean",
}


def _to_json_schema(node: Any) -> Any:
    """遞迴把 Gemini schema 的大寫 type 轉小寫；其餘 key（enum/required/
    properties/items/description）原樣保留。已是小寫的也安全（idempotent）。"""
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k == "type" and isinstance(v, str):
                out[k] = _TYPE_MAP.get(v, v.lower() if v.isupper() else v)
            elif k == "properties" and isinstance(v, dict):
                out[k] = {pk: _to_json_schema(pv) for pk, pv in v.items()}
            else:
                out[k] = _to_json_schema(v)
        return out
    if isinstance(node, list):
        return [_to_json_schema(x) for x in node]
    return node


def _strip_code_fence(text: str) -> str:
    """有些模型即使要求 JSON 仍包 ```json fence，剝掉再 parse。"""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        if t.endswith("```"):
            t = t[: t.rfind("```")]
    return t.strip()


def _extract_json_object(text: str) -> str | None:
    """從混雜輸出裡救出第一個完整的頂層 JSON 物件。

    遷移後 thinking 由 gateway 關掉，「一段推理 + 後面接 JSON」那個主因消失了，
    但**截斷**沒有：2026-09-03 還有一篇新聞因為 max_tokens 用完、JSON 只寫到一半
    而失敗。掃描配對括號比整篇判失敗划算（省一輪 retry，也不白燒 analyze_attempts）。

    只在 `json.loads` 直接失敗後才呼叫，正常路徑零成本。
    """
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None  # 括號沒配平（多半是 max_tokens 截斷）→ 交給 retry


# ── 錯誤語意（對齊 CONTRACT §4：只看狀態碼，不解析錯誤訊息字串）────────
#   429      我們這把 key 超額           → 退避重試
#   503      該別名的所有後端都不可用      → 退避重試
#   504      逾時                       → 可重試
#   400      我們的請求有問題             → **不要重試**，修程式
#   401/403  key 無效 / 沒有這個別名的權限 → 不要重試，檢查設定
# 後端自己的限流與 5xx **不會**變成我們看到的錯誤 —— gateway 會自己換手。
_RETRYABLE_STATUS = (429, 503, 504)


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, (APIConnectionError, APITimeoutError)):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code in _RETRYABLE_STATUS
    return False


def _retry_after_sec(exc: Exception) -> float | None:
    """gateway 有給 Retry-After 就照它，別自己猜。"""
    resp = getattr(exc, "response", None)
    raw = getattr(resp, "headers", {}).get("retry-after") if resp is not None else None
    if raw:
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            pass
    m = re.search(r"'retryDelay':\s*'(\d+(?:\.\d+)?)s'", str(exc))
    if m:
        try:
            return max(0.0, float(m.group(1)))
        except ValueError:
            pass
    return None


def _sleep_backoff(attempt: int, exc: Exception | None = None) -> None:
    if isinstance(exc, APIStatusError) and exc.status_code == 429:
        hinted = _retry_after_sec(exc)
        delay = hinted if hinted is not None else (
            RETRY_RATE_LIMIT_BASE_SLEEP_SEC * (2 ** (attempt - 1))
        )
        time.sleep(min(delay, RETRY_RATE_LIMIT_MAX_SLEEP_SEC))
        return
    time.sleep(RETRY_BASE_SLEEP_SEC * (2 ** (attempt - 1)))


def _create(alias: str, messages: list, **kwargs) -> tuple:
    """打一發，回 `(response, 實際後端 deployment id)`。

    用 `with_raw_response` 是為了讀 `x-litellm-model-id` 標頭 —— 回應 body 的
    `model` 欄位回的是**別名**（`bulk`），看不出實際落在哪顆。CONTRACT §3 說
    這個值只能用於除錯與記帳，我們正是拿它記 `analyzer_model` 與 `llm_usage`，
    不拿它做邏輯判斷。
    """
    raw = client().chat.completions.with_raw_response.create(
        model=alias, messages=messages, **kwargs
    )
    backend = raw.headers.get("x-litellm-model-id") or alias
    return raw.parse(), backend


def complete_json(
    prompt: str,
    schema: dict,
    required_keys: tuple = (),
    *,
    temperature: float = DEFAULT_TEMPERATURE,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict:
    """`complete_json_with_model` 的便利包裝，只要 parsed dict。"""
    return complete_json_with_model(
        prompt, schema, required_keys,
        temperature=temperature, max_tokens=max_tokens,
    )[0]


def complete_json_with_model(
    prompt: str,
    schema: dict,
    required_keys: tuple = (),
    *,
    temperature: float = DEFAULT_TEMPERATURE,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> tuple:
    """強制回符合 schema 的 JSON，回 `(parsed, 實際後端)`。

    enum 是否被遵守**不在這裡驗** —— gateway 承諾 `response_format: json_schema`
    硬遵守（CONTRACT §2.4，12 顆 deployment 實測 + 契約測試把關），client 再驗
    一次是重複造輪子。這裡只留 client 才知道的事：JSON 能不能 parse、
    required 欄位齊不齊（兩者都是 max_tokens 截斷的症狀）。
    """
    alias = _alias_json()
    json_schema = _to_json_schema(schema)
    aug_prompt = (
        f"{prompt}\n\n"
        "你必須只回傳一個 JSON 物件，不要有任何其他文字或 markdown code fence。"
        "輸出必須符合以下 JSON Schema：\n"
        f"{json.dumps(json_schema, ensure_ascii=False)}"
    )
    last_err = None
    for attempt in range(1, RETRY_MAX + 1):
        try:
            resp, backend = _create(
                alias,
                [{"role": "user", "content": aug_prompt}],
                temperature=temperature,
                max_tokens=max_tokens,
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "response", "schema": json_schema,
                                    "strict": True},
                },
            )
        except Exception as exc:  # noqa: BLE001 —— 統一在這判 transient
            last_err = f"gateway error: {type(exc).__name__}: {str(exc)[:300]}"
            if _is_transient(exc):
                if attempt == RETRY_MAX:
                    raise ProviderUnavailable(last_err) from exc
                _sleep_backoff(attempt, exc)
                continue
            raise RuntimeError(last_err) from exc

        text_out = (resp.choices[0].message.content or "").strip()
        if not text_out:
            last_err = f"{backend} returned empty text"
            if attempt == RETRY_MAX:
                raise RuntimeError(last_err)
            _sleep_backoff(attempt)
            continue

        cleaned = _strip_code_fence(text_out)
        parsed = None
        decode_err = None
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            # `exc` 出了 except 區塊就被刪掉，訊息要當場存起來
            decode_err = str(exc)
            salvaged = _extract_json_object(cleaned)
            if salvaged:
                try:
                    parsed = json.loads(salvaged)
                    decode_err = None
                except json.JSONDecodeError as exc2:
                    decode_err = f"salvage 後仍失敗: {exc2}"
        if not isinstance(parsed, dict):
            if decode_err is None:  # 合法 JSON 但不是物件（null / list / 純量）
                decode_err = f"預期 JSON 物件，實得 {type(parsed).__name__}"
            last_err = f"JSON decode error: {decode_err}; raw={text_out[:300]}"
            if attempt == RETRY_MAX:
                raise RuntimeError(last_err)
            _sleep_backoff(attempt)
            continue

        missing = [k for k in required_keys if k not in parsed]
        if missing:
            last_err = f"缺少必填欄位 {missing}; raw={text_out[:200]}"
            if attempt == RETRY_MAX:
                raise RuntimeError(last_err)
            _sleep_backoff(attempt)
            continue

        _note_backend(backend)
        return parsed, backend

    raise RuntimeError(last_err or "complete_json failed")


def complete_text(
    prompt: str,
    *,
    temperature: float = 0.2,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> str:
    """自由文字（法說會摘要用）。走 `chat-smart` —— 見檔頭「為什麼 bulk」。"""
    alias = _alias_text()
    last_err = None
    for attempt in range(1, RETRY_MAX + 1):
        try:
            resp, backend = _create(
                alias,
                [{"role": "user", "content": prompt}],
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except Exception as exc:  # noqa: BLE001
            last_err = f"gateway error: {type(exc).__name__}: {str(exc)[:300]}"
            if _is_transient(exc):
                if attempt == RETRY_MAX:
                    raise ProviderUnavailable(last_err) from exc
                _sleep_backoff(attempt, exc)
                continue
            raise RuntimeError(last_err) from exc

        text_out = (resp.choices[0].message.content or "").strip()
        if not text_out:
            last_err = f"{backend} returned empty text"
            if attempt == RETRY_MAX:
                raise RuntimeError(last_err)
            _sleep_backoff(attempt)
            continue
        _note_backend(backend)
        return text_out

    raise RuntimeError(last_err or "complete_text failed")
