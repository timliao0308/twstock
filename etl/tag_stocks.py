"""LLM-based tagging：從 stock 業務描述推 Level 2 主分類 + Level 3 概念 tag。

CLI modes:
  --dry-run --code <c1>,<c2>,...  組 prompt 印出來，不打 API（dev / debug）
  --sample  --code <c1>,<c2>,...  實打 Gemini，印結果，不寫 DB（sample 驗證）
  --all                           跑全市場 common stocks，寫入 stock_tags 表
                                  選項：--limit N（限制檔數）、--no-skip-existing
                                  （--skip-existing 預設 = 跳過「已用當前 vocabulary
                                  版本標過」的股票；新 IPO 與 vocab-drift 過期股都會
                                  納入。--no-skip-existing = 忽略版本強制全量重標）

Input shape（送 Gemini 的內容）:
  - 公司名 + FinMind 粗 industry + 市值 + (有的話) 法說會摘要前 1500 字
  - **announcements 刻意不放**：實測大部分是「處分股票/子公司增資/董事會推選」
    這類法定公告，business signal 太弱反而會稀釋 prompt
  - **只跑 category='common'**：ETF/REIT/特別股不送 LLM，下個分支另外處理

Output schema (Gemini `response_schema` 強制)：
  - primary_level2: enum (從 tag_vocabulary level=2 動態撈)
  - level3_tags:   array of enum (從 tag_vocabulary level=3 動態撈)
  - confidence:    0.0~1.0
  - （reasoning 欄位曾在 schema 中，但實測對冷門小股 Gemini 會在 reasoning
    中途 truncate 整個 JSON output → 持續 unparseable。移除 reasoning 後成
    功率提高。判斷依據可從 confidence + tag 推回去，reasoning 對程式邏輯沒用）

寫入 stock_tags 語意（--all 模式）:
  - confidence >= 0.5: 寫入 primary (is_primary=1) + 所有 level3 (is_primary=0)
  - confidence  < 0.5: 仍寫入（給人工 review 起點），但 notes='manual_review_needed'
  - source='gemini'，vocab_version=當前 VOCABULARY_VERSION；人工 manual override
    永遠優先（已有 manual is_primary 時 gemini primary 降級為非 primary，避開
    partial unique index 的 IntegrityError）
  - --skip-existing（預設）：略過「已用當前 vocabulary 版本標過」的股票。新 IPO 與
    vocab_version 落後（含 NULL / 'legacy'）的 drift 股都會納入 → vocabulary 一 bump
    下次 batch 自動補標到新版。中斷後重跑也安全（已標的不會重打）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from typing import TypedDict

from api import llm
from etl import run_log
from etl.db import connect
from etl.init.seed_tags import VOCABULARY_VERSION

# ====== LLM config ======
# 後端走 api.llm → llm-gateway 的 `bulk` 別名（見 LLM_ALIAS_JSON）。
LLM_TEMPERATURE = 0.2  # classification 任務，低溫穩定輸出
# 中文 token 密度高，reasoning + level3 多項時 1024 會截斷成不合法 JSON。
# 4 欄位 JSON 給 2048 綽綽有餘。
LLM_MAX_OUTPUT_TOKENS = 2048

# Conference summary 截到 1500 字，避免 prompt 太肥
CONFERENCE_SUMMARY_MAX_CHARS = 1500

# ETL/REIT/特別股不送 LLM，下個分支用 hard-coded 規則處理
SKIPPED_CATEGORIES = {"etf", "reit", "preferred", "dr", "warrant"}

# 寫入 stock_tags 行為
LOW_CONFIDENCE_THRESHOLD = 0.5
MANUAL_REVIEW_NOTE = "manual_review_needed"
# 人工審核後「維持原分類」的標記。寫 manual override 會把該檔凍結在人工值、
# 從此不再被 gemini 重標 / drift 偵測掃到；但「確認 LLM 標對了」不該有這種
# 副作用，所以只把 notes 改成這個值 —— 它同時脫離 /tag-review 待審清單與個股頁
# 的 low_conf 徽章，卻仍留在 gemini scope 內，vocab bump 時照樣會被重評。
REVIEWED_OK_NOTE = "reviewed_ok"
# Batch 模式：兩次 Gemini call 之間的最小間隔（每次 call 本身 ~6s，這個只是
# 在 Gemini 偶爾快速回應時防止打太快觸發 rate limit）
BATCH_INTER_CALL_SLEEP_SEC = 0.5
# 每 N 檔印一次 progress（含 ETA）
BATCH_PROGRESS_EVERY = 50


class StockBrief(TypedDict, total=False):
    code: str
    name: str
    finmind_industry: str | None
    market: str
    category: str                      # 'common' / 'etf' / 'reit' / 'preferred'
    market_cap_yi: float | None        # 億 TWD
    conference_summary: str | None     # 截斷後的法說會摘要文字
    conference_date: str | None


# ====== Step 1: Build stock brief from DB ======

def build_stock_brief(conn, code: str) -> StockBrief | None:
    """Pull all DB-side context needed to tag a single stock.

    Returns None if code not found in stock_info AND stock_universe.
    """
    info = conn.execute(
        "SELECT name, industry, market FROM stock_info WHERE code = ?", (code,)
    ).fetchone()
    if info:
        name, industry, market = info
    else:
        u = conn.execute(
            "SELECT stock_name, industry, market FROM stock_universe WHERE stock_id = ?",
            (code,),
        ).fetchone()
        if not u:
            return None
        name, industry, market = u

    cat_row = conn.execute(
        "SELECT category FROM stock_universe WHERE stock_id = ?", (code,)
    ).fetchone()
    category = cat_row[0] if cat_row else "common"

    mc_row = conn.execute(
        """SELECT market_cap FROM market_cap_snapshot
           WHERE stock_id = ? ORDER BY snapshot_date DESC LIMIT 1""",
        (code,),
    ).fetchone()
    market_cap_yi = (mc_row[0] / 100_000_000) if (mc_row and mc_row[0]) else None

    conf_row = conn.execute(
        """SELECT source_announce_date, summary FROM investor_conference_uploads
           WHERE stock_id = ? AND summary IS NOT NULL AND summary != ''
           ORDER BY source_announce_date DESC LIMIT 1""",
        (code,),
    ).fetchone()
    conference_summary = None
    conference_date = None
    if conf_row:
        conference_date = conf_row[0]
        conference_summary = conf_row[1][:CONFERENCE_SUMMARY_MAX_CHARS]

    return {
        "code": code,
        "name": name,
        "finmind_industry": industry,
        "market": market,
        "category": category,
        "market_cap_yi": market_cap_yi,
        "conference_summary": conference_summary,
        "conference_date": conference_date,
    }


# ====== Step 2: Render closed vocabulary for prompt + schema ======

def load_vocabulary(conn) -> tuple[list[dict], list[dict]]:
    """Return (level2_rows, level3_rows). Each row dict: tag/group_name/description."""
    level2 = [
        {"tag": r[0], "group_name": r[1], "description": r[2]}
        for r in conn.execute(
            """SELECT tag, group_name, description FROM tag_vocabulary
               WHERE level = 2 ORDER BY group_name, tag"""
        ).fetchall()
    ]
    level3 = [
        {"tag": r[0], "group_name": r[1], "description": r[2]}
        for r in conn.execute(
            """SELECT tag, group_name, description FROM tag_vocabulary
               WHERE level = 3 ORDER BY group_name, tag"""
        ).fetchall()
    ]
    return level2, level3


def render_vocabulary_section(rows: list[dict]) -> str:
    """Render tag list grouped by group_name; each tag with description."""
    if not rows:
        return "(無)"
    lines: list[str] = []
    current_group = None
    for r in rows:
        if r["group_name"] != current_group:
            current_group = r["group_name"]
            lines.append(f"\n【{current_group}】")
        lines.append(f"  - {r['tag']}：{r['description']}")
    return "\n".join(lines).strip()


# ====== Step 3: Build the actual prompt ======

PROMPT_TEMPLATE = """你是台股產業分類專家。下面給你一檔台股的基本資料，請從預定義的 tag 清單中選出最合適的分類：
- 一個 Level 2 主分類（primary_level2，必選；給同業估值比較用）
- 0 到 5 個 Level 3 概念股 tag（可疊加；無相關題材就回空陣列）

【股票資料】
代號：{code}
名稱：{name}
產業（FinMind 粗分類）：{finmind_industry}
市場：{market}
市值：{market_cap_str}
{conference_section}

【Level 2 子產業 vocabulary（必須從這裡選一個）】
{level2_section}

【Level 3 概念股 vocabulary（可疊加 0~5 個）】
{level3_section}

【判斷規則】
1. primary_level2 必須是上方 Level 2 清單中的精確 tag，不可自創、不可拼字錯誤
2. level3_tags 必須全部來自上方 Level 3 清單；若無明顯題材回 []
3. 業務多元的龍頭（例：鴻海、廣達、台達電）primary 選**最大營收佔比**的子產業；
   若各業務佔比接近且無單一明顯主業（兆元級電子代工巨獸），選 EMS_ODM大廠
4. 不確定時 confidence 標低（0.0~1.0）；對中小型股若你不熟其業務，請給 < 0.5

回傳 JSON（schema 已透過 response_schema enforce，請務必遵守 enum 約束）。
"""


def build_prompt(brief: StockBrief, level2_section: str, level3_section: str) -> str:
    if brief.get("market_cap_yi"):
        market_cap_str = f"約 {brief['market_cap_yi']:.0f} 億 TWD"
    else:
        market_cap_str = "(無資料)"

    if brief.get("conference_summary"):
        conference_section = (
            f"\n最新法說會摘要（{brief['conference_date']}，前 {CONFERENCE_SUMMARY_MAX_CHARS} 字）：\n"
            f"\"\"\"\n{brief['conference_summary']}\n\"\"\""
        )
    else:
        conference_section = "(無法說會資料)"

    return PROMPT_TEMPLATE.format(
        code=brief["code"],
        name=brief["name"],
        finmind_industry=brief.get("finmind_industry") or "(無)",
        market=brief.get("market") or "(無)",
        market_cap_str=market_cap_str,
        conference_section=conference_section,
        level2_section=level2_section,
        level3_section=level3_section,
    )


# ====== Step 4: Build Gemini response schema (uppercase Type per Gemini docs) ======

def build_response_schema(level2_tags: list[str], level3_tags: list[str]) -> dict:
    """Gemini structured-output schema (OpenAPI subset; types uppercase per Google docs).
    enum 強制 Gemini 只能回合法 tag — schema 層阻擋 hallucination。

    刻意不含 reasoning 欄位——實測對冷門小型股 Gemini 偶爾會在 reasoning 字串
    中途截斷整個 JSON，產生不合法 unparseable output。拿掉 reasoning 後只剩
    enum + number，Gemini 幾乎無法 truncate（enum 強制完整、number 短）。
    """
    return {
        "type": "OBJECT",
        "properties": {
            "primary_level2": {
                "type": "STRING",
                "enum": level2_tags,
                "description": "從 Level 2 子產業清單中選一個主分類（peer rank 用）",
            },
            "level3_tags": {
                "type": "ARRAY",
                "items": {
                    "type": "STRING",
                    "enum": level3_tags,
                },
                "description": "0~5 個概念股 tag，無相關題材回 []",
            },
            "confidence": {
                "type": "NUMBER",
                "description": "0.0~1.0 之間。中小型股不熟業務時應低於 0.5",
            },
        },
        "required": ["primary_level2", "level3_tags", "confidence"],
    }


# ====== Step 5: Gemini call ======

def call_gemini_tag(prompt: str, response_schema: dict) -> dict:
    """tagger 專用：打 Gemini 回 {primary_level2, level3_tags, confidence}。
    薄 wrapper，共用邏輯在 call_gemini_json。"""
    return call_gemini_json(
        prompt, response_schema, ("primary_level2", "level3_tags", "confidence")
    )


def call_gemini_json(
    prompt: str, response_schema: dict, required_keys: tuple[str, ...]
) -> dict:
    """強制回 JSON（符合 response_schema）。後端走 api.llm gateway（NIM / Gemini
    可切換）。retry / enum 驗證 / schema 轉換都在 gateway 內。函式名保留向後相容
    （detect_tag_drift 仍 import 它）。

    Returns parsed dict（保證含 required_keys）。
    Raises RuntimeError on permanent API error or persistent schema violation.
    """
    return llm.complete_json(
        prompt,
        response_schema,
        required_keys,
        temperature=LLM_TEMPERATURE,
        max_tokens=LLM_MAX_OUTPUT_TOKENS,
    )


# ====== Step 6: stock_tags 寫入 + batch universe 載入（--all 模式專用） ======

def load_batch_universe(
    conn, skip_existing: bool, limit: int | None, current_version: str
) -> list[str]:
    """全市場 common stocks（排除 ETF/REIT/特別股）。

    skip_existing=True（預設）的語意 2026-05-29 起從「跳過任何已有 tag 的個股」
    改為「**跳過已用當前 vocabulary 版本標過的個股**」。因此一次 batch 同時涵蓋：
      - 新 IPO（完全沒有 gemini tag）
      - vocab-drift 過期股（gemini tag 的 vocab_version ≠ 當前版 / 為 NULL / 'legacy'）
    這讓「bump VOCABULARY_VERSION + re-run seed_tags」後，下次 `tag_stocks --all`
    會自動把存量股補標到新版，不必另外加 flag。

    **有 manual is_primary override 的股票一律排除**（兩種模式都是）：人工已定案，
    gemini 不該再碰。否則 (a) 每次 batch 都浪費一次 Gemini call 重判它、(b)
    write_stock_tags 會把 gemini primary 寫成 is_primary=0，被 read path 當成假的
    Level 3 概念標籤污染顯示。排除後這兩個問題都不會發生，apply 提案保留的
    gemini level3 也不會被後續重標的 DELETE 清掉。

    skip_existing=False（--no-skip-existing）= 強制全量重標，忽略版本（但仍排除
    manual override）。limit 給 small batch 驗證用。
    """
    # 兩種模式共用：排除已有 manual is_primary 的股票（人工定案，不重標）
    no_manual = (
        "NOT EXISTS (SELECT 1 FROM stock_tags m "
        "WHERE m.code = u.stock_id AND m.source = 'manual' AND m.is_primary = 1)"
    )
    if skip_existing:
        sql = f"""
            SELECT u.stock_id FROM stock_universe u
            WHERE u.category = 'common'
              AND {no_manual}
              AND NOT EXISTS (
                  SELECT 1 FROM stock_tags t
                  WHERE t.code = u.stock_id
                    AND t.source = 'gemini'
                    AND t.vocab_version = ?
              )
            ORDER BY u.stock_id
        """
        params: tuple = (current_version,)
    else:
        sql = f"""
            SELECT u.stock_id FROM stock_universe u
            WHERE u.category = 'common'
              AND {no_manual}
            ORDER BY u.stock_id
        """
        params = ()
    # `if limit` 不能用——`--limit 0` 是合法 noop 請求，要區分 None 與 0
    if limit is not None:
        if limit < 0:
            raise ValueError(f"--limit must be >= 0, got {limit}")
        sql += f" LIMIT {int(limit)}"
    return [r[0] for r in conn.execute(sql, params).fetchall()]


def write_stock_tags(conn, code: str, result: dict, now: str) -> int:
    """把 Gemini 結果寫入 stock_tags（atomic upsert）。

    語意:
      - 先 DELETE 該 code 所有 source='gemini' row（保留 manual override）
      - primary_level2 → is_primary=1，但若該 code 已有 manual 的 is_primary=1
        row，gemini primary **完全略過不寫**（人工最高優先；避開 partial unique
        index IntegrityError，也避免 Level 2 tag 殘留成 is_primary=0 被當假 level3）。
        正常情況下這種股票已在 load_batch_universe 被排除，這裡是第二道防線。
      - level3_tags 每個 → is_primary=0
      - source='gemini'，vocab_version=當前 VOCABULARY_VERSION
      - confidence < LOW_CONFIDENCE_THRESHOLD → notes='manual_review_needed'

    用 DELETE + INSERT 而非 INSERT OR IGNORE 是為了避免多 process race 留下
    split-brain state（兩個 batch 同時跑時 INSERT OR IGNORE 會把不同 call 的
    row 混在一起）。整個流程在單一 transaction 內，commit 前其他 reader 看
    到的是舊狀態。

    回傳實際 INSERT 的 row 數。
    """
    primary = result["primary_level2"]
    level3 = result.get("level3_tags") or []
    conf = float(result["confidence"])
    notes = MANUAL_REVIEW_NOTE if conf < LOW_CONFIDENCE_THRESHOLD else None

    # 人工最高優先：撈出該 code 所有非 gemini（manual / seed）來源的 tag。
    #   - 若其中有 is_primary=1（manual override），gemini primary 降級為非主分類，
    #     否則會撞 idx_stock_tags_primary partial unique index。
    #   - 任何 gemini tag 若已被 manual 佔住（含 level3 概念重疊），直接 skip：
    #     PRIMARY KEY (code, tag) 不允許重複，且 manual 本來就優先，不必塞 gemini 副本。
    manual_rows = conn.execute(
        "SELECT tag, is_primary FROM stock_tags WHERE code = ? AND source != 'gemini'",
        (code,),
    ).fetchall()
    manual_tags = {r[0] for r in manual_rows}
    has_manual_primary = any(r[1] == 1 for r in manual_rows)

    rows: list[tuple] = []
    seen: set[str] = set()  # 防 Gemini 在 primary/level3 間或 level3 內重複回同 tag

    def _add(tag: str, is_primary: int) -> None:
        if tag in seen or tag in manual_tags:
            return
        seen.add(tag)
        rows.append((code, tag, is_primary, "gemini", conf, notes, VOCABULARY_VERSION, now))

    # 有 manual is_primary 時，gemini primary 完全不寫（而非降級成 is_primary=0）：
    # 一個 Level 2 tag 若留在 is_primary=0，read path（load_tags_for_codes）會把它
    # 當成假的 Level 3 概念標籤。正常這種股票已被 load_batch_universe 排除，此為防線。
    if not has_manual_primary:
        _add(primary, 1)
    for tag in level3:
        _add(tag, 0)

    conn.execute(
        "DELETE FROM stock_tags WHERE code = ? AND source = 'gemini'", (code,)
    )
    cur = conn.executemany(
        """INSERT INTO stock_tags
           (code, tag, is_primary, source, confidence, notes, vocab_version, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    return cur.rowcount or 0


def _format_eta(elapsed_sec: float, done: int, total: int) -> str:
    if done == 0:
        return "—"
    rate = elapsed_sec / done  # sec per stock
    remaining = (total - done) * rate
    if remaining < 60:
        return f"{int(remaining)}s"
    if remaining < 3600:
        return f"{int(remaining / 60)}m{int(remaining % 60)}s"
    h = int(remaining / 3600)
    m = int((remaining % 3600) / 60)
    return f"{h}h{m}m"


# ====== CLI ======

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="只組 prompt 印出來，完全不打 Gemini API（dev / debug）",
    )
    mode.add_argument(
        "--sample",
        action="store_true",
        help="實打 Gemini API，印結果但不寫 DB（sample 驗證）",
    )
    mode.add_argument(
        "--all",
        action="store_true",
        help="跑全市場 common stocks，寫入 stock_tags（Phase B 全量 batch）",
    )
    parser.add_argument(
        "--code",
        help="逗號分隔的股票代號（搭配 --dry-run / --sample 用，例：--code 2330,2382）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="--all 模式專用：只跑前 N 檔（給驗證用）",
    )
    parser.add_argument(
        "--no-skip-existing",
        action="store_true",
        help="--all 模式：不要 skip 已有 tag 的個股（預設會 skip 方便 resume）",
    )
    parser.add_argument(
        "--show-schema",
        action="store_true",
        help="額外印出 response_schema（檢查 enum 是否含預期 tag）",
    )
    return parser.parse_args()


def _print_result(brief: StockBrief, result: dict, elapsed_ms: int) -> None:
    """格式化單檔結果，one-block-per-stock 方便人眼掃。"""
    primary = result["primary_level2"]
    level3 = result["level3_tags"] or []
    conf = result["confidence"]
    conf_marker = "✓" if conf >= 0.8 else ("?" if conf >= 0.5 else "⚠")
    print(f"  primary    : {primary}")
    print(f"  level3     : {level3 if level3 else '(無概念)'}")
    print(f"  confidence : {conf:.2f} {conf_marker}")
    print(f"  finmind ind: {brief.get('finmind_industry') or '(無)'}")
    print(f"  elapsed    : {elapsed_ms} ms")


def _run_interactive(args, conn, level2_section, level3_section, schema) -> int:
    """處理 --dry-run / --sample 模式（單檔或少量檔列印）。"""
    if not args.code:
        print("ERROR: --dry-run / --sample 需要 --code", file=sys.stderr)
        return 2
    codes = [c.strip() for c in args.code.split(",") if c.strip()]
    if not codes:
        print("ERROR: no codes provided", file=sys.stderr)
        return 2

    sep = "=" * 70
    n_ok = 0
    n_skip = 0
    n_err = 0
    for i, code in enumerate(codes):
        brief = build_stock_brief(conn, code)
        if brief is None:
            print(f"[{code}] not found in stock_info / stock_universe — skip",
                  file=sys.stderr)
            n_skip += 1
            continue
        if brief.get("category") in SKIPPED_CATEGORIES:
            print(
                f"[{code} {brief['name']}] category={brief['category']} — "
                f"LLM tagging 不處理 ETF/REIT/特別股，下個分支用 hard-coded 規則",
                file=sys.stderr,
            )
            n_skip += 1
            continue
        prompt = build_prompt(brief, level2_section, level3_section)

        mc = brief.get("market_cap_yi")
        mc_str = f"{mc:.0f}億" if mc else "N/A"
        print(sep)
        print(f"[{i+1}/{len(codes)}] CODE: {code}  NAME: {brief['name']}  市值: {mc_str}")
        print(sep)

        if args.dry_run:
            print(prompt)
            print()
            n_ok += 1
            continue

        try:
            t0 = time.time()
            result = call_gemini_tag(prompt, schema)
            elapsed_ms = int((time.time() - t0) * 1000)
            _print_result(brief, result, elapsed_ms)
            n_ok += 1
        except Exception as e:
            print(f"  ERROR: {e}", file=sys.stderr)
            n_err += 1
        print()

    if args.sample:
        print(sep)
        print(f"SUMMARY: ok={n_ok}  skip={n_skip}  err={n_err}  total={len(codes)}")
        print(sep)
    return 0 if n_err == 0 else 1


def _run_batch(args, conn, level2_section, level3_section, schema) -> int:
    """處理 --all 模式：全市場 batch 寫入 stock_tags + 整合 etl_runs。"""
    skip_existing = not args.no_skip_existing
    codes = load_batch_universe(
        conn, skip_existing=skip_existing, limit=args.limit,
        current_version=VOCABULARY_VERSION,
    )
    if not codes:
        print(f"Universe 為空：所有 common 股票都已用 vocabulary {VOCABULARY_VERSION} "
              "標過（或 stock_universe 沒資料）。如要強制全量重標用 --no-skip-existing",
              file=sys.stderr)
        return 0

    print(f"Batch tagging {len(codes)} stocks "
          f"(skip_existing={skip_existing}, limit={args.limit}, "
          f"vocab={VOCABULARY_VERSION})")
    if skip_existing:
        print("  ↳ 含新 IPO + vocab_version 落後當前版的 drift 重標股")
    print(f"預估時間 ~{len(codes) * 7 // 60} 分鐘、預估成本 ~${len(codes) * 0.002:.2f} USD")
    print()

    run_id = run_log.start_run("tag_stocks", source=llm.run_source())
    t_start = time.time()
    n_ok = 0
    n_err = 0
    n_low_conf = 0
    n_rows_inserted = 0
    failed: list[str] = []
    last_err: str | None = None

    try:
        for i, code in enumerate(codes):
            brief = build_stock_brief(conn, code)
            if brief is None:
                # 在 universe 但 stock_info 缺資料，當作失敗
                failed.append(code)
                n_err += 1
                print(f"[{i+1}/{len(codes)}] {code} ERR: no stock_info/universe row",
                      file=sys.stderr)
                continue
            if brief.get("category") in SKIPPED_CATEGORIES:
                # universe SQL 已 filter，理論上不會到這
                continue

            prompt = build_prompt(brief, level2_section, level3_section)
            try:
                result = call_gemini_tag(prompt, schema)
                now = datetime.now().isoformat(timespec="seconds")
                inserted = write_stock_tags(conn, code, result, now)
                n_rows_inserted += inserted
                if result["confidence"] < LOW_CONFIDENCE_THRESHOLD:
                    n_low_conf += 1
                n_ok += 1
            except Exception as e:
                failed.append(code)
                n_err += 1
                last_err = str(e)
                print(f"[{i+1}/{len(codes)}] {code} {brief['name']} ERR: {e}",
                      file=sys.stderr)

            done = i + 1
            if done % BATCH_PROGRESS_EVERY == 0 or done == len(codes):
                elapsed = time.time() - t_start
                eta = _format_eta(elapsed, done, len(codes))
                pct = 100 * done / len(codes)
                print(f"  [{done}/{len(codes)}] ({pct:.1f}%) "
                      f"ok={n_ok} err={n_err} low_conf={n_low_conf} "
                      f"rows={n_rows_inserted}  eta={eta}")

            time.sleep(BATCH_INTER_CALL_SLEEP_SEC)
    except KeyboardInterrupt:
        print("\n中斷。已寫入的 tag 保留，可用 --all 加 --skip-existing(預設) resume",
              file=sys.stderr)
        run_log.finish_run(
            run_id,
            status="cancelled",
            rows_inserted=n_rows_inserted,
            codes_attempted=len(codes),
            codes_succeeded=n_ok,
            failed_codes=failed or None,
            error_msg="KeyboardInterrupt",
        )
        return 130

    status = "success" if n_err == 0 else ("error" if n_ok == 0 else "success")
    run_log.finish_run(
        run_id,
        status=status,
        returncode=0 if n_err == 0 else 1,
        rows_inserted=n_rows_inserted,
        codes_attempted=len(codes),
        codes_succeeded=n_ok,
        failed_codes=failed or None,
        error_msg=last_err if n_err else None,
    )

    elapsed_min = (time.time() - t_start) / 60
    print()
    print("=" * 70)
    print(f"BATCH SUMMARY  total={len(codes)}  ok={n_ok}  err={n_err}  "
          f"low_conf={n_low_conf}  rows_inserted={n_rows_inserted}  "
          f"elapsed={elapsed_min:.1f}min")
    print("=" * 70)
    if n_low_conf:
        print(f"⚠ {n_low_conf} 檔 confidence < {LOW_CONFIDENCE_THRESHOLD}，"
              f"已標 notes='{MANUAL_REVIEW_NOTE}'，建議人工檢查")
    if failed:
        print(f"❌ {len(failed)} 檔失敗: {failed[:20]}{'...' if len(failed) > 20 else ''}")
    return 0 if n_err == 0 else 1


def main() -> int:
    args = parse_args()

    conn = connect()
    try:
        level2_rows, level3_rows = load_vocabulary(conn)
        if not level2_rows or not level3_rows:
            print(
                "ERROR: tag_vocabulary empty. Run `python -m etl.init.seed_tags` first.",
                file=sys.stderr,
            )
            return 1

        level2_section = render_vocabulary_section(level2_rows)
        level3_section = render_vocabulary_section(level3_rows)
        level2_tags = [r["tag"] for r in level2_rows]
        level3_tags = [r["tag"] for r in level3_rows]
        schema = build_response_schema(level2_tags, level3_tags)

        if args.show_schema:
            print("=" * 70)
            print("RESPONSE SCHEMA")
            print("=" * 70)
            print(json.dumps(schema, ensure_ascii=False, indent=2))
            print()

        if args.all:
            return _run_batch(args, conn, level2_section, level3_section, schema)
        return _run_interactive(args, conn, level2_section, level3_section, schema)
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
