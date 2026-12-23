"""News ETL: 鉅亨 (cnyes) tw_stock_news → 過濾到 watchlist → LLM analyze → DB。

兩階段 pipeline:
  1. fetch_pending:  從鉅亨 API 拉新聞 → INSERT OR IGNORE 到 news_articles
                     （URL UNIQUE 自動 dedupe；analyzed_at 留 NULL 等下階段）
  2. analyze_pending: 撈 analyzed_at IS NULL 的 article → Gemini analyze
                     → UPDATE article + INSERT forward_statements

兩階段拆開的原因:
  - 拉新聞便宜（HTTP only），Gemini 貴（每篇 ~$0.003）
  - 拉新聞失敗（網路/反爬）不該擋 analyze 既有 pending
  - 將來想 re-analyze（vocabulary 改了 / 改 prompt）只跑階段 2

預設 scope: watchlist ∪ 四模式 picks Top N。
`--from-universe N` = 市值 ≥ N 億的全市場 ∪ watchlist（常駐排程用 300）。
`--no-picks` 縮回只 watchlist；`--code` 完全 override。

注意 fetch 是抓鉅亨「最新台股新聞」feed 前 `--max-pages` 頁再用 scope 過濾，
不是逐檔撈。放大 scope 要同時拉高 `--max-pages` 才接得住更多檔的新聞。

Run:
    # 全套（fetch + analyze）, 預設 scope
    python -m etl.update_news

    # 常駐排程用：市值 ≥ 300 億全市場 ∪ watchlist，掃 15 頁
    python -m etl.update_news --from-universe 300 --max-pages 15 --limit-analyze 200

    # 只跑分析（resume 中斷的 batch）
    python -m etl.update_news --analyze-only

    # 跑特定 codes
    python -m etl.update_news --code 2330,2454,2382

    # 預估成本不真打 Gemini
    python -m etl.update_news --dry-run
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Iterable

import requests

from api import llm
from api.news_analyzer import analyze_article
from etl import run_log
from etl.db import connect, load_universe_by_market_cap, load_watchlist

# ====== 鉅亨 API 設定 ======
CNYES_LIST_URL = "https://api.cnyes.com/media/api/v1/newslist/category/tw_stock_news"
CNYES_ARTICLE_URL_TMPL = "https://news.cnyes.com/news/id/{news_id}"
CNYES_HTTP_TIMEOUT = 20
CNYES_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

# `otherProduct` 格式："TWS:2454:STOCK:COMMON" — 抓 TWS: 後面、:STOCK 前面的 code
OTHER_PRODUCT_TWS_RE = re.compile(r"TWS:(\d{4,6}[A-Z]?):STOCK")

# 一次 ETL 拉幾頁（每頁 30 篇）。對 watchlist scope 而言 1-2 頁通常涵蓋當日所有相關
DEFAULT_MAX_PAGES = 2

# 兩階段之間的限速
SLEEP_BETWEEN_PAGES_SEC = 0.5
SLEEP_BETWEEN_ANALYSES_SEC = 0.3

# Analyze stage 的成本估算（給 dry-run 印出來）
COST_PER_ARTICLE_USD = 0.003
# 單篇分析最多重試幾輪 cron 才放棄。刻意設得比一次 run 內的 llm.RETRY_MAX 高一階：
# 那層擋的是「這次呼叫的瞬時抖動」，這層擋的是「後端整段壞掉」（模型 EOL、
# response_format 不相容），必須跨 run 才等得到人來修。
MAX_ANALYZE_ATTEMPTS = 6


def _fetch_cnyes_page(page: int) -> list[dict[str, Any]]:
    """抓鉅亨 tw_stock_news 第 N 頁。回傳 raw items list。"""
    r = requests.get(
        CNYES_LIST_URL,
        params={"page": page, "limit": 30},
        headers={"User-Agent": CNYES_USER_AGENT},
        timeout=CNYES_HTTP_TIMEOUT,
    )
    r.raise_for_status()
    data = r.json()
    return ((data.get("items") or {}).get("data") or [])


def _strip_html(text: str) -> str:
    """鉅亨 content 是 HTML-escaped paragraphs。簡單去 tag + unescape entities。"""
    if not text:
        return ""
    # cnyes 包了一層 entity encoding 又包 tag，先 unescape 再去 tag
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_primary_stock(other_product: list[str]) -> str | None:
    """從 otherProduct (e.g. ['TWS:2330:STOCK:COMMON', ...]) 抽第一檔股票 code。"""
    if not other_product:
        return None
    for entry in other_product:
        m = OTHER_PRODUCT_TWS_RE.match(entry)
        if m:
            return m.group(1)
    return None


def _ts_to_iso(unix_ts: int | float) -> str:
    """鉅亨 publishAt 是 unix timestamp。轉 ISO8601 (Asia/Taipei localtime 較直覺)。"""
    try:
        dt = datetime.fromtimestamp(int(unix_ts))
        return dt.isoformat(timespec="seconds")
    except (ValueError, TypeError, OSError):
        return ""


def parse_cnyes_item(item: dict[str, Any]) -> dict[str, Any] | None:
    """把 cnyes API item 轉成我們的 news_articles row dict。

    回傳 None 表示無法解析（缺 stock attribution / 缺必要欄位）。
    """
    news_id = item.get("newsId")
    title = item.get("title")
    if not news_id or not title:
        return None
    primary_stock = _extract_primary_stock(item.get("otherProduct") or [])
    if not primary_stock:
        return None
    return {
        "stock_id": primary_stock,
        "source": "cnyes",
        "source_id": str(news_id),
        "url": CNYES_ARTICLE_URL_TMPL.format(news_id=news_id),
        "title": title,
        "published_at": _ts_to_iso(item.get("publishAt") or 0),
        "content": _strip_html(item.get("content") or ""),
    }


# ====== 階段 1：fetch + store (no LLM) ======

def fetch_and_store(
    conn,
    *,
    watchlist_codes: set[str],
    max_pages: int = DEFAULT_MAX_PAGES,
) -> dict[str, int]:
    """從鉅亨拉 max_pages 頁，過濾到 watchlist，INSERT OR IGNORE。

    回傳 stats {fetched, in_watchlist, inserted, dup}。
    """
    now = datetime.now().isoformat(timespec="seconds")
    fetched = 0
    in_watchlist = 0
    inserted = 0
    dup = 0
    for page in range(1, max_pages + 1):
        try:
            items = _fetch_cnyes_page(page)
        except Exception as e:
            print(f"  cnyes page {page} fetch failed: {e}", file=sys.stderr)
            break
        if not items:
            break
        for raw in items:
            fetched += 1
            row = parse_cnyes_item(raw)
            if row is None:
                continue
            if row["stock_id"] not in watchlist_codes:
                continue
            in_watchlist += 1
            cur = conn.execute(
                """INSERT OR IGNORE INTO news_articles
                   (stock_id, source, source_id, url, title, published_at,
                    content, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    row["stock_id"], row["source"], row["source_id"],
                    row["url"], row["title"], row["published_at"],
                    row["content"], now,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
            else:
                dup += 1
        conn.commit()
        time.sleep(SLEEP_BETWEEN_PAGES_SEC)
    return {
        "fetched": fetched,
        "in_watchlist": in_watchlist,
        "inserted": inserted,
        "dup": dup,
    }


# ====== 階段 2：analyze pending (LLM) ======

def analyze_pending(
    conn,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    workers: int = 1,
) -> dict[str, int]:
    """撈 analyzed_at IS NULL 的 articles，逐筆 Gemini analyze，
    UPDATE article 並 INSERT forward_statements。回傳 stats。
    """
    sql = f"""SELECT id, stock_id, source, url, title, published_at, content
             FROM news_articles
             WHERE analyzed_at IS NULL AND analyze_attempts < {MAX_ANALYZE_ATTEMPTS}
             ORDER BY published_at DESC"""
    if limit:
        sql += f" LIMIT {int(limit)}"
    rows = conn.execute(sql).fetchall()

    n = len(rows)
    if dry_run:
        est_cost = n * COST_PER_ARTICLE_USD
        print(f"  [dry-run] {n} 篇待分析, 預估 ~${est_cost:.2f}")
        return {"pending": n, "analyzed": 0, "failed": 0, "fwd_inserted": 0}

    analyzed = failed = fwd_inserted = 0
    now = datetime.now().isoformat(timespec="seconds")

    def _call(row):
        """只做 LLM 呼叫，不碰 DB —— 併發時這支跑在 worker thread 上。"""
        art_id, stock_id, source, url, title, published_at, content = row
        try:
            return row, analyze_article(
                stock_id=stock_id,
                title=title,
                content=content or "",
                source=source,
                published_at=published_at,
            ), None
        except Exception as e:  # noqa: BLE001
            return row, None, e

    # 回補模式：gateway 的 RPM 節流是 thread-safe（`_throttle_wait` 有鎖），所以併發
    # 只會提高「同時 in-flight 的請求數」，總速率仍受 gateway 的 rpm 管。循序時單篇 ~54s
    # 只用到允許速率的 3%（1.1 RPM vs 38 RPM）。
    # **DB 寫入一律留在主執行緒** —— sqlite 連線不跨 thread 共用，且逐篇 commit 讓
    # 中途中斷也保住已完成的部分（回補動輒數小時，不能全有全無）。
    pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
    try:
        # 每日 cron 走 workers=1 的 generator，行為與原本完全一致
        results = pool.map(_call, rows) if pool else (_call(r) for r in rows)
        for row, result, exc in results:
            art_id, stock_id = row[0], row[1]
            if exc is not None:
                e = exc
                # provider 打不通（限流/5xx）= 這篇根本沒被評估，只記錯誤不計次，
                # 否則一次限流風暴就把大批文章推向 MAX_ANALYZE_ATTEMPTS 永久放棄。
                if isinstance(e, llm.ProviderUnavailable):
                    conn.execute(
                        "UPDATE news_articles SET analyze_error = ? WHERE id = ?",
                        (str(e)[:300], art_id),
                    )
                    conn.commit()
                    failed += 1
                    print(f"  {art_id} {stock_id} 限流跳過（不計次）", file=sys.stderr)
                    continue
                # 只記錯誤與次數，**不寫 analyzed_at** —— 待辦查詢靠 analyzed_at IS NULL，
                # 一併寫下去會讓這篇永久除名（2026-08 事故根因）。次數達 MAX_ANALYZE_ATTEMPTS
                # 才真正放棄，所以 gateway 修好後積壓會自動被撿回來。
                conn.execute(
                    "UPDATE news_articles SET analyze_error = ?, "
                    "analyze_attempts = analyze_attempts + 1 WHERE id = ?",
                    (str(e)[:300], art_id),
                )
                conn.commit()
                failed += 1
                print(f"  {art_id} {stock_id} ERR: {e}", file=sys.stderr)
                continue

            conn.execute(
                """UPDATE news_articles SET
                     summary = ?, category = ?, sentiment = ?,
                     analyzer_model = ?, analyzed_at = ?,
                     analyze_error = NULL, analyze_attempts = analyze_attempts + 1
                   WHERE id = ?""",
                (
                    result.get("summary"), result.get("category"),
                    result.get("sentiment"),
                    # provider 失效切換後 current_model() 只會回主用 → 用分析器
                    # 實際回報的那顆，否則 analyzer_model 會記錯
                    result.get("analyzer_model") or llm.current_model(),
                    now, art_id,
                ),
            )
            for fs in (result.get("forward_statements") or []):
                conn.execute(
                    """INSERT INTO news_forward_statements
                       (article_id, stock_id, period, metric, direction, value, confidence, extracted_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        art_id, stock_id,
                        fs.get("period") or "未說明",
                        fs.get("metric") or "其他",
                        fs.get("direction") or "未說明",
                        fs.get("value"),
                        fs.get("confidence") or "預估",
                        now,
                    ),
                )
                fwd_inserted += 1
            conn.commit()
            analyzed += 1
            if workers <= 1:
                time.sleep(SLEEP_BETWEEN_ANALYSES_SEC)

    finally:
        if pool:
            pool.shutdown(wait=True)

    return {
        "pending": n,
        "analyzed": analyzed,
        "failed": failed,
        "fwd_inserted": fwd_inserted,
    }


# ====== CLI ======

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--code",
        help="逗號分隔 codes（取代 watchlist scope）。例：--code 2330,2454",
    )
    p.add_argument(
        "--fetch-only",
        action="store_true",
        help="只跑 fetch + store，不跑 LLM analyze",
    )
    p.add_argument(
        "--analyze-only",
        action="store_true",
        help="只跑 analyze（不 fetch 新文章）。用來 resume 中斷的 batch",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="估算待分析篇數 + 成本，不真打 Gemini",
    )
    p.add_argument(
        "--max-pages",
        type=int,
        default=DEFAULT_MAX_PAGES,
        help=f"鉅亨 fetch 抓幾頁（每頁 30 篇）。預設 {DEFAULT_MAX_PAGES}",
    )
    p.add_argument(
        "--limit-analyze",
        type=int,
        help="本次 analyze 最多處理 N 篇（cost control）",
    )
    p.add_argument(
        "--workers",
        type=int,
        default=1,
        help="LLM 併發數（預設 1 = 循序，每日 cron 用）。回補積壓時調高；"
             "總速率仍受 llm-gateway 的兩層 rpm 管控（key 240 / NIM 後端 38），不會超打。"
             "不得超過 gateway 給這把 key 的 max_parallel_requests（3），超過的會直接吃 429。",
    )
    p.add_argument(
        "--from-universe",
        type=float,
        metavar="MIN_CAP_YI",
        help="scope = 市值 ≥ N 億的全市場 ∪ watchlist（取代 watchlist+picks 預設）。"
             "常駐排程用 --from-universe 300。例：--from-universe 300",
    )
    p.add_argument(
        "--no-picks",
        action="store_true",
        help="預設 scope = watchlist ∪ 4 個 picks 模式 Top N。加此 flag 縮回只 watchlist",
    )
    return p.parse_args()


def _get_picks_universe_codes() -> set[str]:
    """跑 4 個 picks 模式拿 Top N codes 的 union，含 overflow（核心價值）。

    為了避免新聞 ETL 漏抓系統推薦給使用者看的個股 — watchlist 是「個人關注」、
    picks 是「系統建議」，兩個 union 才是使用者真正會在 UI 看到的個股集合。

    cost: 4 個 picks function 各跑一次（~10-15s 總共），module cache 已 warm
    後就快了。每天 ETL 跑一次成本可接受。
    """
    from api.services import (
        Thresholds,
        weekly_picks,
        weekly_core_picks,
        weekly_growth_picks,
        weekly_breakout_picks,
    )

    codes: set[str] = set()
    t = Thresholds()
    try:
        # 波段回檔: limit 20, 100億+
        for r in (weekly_picks(t, limit=20, min_cap_yi=100).get("rows") or []):
            codes.add(r["code"])
        # 核心價值: limit 20, 1000億+；加 overflow 補榜
        core = weekly_core_picks(t, limit=20, min_cap_yi=1000)
        for r in (core.get("rows") or []) + (core.get("overflow") or []):
            codes.add(r["code"])
        # 核心成長: limit 15, 500億+
        for r in (weekly_growth_picks(t, limit=15, min_cap_yi=500).get("rows") or []):
            codes.add(r["code"])
        # 強勢創高: limit 15, 100億+
        for r in (weekly_breakout_picks(t, limit=15, min_cap_yi=100).get("rows") or []):
            codes.add(r["code"])
    except Exception as e:
        print(f"  WARN picks universe load failed: {e}", file=sys.stderr)
    return codes


def _resolve_scope(args) -> set[str]:
    if args.code:
        return {c.strip() for c in args.code.split(",") if c.strip()}
    if args.from_universe and args.from_universe > 0:
        # 市值門檻 universe ∪ watchlist：watchlist 可能含 < 門檻 的小型股，
        # 使用者明確關注的不該被市值門檻濾掉。
        return set(load_universe_by_market_cap(args.from_universe)) | set(load_watchlist())
    codes = set(load_watchlist())
    if not args.no_picks:
        codes |= _get_picks_universe_codes()
    return codes


def main() -> int:
    args = parse_args()
    if args.fetch_only and args.analyze_only:
        print("ERROR: --fetch-only 跟 --analyze-only 互斥", file=sys.stderr)
        return 2

    run_id = run_log.start_run("update_news", source="cnyes")
    rows_inserted_total = 0
    errors: list[str] = []
    try:
        conn = connect()
        try:
            scope = _resolve_scope(args)
            if args.code:
                scope_desc = "--code override"
            elif args.from_universe and args.from_universe > 0:
                scope_desc = f"市值≥{args.from_universe:g}億 universe ∪ watchlist"
            elif args.no_picks:
                scope_desc = "watchlist only (--no-picks)"
            else:
                scope_desc = "watchlist + 4 modes picks Top N"
            print(f"Scope: {len(scope)} 檔（{scope_desc}）")

            # Stage 1: fetch
            if not args.analyze_only:
                print(f"=== Stage 1: fetch (鉅亨, {args.max_pages} 頁) ===")
                if args.dry_run:
                    print("  [dry-run] 跳過 fetch")
                else:
                    fs = fetch_and_store(
                        conn,
                        watchlist_codes=scope,
                        max_pages=args.max_pages,
                    )
                    print(
                        f"  fetched={fs['fetched']} in_scope={fs['in_watchlist']} "
                        f"inserted={fs['inserted']} dup={fs['dup']}"
                    )
                    rows_inserted_total += fs["inserted"]

            # Stage 2: analyze
            if not args.fetch_only:
                print()
                print(f"=== Stage 2: LLM analyze ({llm.current_model()}, workers={max(1, args.workers)}) ===")
                a = analyze_pending(
                    conn, limit=args.limit_analyze, dry_run=args.dry_run,
                    workers=max(1, args.workers),
                )
                print(
                    f"  pending={a['pending']} analyzed={a['analyzed']} "
                    f"failed={a['failed']} fwd_inserted={a['fwd_inserted']}"
                )
                rows_inserted_total += a["analyzed"] + a["fwd_inserted"]
                if a["failed"]:
                    errors.append(
                        f"{a['failed']}/{a['pending']} articles failed analyze"
                    )
        finally:
            conn.close()

        run_log.finish_run(
            run_id,
            # 2026-08：這行原本是 `"success" if not errors else "success"` —— 兩個
            # 分支都回 success，於是 LLM 全滅三個月、每天 log 都寫著「N articles
            # failed analyze」，/etl-monitor 卻一路綠燈。分析失敗要看得見。
            status="success" if not errors else "partial",
            rows_inserted=rows_inserted_total,
            error_msg="; ".join(errors) if errors else None,
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id,
            status="error",
            error_msg=str(e),
            returncode=1,
        )
        raise


if __name__ == "__main__":
    raise SystemExit(main())
