from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from api.asof import chips_neutral as _chips_neutral
from api.asof import connect_as_of, current_as_of
from api.asof import today as _today
from etl.db import INCOME_ANCHOR_SQL, connect as _connect_live


def connect():
    """取得資料庫連線。

    as-of 模式下（`api.asof.as_of(...)` context 內）回傳一個只看得到該日為止
    資料的唯讀連線 —— 本檔數百條 SQL 因此無需改寫即成為 point-in-time 查詢。
    非 as-of 模式行為與過去完全相同。
    """
    d = current_as_of()
    return _connect_live() if d is None else connect_as_of(d)

DEFAULTS = {
    "lookback_months": 6,
    "near_support_pct": 3.0,
    "trend_window": 10,
    "bounce_lookback_days": 5,
    "volume_ma_window": 10,
    "revenue_lookback_months": 3,
    "revenue_yoy_threshold": 0.0,
    "stale_days_warn": 3,
}

KEY_METRICS = [
    ("Revenue", "營收"),
    ("GrossProfit", "毛利"),
    ("OperatingIncome", "營業利益"),
    ("IncomeAfterTaxes", "稅後淨利"),
    ("EPS", "EPS"),
]

BALANCE_METRICS = ["TotalAssets", "Liabilities", "Equity"]
CASHFLOW_METRICS = [
    "CashFlowsFromOperatingActivities",
    "PropertyAndPlantAndEquipment",
]


PEER_MIN_MARKET_CAP = 1_000_000_000  # 10 億 TWD — 過濾微型股噪音
PEER_MIN_N = 5  # 樣本 < 5 不顯示中位數（沒意義）

# ─────────────────────────────────────────────────────────────────────
# Module-level cache for universe-level pre-computations (peer ranks +
# bonus lookups). Refresh TTL=300 sec — picks 內外資料一天才新一筆，5 分
# 鐘內絕對夠 fresh；每天清晨資料更新後第一個請求自動 refresh，後續查詢
# 直接 in-memory lookup（< 1ms）。
#
# 取代舊版「caller 預算 lookup pass-in」的 fragile pattern — score_stock /
# weekly_*_picks / watchlist_dashboard 都吃同一份 cache，分數一致性自動
# 保證，不會「加新 rule 漏改 score_stock」。
# ─────────────────────────────────────────────────────────────────────
_PEER_CACHE_TTL_SEC = 300

# cache key = as-of 日期（線上模式為 None）。回測會在同一個 process 內掃過
# 上百個日期，若不分鍵就會拿到別天算出來的 peer rank —— 那是最隱蔽的一種
# look-ahead（分數看起來合理，但同儕基準來自未來）。
# as-of 模式不設 TTL：該日的結果是確定值，不會過期。
_peer_ranks_cache: dict[str | None, tuple[float, dict[str, dict[str, float | None]]]] = {}
_growth_bonus_cache: dict[str | None, tuple[float, dict[str, dict[str, Any]]]] = {}
_core_bonus_cache: dict[str | None, tuple[float, dict[str, Any]]] = {}


def _cache_get(store: dict, compute, default=None):
    """as-of 分鍵的 TTL cache。線上模式沿用 300 秒 TTL，as-of 模式永久有效。"""
    import time as _time
    key = current_as_of()
    now = _time.time()
    hit = store.get(key)
    if hit is not None and (key is not None or now <= hit[0]):
        return hit[1]
    try:
        value = compute()
    except Exception:
        if default is None:
            raise
        value = default
    store[key] = (now + _PEER_CACHE_TTL_SEC, value)
    return value


def _get_peer_ranks_cached() -> dict[str, dict[str, float | None]]:
    """全市場 code → {per_rank, pbr_rank, dy_rank}，跟 weekly_core_picks 一致。"""
    def _compute():
        conn = connect()
        try:
            return _compute_peer_ranks_bulk(conn, _build_peer_group_map(conn))
        finally:
            conn.close()
    return _cache_get(_peer_ranks_cache, _compute)


def _get_growth_bonus_lookup_cached() -> dict[str, dict[str, Any]]:
    return _cache_get(_growth_bonus_cache, _compute_growth_peer_bonus_lookup, default={})


def _get_core_bonus_lookup_cached() -> dict[str, dict[str, Any]]:
    return _cache_get(_core_bonus_cache, _compute_core_peer_bonus_lookup, default={})


def _quantile(values: list[float], q: float) -> float:
    """從升冪 sorted list 算 q (0..1) 分位，linear interpolation。
    這個跟同檔案下方的 `_percentile(value, sorted_vals)` 是不同函式
    （那個是 binary-search value→percentile，這個是 quantile→value）。"""
    if not values:
        return 0.0
    idx = q * (len(values) - 1)
    lo, hi = int(idx), min(int(idx) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (idx - lo)


def _stats_from_sorted(values: list[float], self_value: float | None) -> dict[str, Any]:
    """從已排序（升冪）的 peer values 算 median / p25 / p75 / self_rank /
    self_vs_median_pct。values 必須先過濾完。"""
    if len(values) < PEER_MIN_N:
        return {"n": len(values), "median": None}
    median = _quantile(values, 0.5)
    p25 = _quantile(values, 0.25)
    p75 = _quantile(values, 0.75)
    self_rank = None
    if self_value is not None:
        below = sum(1 for v in values if v < self_value)
        self_rank = below / len(values)
    return {
        "n": len(values),
        "median": round(median, 2),
        "p25": round(p25, 2),
        "p75": round(p75, 2),
        "self_rank": round(self_rank, 2) if self_rank is not None else None,
        "self_vs_median_pct": (
            round((self_value - median) / median * 100, 1)
            if self_value is not None and median
            else None
        ),
    }


def _rank_in(value: float, sorted_list: list[float]) -> float | None:
    """value 在升冪 list 中的位置 (0..1)。0 = 最低。"""
    if not sorted_list:
        return None
    below = sum(1 for v in sorted_list if v < value)
    return below / len(sorted_list)


def load_tags_for_codes(conn, codes: list[str]) -> dict[str, dict[str, Any]]:
    """Bulk-load stock_tags 給定 codes 的 tag 資料，回傳 {code: tag_info}。

    每個 tag_info dict 結構:
      {
        "primary": "<Level 2 tag>",   # primary_level2，None 表示該股未 tagged
        "primary_group": "<group>",   # tag_vocabulary 對應 group_name（半導體/服務 etc）
        "level3": ["<tag1>", ...],   # Level 3 概念股 tag list（依字母順序），可為 []
        "low_conf": bool,             # 是否標 manual_review_needed
        "source": "gemini" | "manual" # 主分類的來源
      }

    沒在 stock_tags 出現的 code 直接從結果省略（caller 拿 .get(code, {}) 即可）。
    給 stock_detail / picks / market_scan 等 endpoint 各別呼叫一次，
    bulk-load 避免 N+1 query。
    """
    if not codes:
        return {}

    def _default() -> dict[str, Any]:
        return {
            "primary": None,
            "primary_group": None,
            "level3": [],
            "low_conf": False,
            "source": None,
        }

    placeholders = ",".join("?" * len(codes))
    rows = conn.execute(
        f"""
        SELECT t.code, t.tag, t.is_primary, t.source, t.notes, v.group_name, v.level
        FROM stock_tags t
        LEFT JOIN tag_vocabulary v ON v.tag = t.tag
        WHERE t.code IN ({placeholders})
        """,
        codes,
    ).fetchall()

    # Pre-init 每個 code 一份 default，未在 stock_tags 出現的 code 也回得完整結構
    out: dict[str, dict[str, Any]] = {c: _default() for c in codes}
    for code, tag, is_primary, source, notes, group_name, level in rows:
        slot = out[code]
        if is_primary:
            slot["primary"] = tag
            slot["primary_group"] = group_name
            slot["source"] = source
            if notes == "manual_review_needed":
                slot["low_conf"] = True
        else:
            slot["level3"].append(tag)
    for slot in out.values():
        slot["level3"].sort()
    return out


def _attach_tags(conn, *row_lists, code_key: str = "code") -> None:
    """In-place 給每個 row dict 補一個 "tags" 欄位（從 load_tags_for_codes
    bulk load 結果）。`code_key` 預設 "code"（picks rows 用），market_scan
    rows 用 "stock_id" 時可指定。沒有 tag 的 code 拿到 {}。"""
    all_codes: set[str] = set()
    for rl in row_lists:
        for r in rl:
            c = r.get(code_key)
            if c:
                all_codes.add(c)
    tag_map = load_tags_for_codes(conn, list(all_codes))
    for rl in row_lists:
        for r in rl:
            r["tags"] = tag_map.get(r.get(code_key) or "", {})


def _attach_peer_rank_in_tag(conn, results: list[dict[str, Any]]) -> None:
    """In-place 給每個 row 加 `peer_rank_in_tag` 欄位：該股在自己 primary
    tag 內、依當前 mode total score 排第幾 / 共幾檔。

    必須在 `results.sort(...)` 之後、`_apply_tag_cap(...)` 之前呼叫，這樣
    rank 反映的是 **scoring universe 全體**而非 cap 過的 Top N。

    rank 是「在同 tag 同類股中你贏過幾個」的 1-based 排名；
    例：奇鋐在 散熱 22 檔中 total 最高 → {"rank": 1, "total": 22, "peer_tag": "散熱"}

    沒 primary tag 的個股拿 peer_tag=None（前端可選擇不顯示）。
    """
    code_to_tag = dict(
        conn.execute(
            "SELECT code, tag FROM stock_tags WHERE is_primary = 1"
        ).fetchall()
    )
    by_tag: dict[str | None, list[dict[str, Any]]] = {}
    for r in results:
        tag = code_to_tag.get(r.get("code") or "")
        by_tag.setdefault(tag, []).append(r)
    # results 已 sorted by total desc，所以 by_tag list 也是同序
    for tag, group in by_tag.items():
        n = len(group)
        for rank, r in enumerate(group, 1):
            r["peer_rank_in_tag"] = {
                "rank": rank,
                "total": n,
                "peer_tag": tag,
            }


_TAG_TIER_ORDER = {"strong": 0, "watch": 1, "ref": 2}


def _sort_picks_by_tag_tier(rows: list[dict[str, Any]]) -> None:
    """In-place re-sort picks rows by (tag tier, -total)。

    設計動機：picks 主排序是按 total 從高到低，但 total 包含 chips_bonus +
    peer_bonus；可能出現「weighted 65.8 + bonus 40 = 100 watch」的票被排
    在「weighted 85 = 85 strong」的票前面，跟「排第一 = 最強」直覺矛盾。

    Hybrid 解：tag tier 是 qualitative judgement（系統已判定 strong 才能
    進前段），排序尊重 tier 為主，total 為輔。Bonus 仍累積到 total（保留
    signal 價值），但不會把 watch 票推到 strong 票前面。

    對 Core-Growth 籌碼 veto 觸發的個股（tag_base=strong 但 tag=watch）也
    自然降級到 watch tier — veto 本來就該降權，這跟設計一致。
    """
    rows.sort(
        key=lambda r: (
            _TAG_TIER_ORDER.get(r.get("tag") or "ref", 99),
            -(r.get("scores", {}).get("total") or 0),
        )
    )


def _apply_tag_cap(
    conn,
    results: list[dict[str, Any]],
    limit: int,
    heat_score_keys: tuple[str, ...],
    *,
    default_cap: int = 2,
    hot_cap: int = 4,
    hot_min_stocks: int = 8,
    collect_overflow: bool = False,
    overflow_max: int = 10,
    overflow_per_group: int = 4,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """套用「同 stock_tags primary tag cap」防壟斷，picks 共用。

    cap 邏輯：每個 Level 2 primary tag 最多 cap 個。tag 樣本 < hot_min_stocks
    不算「熱 tag」（避免小群組以單樣本意外被標 hot）。

    取代舊版「同 FinMind industry cap」(264 檔的「電子工業」一個 cap=4 太鬆，
    內部其實是 IC 設計 / PCB / 散熱混雜，沒做到真正的分散)。改用 tag 後，
    「半導體_IC設計」「散熱」「ABF載板」各自獨立 cap，picks Top N 自然分散
    到更多子產業。

    heat_score_keys: 哪些 score 欄位加總當「熱度」。
      動能/Breakout 用 ("technical", "chips")；Core-Value 用 ("fundamental",
      "valuation")。

    collect_overflow=True (Core-Value 用)：被 cap 擋下的高分股收進 overflow，
    端點展示為「補榜面板」。

    Returns (top, overflow, hot_tag_names)。collect_overflow=False 時 overflow=[]。
    """
    from statistics import median

    code_to_tag = dict(
        conn.execute(
            "SELECT code, tag FROM stock_tags WHERE is_primary = 1"
        ).fetchall()
    )

    UNTAGGED = "__untagged__"

    def _key(r: dict[str, Any]) -> str:
        return code_to_tag.get(r.get("code") or "") or UNTAGGED

    # ── 算每個 tag 的熱度（median heat 分）──
    by_tag: dict[str, list[float]] = {}
    for r in results:
        k = _key(r)
        heat = sum((r["scores"].get(s) or 0) for s in heat_score_keys)
        by_tag.setdefault(k, []).append(heat)

    tag_heat = {k: median(vals) for k, vals in by_tag.items()}
    eligible = [
        (k, h) for k, h in tag_heat.items()
        if k != UNTAGGED and len(by_tag[k]) >= hot_min_stocks
    ]
    eligible.sort(key=lambda x: x[1], reverse=True)
    hot_count = max(1, len(eligible) // 4)
    hot_tags = {k for k, _ in eligible[:hot_count]}

    tag_caps = {
        k: hot_cap if k in hot_tags else default_cap
        for k in tag_heat
    }

    # ── 套 cap 取 Top N ──
    tag_count: dict[str, int] = {}
    top: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    overflow_per_tag: dict[str, int] = {}

    for r in results:
        k = _key(r)
        cap = tag_caps.get(k, default_cap)
        if tag_count.get(k, 0) >= cap:
            if collect_overflow and overflow_per_tag.get(k, 0) < overflow_per_group:
                overflow.append({**r, "_blocked_tag": k})
                overflow_per_tag[k] = overflow_per_tag.get(k, 0) + 1
            continue
        top.append(r)
        tag_count[k] = tag_count.get(k, 0) + 1
        if len(top) >= limit:
            break

    if collect_overflow:
        main_floor = top[-1]["scores"]["total"] if top else 0
        overflow = [r for r in overflow if r["scores"]["total"] >= main_floor][:overflow_max]

    return top, overflow, sorted(hot_tags)


def _build_peer_group_map(conn) -> dict[str, str]:
    """全市場 common stocks 的 code → peer group label 對照。

    分組層級（fallback chain）：
      1. 若有 stock_tags primary tag 且該 tag 群組 >= PEER_MIN_N+1 個 → 用
         "tag:<TAG>"（細緻分組，例如散熱 / ABF載板 各自獨立）
      2. 否則 fallback 用 FinMind industry「ind:<INDUSTRY>」（原本邏輯）

    ⚠️ 人頭數的是 `stock_tags` 列數（全市場 2,100+），不是「有估值資料的檔數」
    （只有約 660 檔，受 per_pbr ETL 的市值門檻限制）。看起來像 bug，但 2026-09-07
    實測改成後者更糟：電信服務 8 檔裡只有 3 檔有估值資料 → 會 fallback 到
    `stock_universe.industry`，而那是 FinMind 的**粗分類**（中華電的是「電子工業」，
    290 檔、137 檔有估值）—— 拿電信股去比 137 家電子公司，比「沒有中位數」更誤導。
    現行行為是：細分組取不到足夠樣本時該項回 median=None、前端整行不顯示。
    要真正解決得擴大 per_pbr 的 scope（bulk 端點上線後成本已趨近零），不是改門檻。

    Prefix "tag:" / "ind:" 避免兩種命名空間意外碰撞，並讓 caller 端 debug
    時能看出該 code 走哪條路徑。

    用於 _compute_peer_ranks_bulk 與 _peer_valuation_stats，確保 picks
    bulk path 與 stock detail single path 的 peer group 定義一致。
    """
    code_to_tag = dict(
        conn.execute(
            "SELECT code, tag FROM stock_tags WHERE is_primary = 1"
        ).fetchall()
    )
    tag_counts: dict[str, int] = {}
    for tag in code_to_tag.values():
        tag_counts[tag] = tag_counts.get(tag, 0) + 1

    result: dict[str, str] = {}
    for code, ind in conn.execute(
        "SELECT stock_id, industry FROM stock_universe WHERE category = 'common'"
    ):
        tag = code_to_tag.get(code)
        if tag and tag_counts.get(tag, 0) >= PEER_MIN_N + 1:
            result[code] = f"tag:{tag}"
        elif ind:
            result[code] = f"ind:{ind}"
    return result


def _peer_group_for(conn, code: str) -> tuple[str | None, list[str]]:
    """單檔查 peer：回傳 (group_label, peer_codes_excluding_self)。

    用同樣的 fallback chain（tag → industry）為 `_peer_valuation_stats`
    服務。若連 industry 都沒有就回 (None, [])。
    """
    row = conn.execute(
        "SELECT tag FROM stock_tags WHERE code = ? AND is_primary = 1", (code,)
    ).fetchone()
    if row and row[0]:
        tag = row[0]
        peers = [
            r[0] for r in conn.execute(
                "SELECT code FROM stock_tags WHERE tag = ? AND is_primary = 1 AND code != ?",
                (tag, code),
            ).fetchall()
        ]
        if len(peers) >= PEER_MIN_N:
            return f"tag:{tag}", peers

    row = conn.execute(
        "SELECT industry FROM stock_universe WHERE stock_id = ?", (code,)
    ).fetchone()
    if row and row[0]:
        ind = row[0]
        peers = [
            r[0] for r in conn.execute(
                "SELECT stock_id FROM stock_universe "
                "WHERE industry = ? AND category = 'common' AND stock_id != ?",
                (ind, code),
            ).fetchall()
        ]
        return f"ind:{ind}", peers

    return None, []


def _compute_peer_ranks_bulk(
    conn,
    code_to_industry: dict[str, str | None],
) -> dict[str, dict[str, Any]]:
    """為 picks pipeline 準備：每個 code 在自己 peer group 裡 PER/PBR/DY 的 rank。

    不像 `_peer_valuation_stats` 是「per request 一檔」，這個是「一次 SQL
    撈所有 latest 估值，分群排序，每檔給 rank」。peer group 樣本 < PEER_MIN_N
    或市值 < 10 億 → 不出現在輸出（caller 拿 .get(code, {}) 就好）。

    傳入的 `code_to_industry` 通常已經是 `_build_peer_group_map` 的輸出
    （"tag:..." / "ind:..." labels），但介面保留接受任意字串 group label
    以維持向後相容與彈性。

    rank 慣例：升冪 — 0 最低、1 最高。對 PER/PBR：低 rank = 便宜；對殖利率：
    高 rank = 殖利率高。
    """
    rows = conn.execute(
        """
        WITH latest_pbr AS (SELECT MAX(date) AS d FROM per_pbr_daily),
             latest_mcap AS (SELECT MAX(snapshot_date) AS d FROM market_cap_snapshot)
        SELECT p.code, p.per, p.pbr, p.dividend_yield, m.market_cap
        FROM per_pbr_daily p
        LEFT JOIN market_cap_snapshot m
          ON m.stock_id = p.code AND m.snapshot_date = (SELECT d FROM latest_mcap)
        WHERE p.date = (SELECT d FROM latest_pbr)
        """
    ).fetchall()

    by_ind: dict[str, list[tuple]] = {}
    for code, per, pbr, dy, mcap in rows:
        ind = code_to_industry.get(code)
        if not ind:
            continue
        if mcap is None or mcap < PEER_MIN_MARKET_CAP:
            continue
        by_ind.setdefault(ind, []).append((code, per, pbr, dy))

    out: dict[str, dict[str, Any]] = {}
    for ind, members in by_ind.items():
        if len(members) < PEER_MIN_N + 1:  # need 5 peers + self
            continue
        per_sorted = sorted(m[1] for m in members if m[1] is not None and m[1] > 0)
        pbr_sorted = sorted(m[2] for m in members if m[2] is not None and m[2] > 0)
        dy_sorted = sorted(m[3] for m in members if m[3] is not None)
        for code, per, pbr, dy in members:
            out[code] = {
                "per_rank": _rank_in(per, per_sorted) if per is not None and per > 0 else None,
                "pbr_rank": _rank_in(pbr, pbr_sorted) if pbr is not None and pbr > 0 else None,
                "dy_rank": _rank_in(dy, dy_sorted) if dy is not None else None,
            }
    return out


def _peer_valuation_stats(
    conn,
    code: str,
    industry: str | None,
    self_per: float | None,
    self_pbr: float | None,
    self_yield: float | None,
) -> dict[str, Any] | None:
    """同 peer group PER / PBR / 殖利率三項的 median + p25/p75 + 自己百分位。

    Peer group 解析（與 picks bulk path 共用 _peer_group_for）：
      tag 樣本 ≥ PEER_MIN_N → 用 stock_tags primary tag 細分組
      否則 → fallback 到 FinMind industry

    共用過濾：同 peer group、category='common'、市值 ≥ 10 億、排除自己。
    `industry` 參數保留向後相容；若 _peer_group_for 解析失敗才退到它當最
    後備案。

    各 metric 額外過濾：
    - PER：> 0（虧損股 PER 沒意義）
    - PBR：> 0（保守，理論上不該負）
    - 殖利率：保留 0（沒配息也是 data point，median 才忠實）

    回傳 None 表示「peer group 與 industry 都缺」整段不顯示。
    任一 metric 樣本 < 5 那一項回 {"n": k, "median": None}，前端那行 skip。
    """
    group_label, peer_codes = _peer_group_for(conn, code)

    # 連 group label 都查不到 → 才使用 caller 傳進來的 industry 作最後 fallback
    if group_label is None:
        if not industry:
            return None
        group_label = f"ind:{industry}"
        peer_codes = [
            r[0] for r in conn.execute(
                "SELECT stock_id FROM stock_universe "
                "WHERE industry = ? AND category = 'common' AND stock_id != ?",
                (industry, code),
            ).fetchall()
        ]

    if not peer_codes:
        # Group label 在但沒同伴（極小群組）—— 回 None 讓前端 skip
        return None

    # 用 code IN (...) 取代 industry = ?；參數化 placeholders 避免 SQL injection
    placeholders = ",".join("?" * len(peer_codes))
    rows = conn.execute(
        f"""
        WITH latest_pbr AS (
            SELECT MAX(date) AS d FROM per_pbr_daily
        ),
        latest_mcap AS (
            SELECT MAX(snapshot_date) AS d FROM market_cap_snapshot
        )
        SELECT p.per, p.pbr, p.dividend_yield
        FROM stock_universe u
        JOIN per_pbr_daily p
          ON p.code = u.stock_id AND p.date = (SELECT d FROM latest_pbr)
        LEFT JOIN market_cap_snapshot m
          ON m.stock_id = u.stock_id AND m.snapshot_date = (SELECT d FROM latest_mcap)
        WHERE u.stock_id IN ({placeholders})
          AND u.category = 'common'
          AND m.market_cap IS NOT NULL AND m.market_cap >= ?
        """,
        (*peer_codes, PEER_MIN_MARKET_CAP),
    ).fetchall()
    pers = sorted(r[0] for r in rows if r[0] is not None and r[0] > 0)
    pbrs = sorted(r[1] for r in rows if r[1] is not None and r[1] > 0)
    yields = sorted(r[2] for r in rows if r[2] is not None)  # keep 0% as data
    return {
        # "industry" key 保留向後相容前端 UI；現在裝 peer group label，例如
        # "tag:半導體_晶圓代工" 或 "ind:電子工業"。前端可直接顯示或剔除 prefix。
        "industry": group_label,
        "per": _stats_from_sorted(pers, self_per if (self_per or 0) > 0 else None),
        "pbr": _stats_from_sorted(pbrs, self_pbr if (self_pbr or 0) > 0 else None),
        "dividend_yield": _stats_from_sorted(yields, self_yield),
    }


def _is_financial(industry: str | None) -> bool:
    """金融保險 / 金融業 / 保險業 / 銀行業 / 證券業 都算。FinMind 對這類產業
    的損益表 schema 不同：沒有 GrossProfit / OperatingIncome；稅後淨利 metric
    叫 IncomeAfterTax（單數）而非 IncomeAfterTaxes（複數）。"""
    if not industry:
        return False
    return any(k in industry for k in ("金融", "保險", "銀行", "證券"))


@dataclass
class Thresholds:
    lookback_months: int = DEFAULTS["lookback_months"]
    near_support_pct: float = DEFAULTS["near_support_pct"]
    trend_window: int = DEFAULTS["trend_window"]
    bounce_lookback_days: int = DEFAULTS["bounce_lookback_days"]
    volume_ma_window: int = DEFAULTS["volume_ma_window"]
    revenue_lookback_months: int = DEFAULTS["revenue_lookback_months"]
    revenue_yoy_threshold: float = DEFAULTS["revenue_yoy_threshold"]


def _ma(values: list[float], window: int) -> list[float]:
    return [
        sum(values[i - window + 1 : i + 1]) / window
        for i in range(window - 1, len(values))
    ]


def _financial_health(conn, code: str, industry: str | None = None) -> dict[str, Any] | None:
    """Compute ROE / ROA / 負債比 / FCF for the latest available quarter.

    FinMind sign-conventions are mixed:
    - Income statement (`IncomeAfterTaxes`) values are per-quarter, NOT YTD.
      → For ROE/ROA we sum the trailing 4 quarters (TTM).
    - Cash-flow statement values are YTD cumulative within a year.
      → FCF = OperatingCF + CapEx (capex stored as a negative outflow).
        For interim quarters this is "YTD FCF"; full-year only at Q4.
    - Balance-sheet values are point-in-time at quarter end.

    金融股（is_financial=True）兩個調整：
    - FinMind 給的 metric 叫 `IncomeAfterTax`（單數）→ 我們用作 IncomeAfterTaxes fallback。
    - 負債比放成 None（金融機構負債本來就 90%+，跟工業股不可比）。
    """
    metrics_needed = (
        BALANCE_METRICS + CASHFLOW_METRICS + ["IncomeAfterTaxes", "IncomeAfterTax"]
    )
    rows = conn.execute(
        f"""
        SELECT quarter_end, metric, value FROM financials_effective
        WHERE code = ? AND metric IN ({','.join('?' * len(metrics_needed))})
        ORDER BY quarter_end DESC
        """,
        (code, *metrics_needed),
    ).fetchall()
    if not rows:
        return None

    by_quarter: dict[str, dict[str, float]] = {}
    for q, m, v in rows:
        bag = by_quarter.setdefault(q, {})
        # 金融股的 IncomeAfterTax (singular) 視為 IncomeAfterTaxes 的 fallback
        if m == "IncomeAfterTax":
            bag.setdefault("IncomeAfterTaxes", v)
        else:
            bag[m] = v

    sorted_quarters = sorted(by_quarter.keys(), reverse=True)
    latest = next(
        (
            q
            for q in sorted_quarters
            if all(k in by_quarter[q] for k in ("TotalAssets", "Liabilities", "Equity"))
        ),
        None,
    )
    if not latest:
        return None

    bag = by_quarter[latest]
    assets = bag.get("TotalAssets")
    liab = bag.get("Liabilities")
    equity = bag.get("Equity")
    # 現金流取「自己最新的那一季」，不跟資產負債表綁同一季：重訊推算的季
    # （financials_prelim）只有損益 + 資產負債、沒有現金流量表，綁同季會讓 FCF 消失。
    cf_quarter = next(
        (
            q
            for q in sorted_quarters
            if "CashFlowsFromOperatingActivities" in by_quarter[q]
            and "PropertyAndPlantAndEquipment" in by_quarter[q]
        ),
        None,
    )
    cf_bag = by_quarter[cf_quarter] if cf_quarter else {}
    op_cf = cf_bag.get("CashFlowsFromOperatingActivities")
    capex = cf_bag.get("PropertyAndPlantAndEquipment")

    # TTM 淨利：找最新有 income 的 4 季加總
    ttm_quarters = [
        q for q in sorted_quarters if "IncomeAfterTaxes" in by_quarter[q]
    ][:4]
    ttm_income = (
        sum(by_quarter[q]["IncomeAfterTaxes"] for q in ttm_quarters)
        if len(ttm_quarters) == 4
        else None
    )

    is_financial = _is_financial(industry)
    debt_ratio = (liab / assets * 100) if assets and liab is not None else None
    if is_financial:
        # 金融機構存款 = 負債，總負債率本來就 90%+，跟工業股不可比
        debt_ratio = None
    roe = (ttm_income / equity * 100) if ttm_income is not None and equity else None
    roa = (ttm_income / assets * 100) if ttm_income is not None and assets else None
    fcf = (op_cf + capex) if op_cf is not None and capex is not None else None

    fcf_period = "—"
    if fcf is not None:
        m = int(cf_quarter.split("-")[1])
        fcf_period = "年度" if m == 12 else f"YTD {m}M"

    return {
        "quarter_end": latest,
        "cf_quarter_end": cf_quarter,
        "ttm_quarters": ttm_quarters if len(ttm_quarters) == 4 else None,
        "is_financial": is_financial,
        "debt_ratio": debt_ratio,
        "roe": roe,
        "roa": roa,
        "fcf": fcf,
        "fcf_period": fcf_period,
        "operating_cf": op_cf,
        "capex": capex,
        "ttm_net_income": ttm_income,
        "total_assets": assets,
        "liabilities": liab,
        "equity": equity,
    }


def _institutional_summary(conn, code: str, days: int) -> dict[str, Any] | None:
    """Sum 三大法人 net-buy (張) over the latest `days` trading days for `code`.
    `foreign_streak` is positive for N consecutive net-buy days (latest going back),
    negative for net-sell, 0 if the most recent day is flat or there's no data.
    """
    rows = conn.execute(
        """
        SELECT date, foreign_net, trust_net, dealer_net
        FROM institutional_daily
        WHERE code = ?
        ORDER BY date DESC
        LIMIT ?
        """,
        (code, days),
    ).fetchall()
    if not rows:
        return None

    foreign_sum = sum(r[1] or 0 for r in rows)
    trust_sum = sum(r[2] or 0 for r in rows)
    dealer_sum = sum(r[3] or 0 for r in rows)

    streak = 0
    if rows:
        first = rows[0][1] or 0
        if first > 0:
            sign = 1
        elif first < 0:
            sign = -1
        else:
            sign = 0
        if sign != 0:
            for r in rows:
                v = r[1] or 0
                if (sign > 0 and v > 0) or (sign < 0 and v < 0):
                    streak += sign
                else:
                    break

    return {
        "foreign_sum": foreign_sum,
        "trust_sum": trust_sum,
        "dealer_sum": dealer_sum,
        "total_sum": foreign_sum + trust_sum + dealer_sum,
        "foreign_streak": streak,
        "days": len(rows),
    }


def _revenue_price_chart(conn, code: str) -> list[dict[str, Any]] | None:
    """For the latest 24 calendar months that have price data, return month-end
    close + MA10 (10 trading-day) + revenue YoY for that month.
    Used by the combined bar(YoY)+line(price/MA10) chart.
    """
    today = _today()
    since = today - timedelta(days=760)  # ~25 months, enough for MA10 buffer + 24 months
    rows = conn.execute(
        "SELECT date, close FROM price_daily WHERE code = ? AND date >= ? AND close IS NOT NULL ORDER BY date ASC",
        (code, since.isoformat()),
    ).fetchall()
    if len(rows) < 10:
        return None

    closes = [r[1] for r in rows]
    ma10: list[float | None] = [None] * 9 + [
        sum(closes[i - 9 : i + 1]) / 10 for i in range(9, len(closes))
    ]

    by_month: dict[tuple[int, int], tuple[str, float, float | None]] = {}
    for i, r in enumerate(rows):
        d = date.fromisoformat(r[0])
        by_month[(d.year, d.month)] = (r[0], r[1], ma10[i])

    sorted_keys = sorted(by_month.keys())[-24:]

    rev_map = {
        (y, m): rev
        for y, m, rev in conn.execute(
            "SELECT year, month, revenue FROM revenue_monthly WHERE code = ?",
            (code,),
        )
    }

    fin_by_q: dict[str, dict[str, float]] = {}
    for q, metric, v in conn.execute(
        """
        SELECT quarter_end, metric, value FROM financials_effective
        WHERE code = ? AND metric IN ('Revenue', 'GrossProfit')
        """,
        (code,),
    ):
        fin_by_q.setdefault(q, {})[metric] = v
    gm_by_q: dict[str, float] = {}
    for q, vals in fin_by_q.items():
        rev_q = vals.get("Revenue")
        gp_q = vals.get("GrossProfit")
        if rev_q and gp_q is not None:
            gm_by_q[q] = gp_q / rev_q * 100
    sorted_q = sorted(gm_by_q.keys())

    def _gm_for(month_end: str) -> float | None:
        latest = None
        for q in sorted_q:
            if q <= month_end:
                latest = q
            else:
                break
        return gm_by_q[latest] if latest else None

    result = []
    for y, m in sorted_keys:
        d_str, close, ma = by_month[(y, m)]
        rev = rev_map.get((y, m))
        prev = rev_map.get((y - 1, m))
        yoy = (rev / prev - 1) * 100 if rev and prev else None
        result.append(
            {
                "year": y,
                "month": m,
                "month_end_date": d_str,
                "close": close,
                "ma10": ma,
                "yoy": yoy,
                "gross_margin": _gm_for(d_str),
            }
        )
    return result


def _avg_revenue_yoy(conn, code: str, months: int) -> float | None:
    rows = conn.execute(
        """
        SELECT year, month, revenue FROM revenue_monthly
        WHERE code = ? ORDER BY year DESC, month DESC LIMIT ?
        """,
        (code, months),
    ).fetchall()
    if not rows:
        return None
    yoys = []
    for y, m, r in rows:
        prev = conn.execute(
            "SELECT revenue FROM revenue_monthly WHERE code=? AND year=? AND month=?",
            (code, y - 1, m),
        ).fetchone()
        if prev and prev[0]:
            yoys.append((r / prev[0] - 1) * 100)
    if not yoys:
        return None
    return sum(yoys) / len(yoys)


def _stock_name(conn, code: str) -> str | None:
    return _stock_meta(conn, code)[0]


def _stock_meta(conn, code: str) -> tuple[str | None, str | None]:
    """(name, industry)。`stock_info` 優先，缺的欄位退回 `stock_universe`。

    `stock_info` 只由 `update_fundamentals` 寫入、scope 是個股，所以 ETF（含從持股
    自動帶進儀表板的主動式 ETF）與沒進 FinMind scope 的股票在那邊查不到 —— 只查它
    會讓儀表板名稱整欄空白（2026-09）。個股頁 `stock_detail` 早就有同樣的 fallback。"""
    row = conn.execute(
        "SELECT name, industry FROM stock_info WHERE code = ?", (code,)
    ).fetchone()
    name, industry = (row[0], row[1]) if row else (None, None)
    if name is None or industry is None:
        uni = conn.execute(
            "SELECT stock_name, industry FROM stock_universe WHERE stock_id = ?", (code,)
        ).fetchone()
        if uni:
            name = name or uni[0]
            industry = industry or uni[1]
    return name, industry


def analyze(conn, code: str, t: Thresholds) -> dict[str, Any] | None:
    today = _today()
    since = today - timedelta(days=t.lookback_months * 31)
    rows = conn.execute(
        """
        SELECT date, open, low, close, volume FROM price_daily
        WHERE code = ? AND date >= ?
        ORDER BY date ASC
        """,
        (code, since.isoformat()),
    ).fetchall()
    if len(rows) < max(t.trend_window + 1, 2):
        return None

    bars = [(date.fromisoformat(d), o, low, close, vol) for d, o, low, close, vol in rows]
    opens = [b[1] for b in bars]
    lows = [b[2] for b in bars]
    closes = [b[3] for b in bars]
    volumes = [b[4] for b in bars]

    support = min(lows)
    last_close = closes[-1]
    last_date = bars[-1][0]
    distance_pct = (last_close - support) / support * 100

    near_support = abs(distance_pct) <= t.near_support_pct

    # bouncing: 最近 N 日內曾觸及支撐區，且最後一根為實體陽線且收盤高於前一日
    touch_threshold = support * (1 + t.near_support_pct / 100)
    recent_lows = lows[-t.bounce_lookback_days:]
    recent_touch = any(low <= touch_threshold for low in recent_lows)
    bull_candle = closes[-1] > opens[-1]
    upward = closes[-1] > closes[-2]
    bouncing = recent_touch and bull_candle and upward

    volume_confirms: bool | None = None
    if len(volumes) >= t.volume_ma_window + 1:
        avg_vol = sum(volumes[-t.volume_ma_window - 1 : -1]) / t.volume_ma_window
        if avg_vol > 0:
            volume_confirms = volumes[-1] > avg_vol

    rev_yoy = _avg_revenue_yoy(conn, code, t.revenue_lookback_months)
    fundamentals_ok = rev_yoy is None or rev_yoy > t.revenue_yoy_threshold

    institutional = _institutional_summary(conn, code, t.bounce_lookback_days)

    name, industry = _stock_meta(conn, code)
    return {
        "code": code,
        "name": name,
        "industry": industry,
        "last_date": last_date.isoformat(),
        "last_close": last_close,
        "support": support,
        "distance_pct": distance_pct,
        "near_support": near_support,
        "bouncing": bouncing,
        "volume_confirms": volume_confirms,
        "rev_yoy": rev_yoy,
        "fundamentals_ok": fundamentals_ok,
        "institutional": institutional,
        "signal": near_support and bouncing and fundamentals_ok,
        "bar_count": len(bars),
    }


def signals(t: Thresholds, codes: list[str]) -> dict[str, Any]:
    conn = connect()
    try:
        results: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        for code in codes:
            try:
                r = analyze(conn, code, t)
            except Exception as e:
                skipped.append({"code": code, "reason": str(e)})
                continue
            if r is None:
                skipped.append({"code": code, "reason": "not enough data"})
                continue
            results.append(r)

        freshest = max((r["last_date"] for r in results), default=None)
        stale_days = None
        if freshest:
            stale_days = (_today() - date.fromisoformat(freshest)).days

        return {
            "thresholds": t.__dict__,
            "rows": results,
            "skipped": skipped,
            "freshest_date": freshest,
            "stale_days": stale_days,
            "total": len(results),
            "hits": sum(1 for r in results if r["signal"]),
        }
    finally:
        conn.close()


def _macro_snapshot(conn) -> dict[str, Any]:
    """Compact macro state for the watchlist dashboard top band.
    Each series → {latest, change, position_12m (0..1), min_12m, max_12m}.
    Plus combined risk_state ('risk_on' / 'valuation_pressure' /
    'pure_risk_off' / 'stocks_bonds_double_pressure')."""
    out: dict[str, Any] = {}
    for series in ("VIX", "US10Y", "DXY", "USDTWD", "USDJPY"):
        rows = conn.execute(
            "SELECT date, value FROM macro_daily WHERE series = ? ORDER BY date DESC LIMIT 252",
            (series,),
        ).fetchall()
        if not rows:
            continue
        latest_date, latest_val = rows[0]
        prev_val = rows[1][1] if len(rows) >= 2 else None
        values_12m = [r[1] for r in rows]
        min_12m, max_12m = min(values_12m), max(values_12m)
        position = (
            (latest_val - min_12m) / (max_12m - min_12m)
            if max_12m > min_12m else 0.5
        )
        out[series] = {
            "latest": round(latest_val, 2),
            "change": round(latest_val - prev_val, 2) if prev_val is not None else None,
            "position_12m": round(position, 2),
            "min_12m": round(min_12m, 2),
            "max_12m": round(max_12m, 2),
            "as_of": latest_date,
        }
    # 風險儀表板組合（同 docs/macro/risk-dashboard.md 的四象限）
    if "VIX" in out and "US10Y" in out:
        vix = out["VIX"]["latest"]
        yld_pos = out["US10Y"]["position_12m"]
        if vix >= 20 and yld_pos >= 0.6:
            out["risk_state"] = "stocks_bonds_double_pressure"
        elif vix >= 20:
            out["risk_state"] = "pure_risk_off"
        elif yld_pos >= 0.6:
            out["risk_state"] = "valuation_pressure"
        else:
            out["risk_state"] = "risk_on"
    return out


def _watchlist_row(
    conn,
    code: str,
    news_today: int,
    momentum_top25_threshold: float | None = None,
    latest_news_subject: str | None = None,
    latest_news_time: str | None = None,
    latest_serial: int | None = None,
    latest_mops_url: str | None = None,
) -> dict[str, Any] | None:
    """Single enriched row for the watchlist dashboard. None = skip
    (not enough price data)."""
    today = _today()
    since = (today - timedelta(days=400)).isoformat()
    prices = conn.execute(
        "SELECT date, low, high, close FROM price_daily "
        "WHERE code = ? AND date >= ? AND close IS NOT NULL ORDER BY date ASC",
        (code, since),
    ).fetchall()
    if len(prices) < 21:
        return None

    closes = [r[3] for r in prices]
    lows = [r[1] for r in prices]
    highs = [r[2] for r in prices]
    last_close = closes[-1]
    last_date = prices[-1][0]

    def _chg(n: int) -> float | None:
        if len(closes) <= n or closes[-1 - n] == 0:
            return None
        return round((closes[-1] / closes[-1 - n] - 1) * 100, 2)

    chg_1d, chg_5d, chg_20d = _chg(1), _chg(5), _chg(20)

    n_6m = min(126, len(lows))
    low_6m = min(lows[-n_6m:])
    n_12m = min(252, len(highs))
    high_12m = max(highs[-n_12m:])

    name, industry = _stock_meta(conn, code)

    val_row = conn.execute(
        "SELECT per, pbr, dividend_yield FROM per_pbr_daily "
        "WHERE code = ? ORDER BY date DESC LIMIT 1",
        (code,),
    ).fetchone()
    per = pbr = dy = None
    if val_row:
        per, pbr, dy = val_row

    peer = _peer_valuation_stats(conn, code, industry, per, pbr, dy)
    peer_per_rank = peer["per"].get("self_rank") if peer else None
    peer_dy_rank = peer["dividend_yield"].get("self_rank") if peer else None

    health = _financial_health(conn, code, industry)
    roe = health.get("roe") if health else None
    fcf_val = health.get("fcf") if health else None
    fcf_b = round(fcf_val / 1e9, 2) if fcf_val is not None else None

    inst = _institutional_summary(conn, code, 5)

    # 四種薦股評分（用 score_stock；單檔成本可接受）
    # in_universe=False 的 tag 仍會回填，但前端會用「透明虛框」顯示「不在 universe」
    try:
        score_resp = score_stock(
            code, Thresholds(),
            momentum_top25_threshold=momentum_top25_threshold,
        )
    except Exception:
        score_resp = None
    core_score = core_tag = None
    core_chips_bonus: int | None = None
    core_peer_bonus: int | None = None
    core_growth_score = core_growth_tag = None
    core_growth_tag_base: str | None = None
    core_growth_peer_bonus: int | None = None
    swing_score = swing_tag = None
    swing_in_universe: bool | None = None
    breakout_score = breakout_tag = None
    breakout_in_universe: bool | None = None
    if score_resp:
        cv = score_resp.get("core_value") or {}
        cv_scores = cv.get("scores") or {}
        core_score = cv_scores.get("total")
        core_tag = cv.get("tag")
        # bonus 不算進 tag 判定（避免估值不及格的票被推 strong）→ 前端可比
        # 對 total 跟 weighted_total 解釋「100 分但 watch」現象
        core_chips_bonus = cv_scores.get("chips_bonus") or None
        core_peer_bonus = cv_scores.get("peer_bonus") or None
        cg = score_resp.get("core_growth") or {}
        cg_scores = cg.get("scores") or {}
        core_growth_score = cg_scores.get("total")
        core_growth_tag = cg.get("tag")
        # tag_base != tag 表示 Core-Growth 籌碼 veto 觸發（外資連賣 + 4w 淨賣）
        core_growth_tag_base = cg.get("tag_base")
        core_growth_peer_bonus = cg_scores.get("peer_bonus") or None
        sw = score_resp.get("momentum") or {}
        swing_score = (sw.get("scores") or {}).get("total")
        swing_tag = sw.get("tag")
        swing_in_universe = sw.get("in_universe")
        bk = score_resp.get("breakout")  # 可能 None（cap 不足或 universe 外）
        if bk:
            breakout_score = (bk.get("scores") or {}).get("total")
            breakout_tag = bk.get("tag")
            breakout_in_universe = bk.get("in_universe")

    return {
        "code": code,
        "name": name,
        "industry": industry,
        "last_date": last_date,
        "last_close": last_close,
        "chg_1d_pct": chg_1d,
        "chg_5d_pct": chg_5d,
        "chg_20d_pct": chg_20d,
        "from_low_6m_pct": round((last_close / low_6m - 1) * 100, 1) if low_6m else None,
        "from_high_12m_pct": round((last_close / high_12m - 1) * 100, 1) if high_12m else None,
        "per": round(per, 2) if per is not None else None,
        "dividend_yield": round(dy, 2) if dy is not None else None,
        "peer_per_rank": round(peer_per_rank, 2) if peer_per_rank is not None else None,
        "peer_dy_rank": round(peer_dy_rank, 2) if peer_dy_rank is not None else None,
        "roe": round(roe, 1) if roe is not None else None,
        "fcf_b": fcf_b,
        "institutional": inst,
        "news_today": news_today,
        "latest_news_subject": latest_news_subject,
        "latest_news_time": latest_news_time,
        "latest_serial": latest_serial,
        "latest_mops_url": latest_mops_url,
        "core_score": core_score,
        "core_tag": core_tag,
        "core_chips_bonus": core_chips_bonus,
        "core_peer_bonus": core_peer_bonus,
        "core_growth_score": core_growth_score,
        "core_growth_tag": core_growth_tag,
        "core_growth_tag_base": core_growth_tag_base,
        "core_growth_peer_bonus": core_growth_peer_bonus,
        "swing_score": swing_score,
        "swing_tag": swing_tag,
        "swing_in_universe": swing_in_universe,
        "breakout_score": breakout_score,
        "breakout_tag": breakout_tag,
        "breakout_in_universe": breakout_in_universe,
    }


def watchlist_dashboard(codes: list[str]) -> dict[str, Any]:
    """Aggregated per-watchlist-stock dashboard data. One round trip,
    one screen — meant to replace the bouncing-signal-based homepage."""
    conn = connect()
    try:
        today_str = _today().isoformat()
        rows: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []

        # 取「最新有資料的公告日」當基準（跟 market_scan 對齊），不用 _today()。
        # 邏輯：MOPS 公告常在收盤後 / 隔日早上才大量發；用嚴格「今日」字串
        # 在 ETL 未跑的時段會 false negative（明明昨天有公告卻顯示 0）。
        news_date_row = conn.execute(
            "SELECT MAX(announce_date) FROM announcements"
        ).fetchone()
        news_date: str | None = news_date_row[0] if news_date_row else None

        # 同 market_scan：撈當日所有訊息（ORDER BY announce_time DESC），
        # 第一筆當「latest_subject / latest_time / latest_mops_url」給前端 hover tooltip + 直連
        news_by_code: dict[str, dict[str, Any]] = {}
        if codes and news_date:
            placeholders = ",".join("?" * len(codes))
            ann_rows_w = conn.execute(
                f"SELECT a.stock_id, a.announce_time, a.subject, a.serial_number,"
                f"       a.mops_seq_no, a.mops_spoke_time, u.market "
                f"FROM announcements a "
                f"LEFT JOIN stock_universe u USING (stock_id) "
                f"WHERE a.announce_date = ? AND a.stock_id IN ({placeholders}) "
                f"ORDER BY a.announce_time DESC",
                (news_date, *codes),
            ).fetchall()
            from etl.update_announcement_content import _market_to_typek as _typek_w
            for sid, t_, subj, serial, seq_no, spoke_time, mkt in ann_rows_w:
                slot = news_by_code.setdefault(
                    sid,
                    {
                        "count": 0, "latest_subject": None, "latest_time": None,
                        "latest_serial": None, "latest_mops_url": None,
                    },
                )
                slot["count"] += 1
                if slot["latest_subject"] is None:
                    slot["latest_subject"] = subj
                    slot["latest_time"] = t_
                    slot["latest_serial"] = serial
                    if seq_no is not None and spoke_time:
                        slot["latest_mops_url"] = _build_mops_url(
                            code=sid, typek=_typek_w(mkt), announce_date=news_date,
                            seq_no=seq_no, spoke_time=spoke_time,
                        )

        # 預先算一次「動能前 25%」門檻，給 N 檔 watchlist 共用，避免每檔重跑 universe
        mom_threshold = _compute_momentum_top25_threshold(conn)

        # Note: Core-Value / Core-Growth peer_bonus 跟 peer_ranks 走 module
        # cache (_get_*_cached)，watchlist_dashboard 不需要 pre-compute pass-in。
        # 第一個 watchlist code 觸發 cache miss → 跑 universe；後續 N-1 直接 lookup。

        for code in codes:
            nslot = news_by_code.get(code) or {}
            try:
                row = _watchlist_row(
                    conn,
                    code,
                    nslot.get("count", 0),
                    momentum_top25_threshold=mom_threshold,
                    latest_news_subject=nslot.get("latest_subject"),
                    latest_news_time=nslot.get("latest_time"),
                    latest_serial=nslot.get("latest_serial"),
                    latest_mops_url=nslot.get("latest_mops_url"),
                )
            except Exception as e:
                skipped.append({"code": code, "reason": str(e)})
                continue
            if row is None:
                skipped.append({"code": code, "reason": "not enough price history"})
                continue
            # ETF / REIT 沒有產業 tag（tag_stocks 只標 common），前端據此獨立成
            # 「ETF」組，而不是跟「還沒標到的個股」一起掉進「未分類」。
            row["is_etf"] = _is_etf_code(conn, code)
            rows.append(row)

        # 給每 row 補 tags（{primary, primary_group, level3}）供前端依 tag 分組
        _attach_tags(conn, rows)

        return {
            "as_of": today_str,
            "news_date": news_date,   # news_today 計數實際對應的公告日
            "rows": rows,
            "skipped": skipped,
            "macro": _macro_snapshot(conn),
        }
    finally:
        conn.close()


CONFERENCE_PDF_DIR = Path(__file__).resolve().parent.parent / "data" / "conference_pdfs"


def upload_conference_pdf(
    stock_id: str,
    source_serial: int,
    pdf_bytes: bytes,
    original_filename: str,
) -> dict[str, Any]:
    """Save PDF to disk + summarize via Gemini + upsert into
    investor_conference_uploads. Synchronous — caller waits ~5-10 sec."""
    from api.conference_summary import summarize_pdf
    from datetime import datetime as _dt

    conn = connect()
    try:
        ann_row = conn.execute(
            "SELECT announce_date FROM announcements "
            "WHERE stock_id = ? AND serial_number = ? LIMIT 1",
            (stock_id, source_serial),
        ).fetchone()
        if not ann_row:
            raise ValueError(
                f"announcement not found: stock_id={stock_id} serial={source_serial}"
            )
        announce_date = ann_row[0]

        CONFERENCE_PDF_DIR.mkdir(parents=True, exist_ok=True)
        ts = _dt.now().strftime("%Y%m%d_%H%M%S")
        safe_orig = "".join(c for c in original_filename if c.isalnum() or c in "._-")[:50]
        pdf_path = CONFERENCE_PDF_DIR / f"{stock_id}_{source_serial}_{ts}_{safe_orig}"
        if not pdf_path.suffix:
            pdf_path = pdf_path.with_suffix(".pdf")
        pdf_path.write_bytes(pdf_bytes)

        # Insert/replace upload row before summarization so the file is
        # tracked even if Gemini fails partway.
        now_iso = _dt.now().isoformat(timespec="seconds")
        conn.execute(
            """
            INSERT OR REPLACE INTO investor_conference_uploads
                (stock_id, source_serial, source_announce_date,
                 pdf_filename, pdf_size_bytes, pdf_pages, pdf_uploaded_at,
                 summary, summary_model, summary_generated_at, summary_error)
            VALUES (?, ?, ?, ?, ?, NULL, ?, NULL, NULL, NULL, NULL)
            """,
            (stock_id, source_serial, announce_date, original_filename,
             len(pdf_bytes), now_iso),
        )
        conn.commit()

        # Summarize
        summary_error: str | None = None
        try:
            res = summarize_pdf(pdf_path)
            conn.execute(
                """
                UPDATE investor_conference_uploads
                   SET pdf_pages = ?, summary = ?, summary_model = ?,
                       summary_generated_at = ?, summary_error = NULL
                 WHERE stock_id = ? AND source_serial = ?
                """,
                (res["pages"], res["text"], res["model"],
                 _dt.now().isoformat(timespec="seconds"),
                 stock_id, source_serial),
            )
            conn.commit()
            return {
                "ok": True,
                "stock_id": stock_id,
                "source_serial": source_serial,
                "pdf_pages": res["pages"],
                "summary": res["text"],
                "model": res["model"],
            }
        except Exception as e:
            summary_error = str(e)[:500]
            conn.execute(
                "UPDATE investor_conference_uploads SET summary_error = ? "
                "WHERE stock_id = ? AND source_serial = ?",
                (summary_error, stock_id, source_serial),
            )
            conn.commit()
            return {
                "ok": False,
                "stock_id": stock_id,
                "source_serial": source_serial,
                "error": summary_error,
            }
    finally:
        conn.close()


def investor_conferences(codes: list[str], days_back: int = 30) -> dict[str, Any]:
    """法說會 schedule view：列出指定 codes 在過去 N 天 + 未來（subject 有
    parsed conference_date 才算）的法說會 announcements，附上 upload 狀態
    與摘要。前端用這個 endpoint 顯示行事曆 panel + 上傳入口。
    """
    from api.conference_parser import parse as parse_conf

    conn = connect()
    try:
        if not codes:
            return {"upcoming": [], "recent_done": [], "recent_pending": [], "as_of": _today().isoformat()}

        today = _today()
        since = (today - timedelta(days=days_back)).isoformat()
        placeholders = ",".join("?" * len(codes))

        rows = conn.execute(
            f"""
            SELECT a.announce_date, a.stock_id, a.serial_number, a.subject, a.company_name,
                   u.pdf_uploaded_at, u.pdf_filename, u.summary, u.summary_model,
                   u.summary_generated_at, u.summary_error
            FROM announcements a
            LEFT JOIN investor_conference_uploads u
              ON u.stock_id = a.stock_id AND u.source_serial = a.serial_number
            WHERE a.stock_id IN ({placeholders})
              AND a.announce_date >= ?
              AND (a.subject LIKE '%法說%' OR a.subject LIKE '%法人說明會%' OR a.subject LIKE '%投資人說明會%')
            ORDER BY a.announce_date DESC, a.announce_time DESC
            """,
            (*codes, since),
        ).fetchall()

        upcoming: list[dict[str, Any]] = []
        recent_done: list[dict[str, Any]] = []
        recent_pending: list[dict[str, Any]] = []

        for r in rows:
            (
                ad, stock_id, serial, subject, company_name,
                pdf_uploaded_at, pdf_filename, summary, summary_model,
                summary_generated_at, summary_error,
            ) = r
            meta = parse_conf(subject)
            if not meta.get("is_conference"):
                continue

            entry = {
                "stock_id": stock_id,
                "company_name": company_name,
                "announce_date": ad,
                "subject": subject,
                "serial_number": serial,
                "conference_date": meta.get("conference_date"),
                "host_type": meta.get("host_type"),
                "host_broker": meta.get("host_broker"),
                "season": meta.get("season"),
                "uploaded": pdf_uploaded_at is not None,
                "pdf_filename": pdf_filename,
                "summary": summary,
                "summary_model": summary_model,
                "summary_generated_at": summary_generated_at,
                "summary_error": summary_error,
            }

            # 排序：有 conference_date 的看那個；沒有的退而用 announce_date 當基準
            ref_date = meta.get("conference_date") or ad
            try:
                ref = date.fromisoformat(ref_date)
            except (TypeError, ValueError):
                ref = today

            if ref > today:
                upcoming.append(entry)
            elif entry["uploaded"]:
                recent_done.append(entry)
            else:
                recent_pending.append(entry)

        # 排序：upcoming 由近到遠；其他由新到舊（已是 SQL 排序，但 ref 可能不同，再排一次）
        upcoming.sort(key=lambda e: e.get("conference_date") or e["announce_date"])
        recent_done.sort(key=lambda e: e["announce_date"], reverse=True)
        recent_pending.sort(key=lambda e: e["announce_date"], reverse=True)

        return {
            "upcoming": upcoming,
            "recent_done": recent_done,
            "recent_pending": recent_pending,
            "as_of": today.isoformat(),
            "days_back": days_back,
        }
    finally:
        conn.close()


def _score_swing_fund(
    revenue_yoy_3m: float | None,
    revenue_yoy_1m: float | None,
    roe: float | None,
) -> tuple[int, dict[str, Any]]:
    """波段回檔 基本面 (max 100)：階梯式給分（2026-05-16 改）。
    原本「過 ROE 8% / 3M YoY > 0 / 1M YoY > 0」三條都 binary 拿滿，
    結果一堆檔在 100 分並列。改成 tiered scoring 拉開鑑別度。
    刻意拔除 FCF / 負債比 / 殖利率（留給 Core-Value）。
    """
    score = 0
    detail: dict[str, Any] = {}

    # 獲利底線 (max 40)：ROE 階梯
    if roe is not None:
        detail["roe"] = round(roe, 1)
        if roe >= 20:
            score += 40
        elif roe >= 15:
            score += 30
        elif roe >= 8:
            score += 20

    # 基礎動能 (max 30)：3M YoY 階梯
    if revenue_yoy_3m is not None:
        detail["revenue_yoy_3m"] = round(revenue_yoy_3m, 1)
        if revenue_yoy_3m >= 20:
            score += 30
        elif revenue_yoy_3m >= 10:
            score += 20
        elif revenue_yoy_3m > 0:
            score += 10

    # 短線催化 (max 30)：1M 正成長 + 加速 bonus
    if revenue_yoy_1m is not None:
        detail["revenue_yoy_1m"] = round(revenue_yoy_1m, 1)
        if revenue_yoy_1m > 0:
            score += 15
        # 加速因子：1M > 3M（回檔期間業績還在衝）
        if (
            revenue_yoy_3m is not None
            and revenue_yoy_1m > revenue_yoy_3m
        ):
            score += 15
            detail["revenue_accelerating"] = True

    return min(score, 100), detail


def _score_swing_tech(
    last_close: float,
    closes: list[float],
    highs: list[float],
    volumes: list[int],
    bouncing: bool,
    near_support: bool,
) -> tuple[int, dict[str, Any]]:
    """波段回檔 技術面 (max 100)：階梯式給分（2026-05-16 改）。
    定義「黃金拉回打擊區」(12-20%) 跟「窒息量」(< 0.6) 拿滿；普通的只給一半。
    """
    score = 0
    detail: dict[str, Any] = {"bouncing": bouncing, "near_support": near_support}

    # 1. 趨勢保護 (max 30)：MA20 > MA60 +20、再踩穩 MA20 +10；
    #    退而求其次 close > MA240 +10
    ma20 = ma60 = ma240 = None
    if len(closes) >= 20:
        ma20 = sum(closes[-20:]) / 20
        detail["ma20"] = round(ma20, 2)
    if len(closes) >= 60:
        ma60 = sum(closes[-60:]) / 60
        detail["ma60"] = round(ma60, 2)
    if len(closes) >= 240:
        ma240 = sum(closes[-240:]) / 240
        detail["ma240"] = round(ma240, 2)

    if ma20 is not None and ma60 is not None and ma20 > ma60:
        score += 20
        detail["bullish_trend"] = True
        # 強勢防守：MA20 > MA60 + 收盤踩穩 MA20，再 +10
        if last_close > ma20:
            score += 10
            detail["above_ma20"] = True
    elif ma240 is not None and last_close > ma240:
        score += 10  # 退而求其次的年線保護

    # 2. 健康回檔區間 (max 30)：黃金 12-20% +30、邊緣 10-12% / 20-25% +15
    if len(highs) >= 252:
        gap = (max(highs[-252:]) - last_close) / last_close * 100
        detail["high_gap_pct"] = round(gap, 1)
        if 10 <= gap <= 25:
            detail["healthy_pullback"] = True
            if 12 <= gap <= 20:
                score += 30
                detail["golden_zone"] = True
            else:
                score += 15

    # 3. 支撐區 (max 20)：明確反彈 bouncing +20；僅靠近 (near_support / MA60 ±3%) +10
    if bouncing:
        score += 20
        detail["support_zone"] = True
    elif near_support:
        score += 10
        detail["support_zone"] = True
    elif ma60 is not None and abs(last_close - ma60) / ma60 < 0.03:
        score += 10
        detail["support_zone"] = True
        detail["near_ma60"] = True

    # 4. 量縮 (max 20)：窒息量 ratio < 0.6 +20；普通量縮 < 1.0 +10
    #    基準用「前 20 日成交量中位數」而非算術平均：平均會被單一天量（blow-off /
    #    出貨爆量）灌爆，使之後的正常量被誤判成窒息量縮。實例 6182 合晶 2026-05：
    #    5/27 天量 2.1 億股後，正常 9.8M 量對「含天量的均量」ratio 變 0.19 → 假性窒息。
    #    中位數對單一極端值穩健，能反映「典型」近期量。
    if len(volumes) >= 21 and volumes[-1] > 0:
        vol_median_prior_20 = statistics.median(volumes[-21:-1])
        detail["vol_today"] = round(volumes[-1], 0)
        detail["vol_prior_20_median"] = round(vol_median_prior_20, 0)
        if vol_median_prior_20 > 0:
            ratio = volumes[-1] / vol_median_prior_20
            detail["vol_ratio"] = round(ratio, 2)
            if ratio < 0.6:
                score += 20
                detail["volume_contraction"] = True
                detail["volume_choking"] = True
            elif ratio < 1.0:
                score += 10
                detail["volume_contraction"] = True

    return min(score, 100), detail


def _score_swing_chips(
    foreign_4w: int,
    trust_4w: int,
    foreign_streak: int,
    trust_streak: int,
) -> tuple[int, dict[str, Any]]:
    """波段回檔 籌碼面 (max 100)：階梯式給分（2026-05-16 改）。
    引入買盤強度級距 + 投信「有買 + 連買」雙條件 + 外資賣壓精緻化。
    """
    score = 0
    detail = {
        "foreign_4w": foreign_4w,
        "trust_4w": trust_4w,
        "foreign_streak": foreign_streak,
        "trust_streak": trust_streak,
    }

    # 1. 中線安定 (max 40)：外資+投信 4w 買越多分越高
    core_inst_4w = foreign_4w + trust_4w
    detail["core_inst_4w"] = core_inst_4w
    if core_inst_4w > 2000:
        score += 40
    elif core_inst_4w > 500:
        score += 30
    elif core_inst_4w > 0:
        score += 20

    # 2. 投信護體 (max 30)：同時「有買 + 連買」拿滿；只一條 +15
    if trust_4w > 0 and trust_streak >= 3:
        score += 30
        detail["trust_protect"] = True
        detail["trust_full"] = True
    elif trust_4w > 0 or trust_streak >= 3:
        score += 15
        detail["trust_protect"] = True

    # 3. 賣壓不重 (max 30)：外資連買 +30、頂多連賣 1-2 +20、3-4 +10、≥5 退 0
    if foreign_streak > 0:
        score += 30
        detail["no_foreign_dump"] = True
        detail["foreign_buying_streak"] = True
    elif foreign_streak > -3:
        score += 20
        detail["no_foreign_dump"] = True
    elif foreign_streak > -5:
        score += 10
        detail["no_foreign_dump"] = True

    return min(score, 100), detail


def _neutralize_chips(
    fund_score: int, tech_score: int, chips_score: int, chips_weight: float,
    fund_weight: float, tech_weight: float,
) -> tuple[float, dict[str, int]]:
    """籌碼中性模式下的加權總分 + tag 維度。

    把籌碼權重從分母移除並把剩餘權重重新正規化（例如 0.4/0.3/0.3 → 0.4/0.3
    再除以 0.7），總分維持 0–100 可比；tag 判定的維度字典也不含 chips，
    否則「每維 ≥ 門檻」會被一個不存在的維度卡死。
    """
    denom = fund_weight + tech_weight
    total = round((fund_weight * fund_score + tech_weight * tech_score) / denom, 1)
    return total, {"fund": fund_score, "tech": tech_score}


def _strength_tag(
    total: float,
    dims: dict[str, int],
    strong_total: int = 85,
    strong_dim: int = 70,
    watch_total: int = 70,
) -> str:
    """強推稀有；觀察；其他參考。Thresholds 可由 caller 客製（核心 vs 動能不同）。"""
    if total >= strong_total and all(v >= strong_dim for v in dims.values()):
        return "strong"
    if total >= watch_total:
        return "watch"
    return "ref"


def _build_swing_reasons(fund: dict, tech: dict, chips: dict) -> dict[str, list[str]]:
    """從 raw details 生出可讀的推薦理由。波段回檔版（2026-05-16 階梯化後增強）。"""
    f: list[str] = []
    t: list[str] = []
    c: list[str] = []

    # 基本面：ROE 標出階梯所在；3M 標出階梯；1M 加速 bonus 醒目化
    roe = fund.get("roe")
    if roe is not None and roe >= 20:
        f.append(f"ROE {roe:.1f}%（≥ 20% 頂級）")
    elif roe is not None and roe >= 15:
        f.append(f"ROE {roe:.1f}%（≥ 15% 優等）")
    elif roe is not None and roe >= 8:
        f.append(f"ROE {roe:.1f}%（過及格線）")
    yoy3 = fund.get("revenue_yoy_3m")
    if yoy3 is not None and yoy3 >= 20:
        f.append(f"營收 3M YoY +{yoy3:.1f}%（強勁）")
    elif yoy3 is not None and yoy3 >= 10:
        f.append(f"營收 3M YoY +{yoy3:.1f}%（穩健）")
    elif yoy3 is not None and yoy3 > 0:
        f.append(f"營收 3M YoY +{yoy3:.1f}%（緩步）")
    yoy1 = fund.get("revenue_yoy_1m")
    if yoy1 is not None and yoy1 > 0:
        f.append(f"最新單月 YoY +{yoy1:.1f}%")
    if fund.get("revenue_accelerating"):
        f.append("✨ 1M 動能 > 3M（業績加速）")

    # 技術面：強勢防守、黃金區、窒息量 醒目化
    if tech.get("bullish_trend"):
        if tech.get("above_ma20"):
            t.append("✨ 強勢防守（MA20 > MA60 且 收盤站上 MA20）")
        else:
            t.append("大趨勢多頭（MA20 > MA60）")
    elif tech.get("ma240") is not None and tech.get("ma60") is None:
        # ma240 fallback case — rare but possible if MA60 missing
        pass
    hg = tech.get("high_gap_pct")
    if tech.get("golden_zone") and hg is not None:
        t.append(f"✨ 黃金回檔區（距 12M 高 {hg:.1f}%，12-20%）")
    elif tech.get("healthy_pullback") and hg is not None:
        t.append(f"健康回檔邊緣（距 12M 高 {hg:.1f}%）")
    if tech.get("support_zone"):
        if tech.get("bouncing"):
            t.append("✨ 近期反彈訊號（觸支撐 紅 K）")
        elif tech.get("near_support"):
            t.append("貼近近期低點支撐")
        elif tech.get("near_ma60"):
            t.append("收盤貼齊季線（MA60 ±3%）")
    if tech.get("volume_choking"):
        vr = tech.get("vol_ratio")
        t.append(f"✨ 窒息量縮（{vr:.0%} 前 20 日中位量，賣壓竭盡）" if vr else "✨ 窒息量縮（< 60% 中位量）")
    elif tech.get("volume_contraction"):
        vr = tech.get("vol_ratio")
        t.append(f"量縮（{vr:.0%} 前 20 日中位量）" if vr else "量縮（< 100% 中位量）")

    # 籌碼面：買盤強度標階梯；投信「有買 + 連買」雙吃醒目化；外資反向連買醒目化
    cit = chips.get("core_inst_4w", 0)
    if cit > 2000:
        c.append(f"✨ 外資+投信 4 週 +{cit:,} 張（中線強力安定）")
    elif cit > 500:
        c.append(f"外資+投信 4 週 +{cit:,} 張（中線安定）")
    elif cit > 0:
        c.append(f"外資+投信 4 週 +{cit:,} 張")
    if chips.get("trust_full"):
        ts = chips.get("trust_streak", 0)
        tw = chips.get("trust_4w", 0)
        c.append(f"✨ 投信 4 週 +{tw:,} 張 且 連買 {ts} 日（雙重護體）")
    elif chips.get("trust_protect"):
        tw = chips.get("trust_4w", 0)
        ts = chips.get("trust_streak", 0)
        if ts >= 3:
            c.append(f"投信連買 {ts} 日（護體）")
        elif tw > 0:
            c.append(f"投信 4 週 +{tw:,} 張（護體）")
    if chips.get("foreign_buying_streak"):
        fs = chips.get("foreign_streak", 0)
        c.append(f"✨ 外資連買 {fs} 日（回檔期還在吃貨）")
    elif chips.get("no_foreign_dump"):
        fs = chips.get("foreign_streak", 0)
        if fs <= -1:
            c.append(f"外資未連賣 5 日（最近連賣 {-fs} 日）")
        else:
            c.append("外資未連賣 5 日")

    return {"fundamental": f, "technical": t, "chips": c}


def _score_momentum_for_code(
    conn,
    code: str,
    industry: str | None,
    prices: list[tuple],
    rev_rows: list[tuple],
    chips_rows: list[tuple],
    t: Thresholds,
) -> dict[str, Any] | None:
    """波段回檔（mode key 仍叫 momentum 維持 backward-compat）single-source-
    of-truth scoring。同 _score_core_value_for_code / _score_growth_for_code
    模式，把 `weekly_picks` 內 per-code 與 `score_stock` 內 inline 的同套
    邏輯統一到此函數。

    Inputs（caller 預載資料）:
      prices:      (date, h, l, c, v) ASC by date
      rev_rows:    (year, month, revenue) ASC
      chips_rows:  (date, fn, tn, dn) ASC，給 4w 加總 + streak

    Returns {scores, tag, details, reasons} 或 None（< 60 個交易日）。
    Caller 自己 wrap meta (code/name/industry/last_close)。
    """
    if len(prices) < 60:
        return None
    closes = [r[3] for r in prices]
    highs = [r[1] for r in prices]
    lows = [r[2] for r in prices]
    volumes = [r[4] or 0 for r in prices]
    last_close = closes[-1]

    # bouncing / near_support
    lookback_idx = max(0, len(closes) - t.lookback_months * 21)
    window_lows = lows[lookback_idx:]
    support = min(window_lows) if window_lows else last_close
    distance_pct = (last_close - support) / support * 100
    near_support = abs(distance_pct) <= t.near_support_pct
    touch_zone = support * (1 + t.near_support_pct / 100)
    recent_touch = any(lo <= touch_zone for lo in lows[-t.bounce_lookback_days:])
    bouncing = (
        recent_touch and len(closes) >= 2 and closes[-1] > closes[-2]
    )

    # Revenue YoY 3M + 1M
    yoy_3m: float | None = None
    yoy_1m: float | None = None
    if len(rev_rows) >= 15:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        last3 = rev_rows[-3:]
        yoys = []
        for y, m_, r in last3:
            prev = rev_map.get((y - 1, m_))
            if prev and prev > 0:
                yoys.append((r - prev) / prev * 100)
        if yoys:
            yoy_3m = sum(yoys) / len(yoys)
    if len(rev_rows) >= 13:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        y, m_, r = rev_rows[-1]
        prev = rev_map.get((y - 1, m_))
        if prev and prev > 0:
            yoy_1m = (r - prev) / prev * 100

    # ROE only（不用 fcf/debt_ratio，已從 swing 基本面拔除）
    health = _financial_health(conn, code, industry)
    roe = health["roe"] if health else None

    fund_score, fund_d = _score_swing_fund(yoy_3m, yoy_1m, roe)
    tech_score, tech_d = _score_swing_tech(
        last_close, closes, highs, volumes, bouncing, near_support
    )

    # Chips: 4w 加總 + streak（chips_rows 統一 4-tuple (d, fn, tn, dn) 索引）
    recent = chips_rows[-20:]
    foreign_4w = sum((r[1] or 0) for r in recent)
    trust_4w = sum((r[2] or 0) for r in recent)

    def _streak(idx: int) -> int:
        s = 0
        for r in reversed(chips_rows):
            v = r[idx] or 0
            if v == 0:
                break
            if v > 0:
                if s >= 0:
                    s += 1
                else:
                    break
            else:
                if s <= 0:
                    s -= 1
                else:
                    break
        return s

    foreign_streak = _streak(1)
    trust_streak = _streak(2)
    chips_score, chips_d = _score_swing_chips(
        foreign_4w, trust_4w, foreign_streak, trust_streak
    )

    if _chips_neutral():
        total_score, tag_dims = _neutralize_chips(
            fund_score, tech_score, chips_score, 0.3, 0.4, 0.3
        )
    else:
        total_score = round(
            0.4 * fund_score + 0.3 * tech_score + 0.3 * chips_score, 1
        )
        tag_dims = {"fund": fund_score, "tech": tech_score, "chips": chips_score}
    tag = _strength_tag(
        int(total_score),
        tag_dims,
        strong_total=75,
        strong_dim=60,
        watch_total=60,
    )

    return {
        "scores": {
            "fundamental": fund_score,
            "technical": tech_score,
            "chips": chips_score,
            "total": total_score,
        },
        "tag": tag,
        "details": {
            "fundamental": fund_d,
            "technical": tech_d,
            "chips": chips_d,
        },
        "reasons": _build_swing_reasons(fund_d, tech_d, chips_d),
    }


def weekly_picks(t: Thresholds, limit: int = 20, min_cap_yi: float = 100) -> dict[str, Any]:
    """Bulk-score the >= min_cap_yi universe across 波段回檔三大面，return top N。
    2026-05 重構：原本動能模式有 style drift（殖利率 / FCF 等價值因子混進來），
    現在徹底切成「波段回檔 / 趨勢低接 (Buy the Dip)」專武，買量縮支撐處。
    強勢突破交給 /api/picks/breakout，這支專注健康回檔買點。
    """
    conn = connect()
    try:
        # 1. Load universe (>= min_cap_yi)
        threshold = int(min_cap_yi * 100_000_000)
        codes_with_meta = conn.execute(
            """
            SELECT m.stock_id, COALESCE(u.stock_name, m.stock_id), u.industry
            FROM market_cap_snapshot m
            LEFT JOIN stock_universe u ON u.stock_id = m.stock_id
            WHERE m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
              AND m.market_cap >= ?
              AND COALESCE(u.category, 'common') = 'common'
            ORDER BY m.market_cap DESC
            """,
            (threshold,),
        ).fetchall()
        codes = [c[0] for c in codes_with_meta]
        meta = {c[0]: {"name": c[1], "industry": c[2]} for c in codes_with_meta}

        if not codes:
            return {"snapshot_date": None, "rows": [], "total": 0}

        # 2. Bulk-load price_daily (last ~14 months) — 含 volume 給量縮判斷用
        today = _today()
        since_price = (today - timedelta(days=420)).isoformat()
        prices_by_code: dict[str, list[tuple]] = {}
        for code, d, h, l, c, v in conn.execute(
            "SELECT code, date, high, low, close, volume FROM price_daily "
            "WHERE date >= ? AND close IS NOT NULL ORDER BY code, date",
            (since_price,),
        ):
            prices_by_code.setdefault(code, []).append((d, h, l, c, v))

        # 3. Bulk-load chips (last 4 weeks)
        since_chips = (today - timedelta(days=35)).isoformat()
        chips_by_code: dict[str, list[tuple]] = {}
        for code, d, fn, tn, dn in conn.execute(
            "SELECT code, date, foreign_net, trust_net, dealer_net "
            "FROM institutional_daily WHERE date >= ? ORDER BY code, date",
            (since_chips,),
        ):
            chips_by_code.setdefault(code, []).append((d, fn or 0, tn or 0, dn or 0))

        # 4. Bulk-load monthly revenue (24 months) → 3M / 單月 YoY per code
        rev_by_code: dict[str, list[tuple]] = {}
        for code, y, m, rev in conn.execute(
            "SELECT code, year, month, revenue FROM revenue_monthly "
            "WHERE revenue IS NOT NULL ORDER BY code, year, month"
        ):
            rev_by_code.setdefault(code, []).append((y, m, rev))

        # 5. Iterate codes, score via shared helper
        results: list[dict[str, Any]] = []
        for code in codes:
            m = meta.get(code, {})
            payload = _score_momentum_for_code(
                conn,
                code,
                industry=m.get("industry"),
                prices=prices_by_code.get(code, []),
                rev_rows=rev_by_code.get(code, []),
                chips_rows=chips_by_code.get(code, []),
                t=t,
            )
            if payload is None:
                continue
            last_close = prices_by_code.get(code, [])[-1][3]
            results.append(
                {
                    "code": code,
                    "name": m.get("name"),
                    "industry": m.get("industry"),
                    "last_close": round(last_close, 2),
                    **payload,
                }
            )

        results.sort(key=lambda r: r["scores"]["total"], reverse=True)
        _attach_peer_rank_in_tag(conn, results)

        # ─── 同 tag cap 防壟斷（取代舊 industry cap，2026-05）───
        # 熱度定義：tag 內所有 stock 的 (技術分 + 籌碼分) 中位數，
        # 反映「動能 + 法人在買」雙重訊號。
        DEFAULT_CAP = 2
        HOT_CAP = 4
        top, _, hot_tags = _apply_tag_cap(
            conn, results, limit,
            heat_score_keys=("technical", "chips"),
            default_cap=DEFAULT_CAP, hot_cap=HOT_CAP,
        )

        snapshot = conn.execute(
            "SELECT MAX(snapshot_date) FROM market_cap_snapshot"
        ).fetchone()[0]

        _apply_ocf_veto(conn, top)  # 現金品質 veto：severe 的 strong 降 watch
        _sort_picks_by_tag_tier(top)
        _attach_tags(conn, top)
        return {
            "snapshot_date": snapshot,
            "computed_at": _today().isoformat(),
            "limit": limit,
            "min_cap_yi": min_cap_yi,
            "weights": {"fundamental": 0.4, "technical": 0.3, "chips": 0.3},
            "default_cap": DEFAULT_CAP,
            "hot_cap": HOT_CAP,
            # hot_industries 欄位 name 保留前端 backward-compat；內容已改為 tag
            # （半導體_IC設計 / 散熱 等子產業，非 FinMind 粗 industry）
            "hot_industries": hot_tags,
            "rows": top,
            "total_scored": len(results),
        }
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────────────
# 核心 picks：大型權值股（市值 ≥ 1000 億）+ 估值合理 + 體質穩健
# 不參考籌碼面（大型股本來就是法人調節主戰場，net flow 雜訊大）
# ──────────────────────────────────────────────────────────────────────


def _score_core_fund(
    yoy_3m: float | None,
    roe: float | None,
    debt_ratio: float | None,
    fcf: float | None,
    ttm_income: float | None,
) -> tuple[int, dict[str, Any]]:
    """Core 基本面（工業股版）：5 道防禦各 +20，max 100。
    Core-Value 靈魂是「穩健防禦不是成長爆發」，只要每道都過及格就拿滿，
    不另設「優等生 +10」分層 — 那特權留給 Core-Growth / Breakout。
    金融股請走 `_score_core_fin_fund` (FCF / 負債比對銀行業沒意義)。
    """
    score = 0
    detail: dict[str, Any] = {"engine": "industrial"}
    if yoy_3m is not None:
        detail["revenue_yoy_3m"] = round(yoy_3m, 1)
        if yoy_3m > 0:
            score += 20
    if roe is not None:
        detail["roe"] = round(roe, 1)
        if roe >= 8:
            score += 20
    if debt_ratio is not None:
        detail["debt_ratio"] = round(debt_ratio, 1)
        if debt_ratio < 60:
            score += 20
    if fcf is not None:
        detail["fcf_b"] = round(fcf / 1e9, 2)
        if fcf > 0:
            score += 20
    if ttm_income is not None:
        detail["ttm_income_b"] = round(ttm_income / 1e9, 2)
        if ttm_income > 0:
            score += 20
    return min(score, 100), detail


def _score_core_fin_fund(
    yoy_3m: float | None,
    roe: float | None,
    roa: float | None,
    ttm_income: float | None,
) -> tuple[int, dict[str, Any]]:
    """Core 基本面（金融股版）：拔除 FCF / 負債比（對銀行業沒意義 — 存款本身
    就是負債），改放大獲利能力 + 資產報酬。max 100。
    - 高獲利門檻：ROE ≥ 10% +40（金控/銀行的核心，比工業股要求嚴）
    - 資產運用：ROA > 0.5% +30（金融業 ROA 普遍 < 1%，0.5% 已是及格線）
    - 營收穩定：3M YoY > 0 +15（金融業淨收益成長）
    - 絕對獲利：TTM 淨利 > 0 +15
    """
    score = 0
    detail: dict[str, Any] = {"engine": "financial"}
    if roe is not None:
        detail["roe"] = round(roe, 1)
        if roe >= 10:
            score += 40
    if roa is not None:
        detail["roa"] = round(roa, 2)
        if roa > 0.5:
            score += 30
    if yoy_3m is not None:
        detail["revenue_yoy_3m"] = round(yoy_3m, 1)
        if yoy_3m > 0:
            score += 15
    if ttm_income is not None:
        detail["ttm_income_b"] = round(ttm_income / 1e9, 2)
        if ttm_income > 0:
            score += 15
    return min(score, 100), detail


def _score_core_valuation(
    per: float | None,
    per_pct: float | None,
    pbr_pct: float | None,
    dy: float | None,
    peer_ranks: dict[str, Any] | None = None,
    yoy_3m: float | None = None,
    yoy_1m: float | None = None,
) -> tuple[int, dict[str, Any]]:
    """Core 估值面：自身歷史區間（max 90）+ 同業相對位置 bonus（max 39）。
    合起來 cap 100。

    自身（max 90）：
    - 殖利率 ≥ 4% +25 / ≥ 5% 再 +10
    - PER 24M 下 25% +30、下半 +15
    - PBR 24M 下半 +25

    同業（peer_ranks 有值才加；max 39）：
    - PER peer rank < 0.25 +15、< 0.50 +8
    - PBR peer rank < 0.25 +12、< 0.50 +6
    - DY peer rank > 0.75 +12、< 0.50 +6

    **Value Trap Veto** — 當 yoy_3m < 0 **且** yoy_1m < 0（本業雙重衰退）：
    景氣循環股（航運、塑化）在主跌段，分子（過去配息 / 過去 EPS）還沒更新，
    算出來的殖利率會飆破 8-10%，PER / PBR 也都在 24M 區間底部 — 這是
    最致命的 **價值陷阱**。明年股息發不出來、PER 隨著 EPS 崩跌會繼續走高。
    觸發時：**殖利率 + PER + PBR 三項自身歷史分數全部歸 0**。
    同業相對位置（peer_rank）保留 — 那是橫向比較不受個別衰退影響。
    """
    score = 0
    detail: dict[str, Any] = {
        "per": round(per, 2) if per is not None else None,
        "per_pct": round(per_pct, 2) if per_pct is not None else None,
        "pbr_pct": round(pbr_pct, 2) if pbr_pct is not None else None,
        "dy": round(dy, 2) if dy is not None else None,
    }
    # Value Trap Veto: 本業雙重衰退 → 自身歷史估值全歸 0（殖利率也殺到底，
    # 因為衰退股的高殖利率是「分母崩盤被動拉高」的陷阱，不是真正高息護城河）
    value_trap = (
        yoy_3m is not None and yoy_3m < 0
        and yoy_1m is not None and yoy_1m < 0
    )
    if value_trap:
        detail["value_trap_veto"] = True
        detail["yoy_3m_for_veto"] = round(yoy_3m, 1)
        detail["yoy_1m_for_veto"] = round(yoy_1m, 1)

    # --- 自身歷史區間（veto 時全部 skip）---
    if not value_trap:
        if dy is not None:
            if dy >= 4:
                score += 25
                if dy >= 5:
                    score += 10
        if per_pct is not None:
            if per_pct < 0.25:
                score += 30
            elif per_pct < 0.50:
                score += 15
        if pbr_pct is not None and pbr_pct < 0.50:
            score += 25

    # --- 同業相對（不受 veto 影響）---
    if peer_ranks:
        per_r = peer_ranks.get("per_rank")
        pbr_r = peer_ranks.get("pbr_rank")
        dy_r = peer_ranks.get("dy_rank")
        detail["peer_per_rank"] = round(per_r, 2) if per_r is not None else None
        detail["peer_pbr_rank"] = round(pbr_r, 2) if pbr_r is not None else None
        detail["peer_dy_rank"] = round(dy_r, 2) if dy_r is not None else None
        if per_r is not None:
            if per_r < 0.25:
                score += 15
            elif per_r < 0.50:
                score += 8
        if pbr_r is not None:
            if pbr_r < 0.25:
                score += 12
            elif pbr_r < 0.50:
                score += 6
        if dy_r is not None:
            if dy_r > 0.75:
                score += 12
            elif dy_r > 0.50:
                score += 6

    return min(score, 100), detail


def _score_core_tech(
    last_close: float,
    closes: list[float],
    highs: list[float],
    lows: list[float],
) -> tuple[int, dict[str, Any]]:
    """Core 技術面：左側接刀安全網（max 100）。
    2026-05 收緊：千億巨獸跌太深通常是外資大舉降評撤出，不能無腦接刀。
    - 健康回檔區間收緊：距 12M 高 < 25%（原本 < 35%；> 25% 讓它去不接刀）
    - 均線打底：收盤 > MA20 且 MA20[今]>=MA20[5天前]（原本只看收>MA60）
    - 長線支撐：距 12M 低 > 10%（原本 > 20%；放寬讓真正打底的票過關）
    - 短線動能：近 4 週 momentum > 0（不變）
    """
    score = 0
    detail: dict[str, Any] = {}

    # 健康回檔區間 (30)：距 12M 高 < 25%
    if len(highs) >= 252:
        gap = (max(highs[-252:]) - last_close) / last_close * 100
        detail["high_gap_pct"] = round(gap, 1)
        if gap < 25:
            score += 30

    # 均線打底 (30)：收 > MA20 且 MA20 走平或向上（MA20[今] >= MA20[5 天前]）
    if len(closes) >= 25:
        ma20_today = sum(closes[-20:]) / 20
        ma20_5d_ago = sum(closes[-25:-5]) / 20
        detail["ma20"] = round(ma20_today, 2)
        detail["ma20_slope_5d_pct"] = round((ma20_today - ma20_5d_ago) / ma20_5d_ago * 100, 2) if ma20_5d_ago > 0 else None
        if last_close > ma20_today and ma20_today >= ma20_5d_ago:
            score += 30
            detail["ma20_basing"] = True

    # 長線支撐 (20)：距 12M 低 > 10%
    if len(lows) >= 252:
        low_12m = min(lows[-252:])
        ratio = (last_close - low_12m) / low_12m * 100 if low_12m > 0 else 0
        detail["above_low_pct"] = round(ratio, 1)
        if ratio > 10:
            score += 20

    # 短線動能 (20)：4 週 momentum > 0
    if len(closes) >= 21:
        chg = (closes[-1] - closes[-21]) / closes[-21] * 100 if closes[-21] > 0 else 0
        detail["momentum_4w_pct"] = round(chg, 1)
        if chg > 0:
            score += 20

    return min(score, 100), detail


def _score_core_chips_bonus(
    dividend_yield: float | None,
    trust_2w: int,
    trust_streak: int,
) -> tuple[int, dict[str, Any]]:
    """Core 籌碼面 Alpha Overlay (max 20)：高股息 ETF 被動買盤護體。
    Core-Value 本質不評籌碼，但當今台股高股息 ETF 資金洪流就是最硬的底。
    這 20 分作為**外掛裝甲**直接加在「加權後 total」上（不污染 3 維度給牌
    邏輯）— 避免拉高 valuation 維度時誤讓估值不及格的票拿到 strong tag。

    觸發條件（同時成立）：
    - 殖利率 ≥ 4%（觸發 ETF 選股池門檻）
    - 投信近 2 週 (10 個交易日) 淨買超 > 0 **或** 投信連續買超 ≥ 3 日
    """
    detail: dict[str, Any] = {
        "trust_2w": trust_2w,
        "trust_streak": trust_streak,
        "dy_for_bonus": round(dividend_yield, 2) if dividend_yield is not None else None,
    }
    if (
        dividend_yield is not None
        and dividend_yield >= 4
        and (trust_2w > 0 or trust_streak >= 3)
    ):
        detail["etf_protect"] = True
        return 20, detail
    return 0, detail


def _build_core_reasons(
    fund: dict,
    val: dict,
    tech: dict,
    chips_bonus: dict | None = None,
) -> dict[str, list[str]]:
    f: list[str] = []
    v: list[str] = []
    t: list[str] = []
    c: list[str] = []

    engine = fund.get("engine", "industrial")
    yoy = fund.get("revenue_yoy_3m")
    if yoy is not None and yoy > 0:
        f.append(f"營收 3M YoY +{yoy:.1f}%")
    roe = fund.get("roe")
    if roe is not None:
        # 工業股門檻 8%、金融股門檻 10%
        threshold = 10 if engine == "financial" else 8
        if roe >= threshold:
            f.append(f"ROE {roe:.1f}%")
    if engine == "financial":
        roa = fund.get("roa")
        if roa is not None and roa > 0.5:
            f.append(f"ROA {roa:.2f}%（金融業及格線）")
    else:
        if (dr := fund.get("debt_ratio")) is not None and dr < 60:
            f.append(f"負債比 {dr:.1f}%")
        if (fcf := fund.get("fcf_b")) is not None and fcf > 0:
            f.append(f"FCF +{fcf:.2f}B")
    ti = fund.get("ttm_income_b")
    if ti is not None and ti > 0:
        f.append(f"TTM 淨利 +{ti:.1f}B")

    # Value-Trap Veto 警告（觸發時 prepend 到 valuation reasons）
    if val.get("value_trap_veto"):
        y3 = val.get("yoy_3m_for_veto")
        y1 = val.get("yoy_1m_for_veto")
        v.append(
            f"⚠️ Value-Trap Veto：營收 3M YoY {y3:+.1f}% 且 1M YoY {y1:+.1f}%（雙重衰退），"
            "自身歷史估值（殖利率 + PER + PBR）全數歸零"
        )

    dy = val.get("dy")
    if dy is not None and dy >= 4 and not val.get("value_trap_veto"):
        v.append(f"殖利率 {dy:.2f}%")
    pp = val.get("per_pct")
    per = val.get("per")
    if pp is not None and not val.get("value_trap_veto"):
        if pp < 0.25:
            v.append(f"PER {per:.1f}（24M 區間下 1/4）")
        elif pp < 0.50:
            v.append(f"PER {per:.1f}（24M 區間下半）")
    bp = val.get("pbr_pct")
    if bp is not None and bp < 0.50 and not val.get("value_trap_veto"):
        v.append(f"PBR 在 24M 區間下半")
    # 同業相對（peer rank）— veto 不影響橫向比較
    ppr = val.get("peer_per_rank")
    if ppr is not None and ppr < 0.50:
        v.append(f"PER {'位居同業最便宜 1/4' if ppr < 0.25 else '低於同業中位數'}")
    bpr = val.get("peer_pbr_rank")
    if bpr is not None and bpr < 0.50:
        v.append(f"PBR {'位居同業最便宜 1/4' if bpr < 0.25 else '低於同業中位數'}")
    dyr = val.get("peer_dy_rank")
    if dyr is not None and dyr > 0.50:
        v.append(f"殖利率 {'位居同業最高 1/4' if dyr > 0.75 else '高於同業中位數'}")

    hg = tech.get("high_gap_pct")
    if hg is not None and hg < 25:
        t.append(f"健康回檔（距 12M 高 {hg:.1f}%，< 25%）")
    if tech.get("ma20_basing"):
        slope = tech.get("ma20_slope_5d_pct")
        if slope is not None:
            t.append(f"均線打底（收 > MA20、MA20 五日斜率 {slope:+.2f}%）")
        else:
            t.append("均線打底（收 > MA20，MA20 走平或向上）")
    al = tech.get("above_low_pct")
    if al is not None and al > 10:
        t.append(f"高於 12M 低 +{al:.1f}%（長線支撐）")
    m = tech.get("momentum_4w_pct")
    if m is not None and m > 0:
        t.append(f"近 4 週 +{m:.1f}%")

    # ETF chips bonus（外掛裝甲）— 只在觸發時才出現
    if chips_bonus and chips_bonus.get("etf_protect"):
        dy_b = chips_bonus.get("dy_for_bonus")
        t2 = chips_bonus.get("trust_2w", 0)
        ts = chips_bonus.get("trust_streak", 0)
        trust_part = (
            f"投信連買 {ts} 日" if ts >= 3
            else f"投信 2 週 +{t2:,} 張"
        )
        dy_part = f"殖利率 {dy_b:.2f}%" if dy_b is not None else "殖利率 ≥ 4%"
        c.append(f"🛡️ ETF 護體 +20（{dy_part}・{trust_part}）")

    out = {"fundamental": f, "valuation": v, "technical": t}
    if c:
        out["chips_bonus"] = c
    return out


def _percentile(value: float | None, sorted_vals: list[float]) -> float | None:
    """value 在 sorted_vals 中的位置（0–1），用於 PER/PBR 在歷史區間相對位階。"""
    if value is None or not sorted_vals:
        return None
    n = len(sorted_vals)
    # binary search
    lo, hi = 0, n
    while lo < hi:
        mid = (lo + hi) // 2
        if sorted_vals[mid] < value:
            lo = mid + 1
        else:
            hi = mid
    return lo / n if n > 0 else None


# 自身歷史 percentile 的最小樣本數（交易日）。低於這個數字，「24M 區間位階」
# 就只是把幾天幾乎相同的數字排個序，位階落在哪裡純屬雜訊 —— 而下游會拿它發
# 「PER 在 24M 區間下 1/4 → +30」這種分數。
#
# 2026-09-08 `per_pbr_daily` 的 scope 從 660 檔擴到全市場（bulk 端點反正一次回
# 整個市場）時暴露的：新納入的股票當天只有 15 天歷史，其中 226 檔落在 ≥50 億、
# 也就是「初升成長」模式的 universe 裡，會憑 15 天的排序拿到估值分數。擴 scope
# 前它們根本沒有 per_pbr、percentile 是 None，所以這道 guard 同時是「維持原本
# 正確行為」與「補上一個本來就有的漏洞」（既有股票剛跨進 universe 時同樣會中）。
#
# 120 ≈ 半年。實測門檻影響：≥50 億的 990 檔裡，669 檔有 ≥250 天、86 檔 120–249 天
# （都留著），235 檔 < 120 天（本來就不該有位階）。
MIN_SELF_PCTL_SAMPLES = 120


def _self_history_percentile(
    value: float | None, sorted_vals: list[float]
) -> float | None:
    """自身歷史區間位階；樣本不足回 None（見 `MIN_SELF_PCTL_SAMPLES`）。

    **只用於「跟自己的過去比」**。跨股票的同儕 PR（`_compute_peer_ranks_bulk`
    那類）不要用這支 —— 那邊的樣本是「同群有幾檔股票」，門檻是 PEER_MIN_N=5，
    兩者的意義與量級都不同。
    """
    if len(sorted_vals) < MIN_SELF_PCTL_SAMPLES:
        return None
    return _percentile(value, sorted_vals)


def _score_core_peer_bonus(
    roe_pr: float | None,
    per_pr: float | None,
    roe: float | None,
    per: float | None,
    is_financial: bool,
) -> tuple[int, dict[str, Any], list[str]]:
    """Core-Value 同 tag 同儕加分 (cap 20)。Returns (bonus, detail, reasons).

    Core-Value 哲學「穩健防禦 + 估值合理」，現有 scoring 已包：
      - 絕對 ROE 達標 +20
      - PER/PBR/DY 24M 自身歷史 percentile
      - PER/PBR/DY 同 tag peer rank（已是 tag-based）
    缺少的是「同 tag 內相對領先強度」—— ROE 8.1% 跟 25% 都拿 +20 absolute，
    無法區分品質 leader。peer_bonus 補這層：

      ROE 族群領先   ROE PR > 0.80 + 絕對 ROE >= 8% (工業) / 10% (金融)  → +10
      品質-估值雙擊 ROE PR > 0.70 + PER PR < 0.50 + PER > 0                → +10

    估值錯置以 PER 同 tag peer rank（既有 `peer_per_rank`）為基準，沒有重
    新計算。per_pr 與 _score_growth_peer_bonus 計算邏輯一致。
    """
    bonus = 0
    detail: dict[str, Any] = {}
    reasons: list[str] = []

    roe_floor = 10 if is_financial else 8

    if (
        roe_pr is not None and roe_pr > 0.80
        and roe is not None and roe >= roe_floor
    ):
        bonus += 10
        detail["roe_leader"] = True
        detail["roe_pr"] = round(roe_pr, 2)
        reasons.append(
            f"ROE 族群領先（{roe:.1f}%，族群前 {round((1 - roe_pr) * 100)}%）+10"
        )

    if (
        roe_pr is not None and roe_pr > 0.70
        and per_pr is not None and per_pr < 0.50
        and per is not None and per > 0
    ):
        bonus += 10
        detail["quality_value_combo"] = True
        detail["per_pr"] = round(per_pr, 2)
        reasons.append(
            f"品質-估值雙擊（ROE 族群前 {round((1 - roe_pr) * 100)}% + PE 族群下 "
            f"{round(per_pr * 100)}%）+10"
        )

    return min(bonus, 20), detail, reasons


def _score_core_value_for_code(
    conn,
    code: str,
    industry: str | None,
    prices: list[tuple],
    rev_rows: list[tuple],
    val_hist: list[tuple],
    chips_rows: list[tuple],
    peer_ranks_single: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Core-Value single-source-of-truth scoring (2026-05 refactor)。

    把原本 `weekly_core_picks` 內 per-code 那塊邏輯與 `score_stock` 裡 inline
    的 core-value scoring 統一為這個函數。任何一邊呼叫都會拿到相同分數，
    避免「加新 scoring rule 漏改 score_stock」的漂移（之前 2376 80.7 vs
    82.5 就是這種漂移）。

    Inputs（caller 預載資料）:
      prices:      list of (date, high, low, close, volume) ASC by date
      rev_rows:    list of (year, month, revenue) ASC，至少 13 筆才能算 yoy_1m
      val_hist:    list of (date, per, pbr, dy) ASC，給 24M percentile + latest
      chips_rows:  list of (date, foreign_net, trust_net, dealer_net) ASC，
                   給 ETF chips bonus (投信 2w + streak)
      peer_ranks_single: {per_rank, pbr_rank, dy_rank} from _compute_peer_ranks_bulk

    Returns {scores, tag, details, reasons} 或 None（< 60 個交易日）。
    Caller 自己 wrap meta (code/name/industry/market_cap_yi/last_close) 與
    peer_bonus（peer_bonus 抽出在 caller 端 apply，因為需要全 universe peer
    rank 才能算，per-code helper 算不來）。
    """
    if len(prices) < 60:
        return None
    closes = [r[3] for r in prices]
    highs = [r[1] for r in prices]
    lows = [r[2] for r in prices]
    last_close = closes[-1]

    # Revenue YoY 3M + 1M（後者給 Value-Trap Veto 用）
    yoy_3m: float | None = None
    yoy_1m: float | None = None
    if len(rev_rows) >= 15:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        last3 = rev_rows[-3:]
        yoys = []
        for y, m_, r in last3:
            prev = rev_map.get((y - 1, m_))
            if prev and prev > 0:
                yoys.append((r - prev) / prev * 100)
        if yoys:
            yoy_3m = sum(yoys) / len(yoys)
    if len(rev_rows) >= 13:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        y, m_, r = rev_rows[-1]
        prev = rev_map.get((y - 1, m_))
        if prev and prev > 0:
            yoy_1m = (r - prev) / prev * 100

    # Health (ROE / ROA / 負債比 / FCF / TTM 淨利)
    health = _financial_health(conn, code, industry)
    roe = health["roe"] if health else None
    roa = health["roa"] if health else None
    debt_ratio = health["debt_ratio"] if health else None
    fcf = health["fcf"] if health else None
    ttm_income = health["ttm_net_income"] if health else None

    # Valuation: latest + 24M self percentile
    if val_hist:
        latest = val_hist[-1]
        per_now = latest[1]
        pbr_now = latest[2]
        dy_now = latest[3]
        # 過濾 PER / PBR 負值 — 負 PER（虧損）/ 負 PBR（權益為負）排序後會在
        # 最前面，把 percentile 整體往右推、誤判合理估值為「便宜」。
        pers = sorted([v[1] for v in val_hist if v[1] is not None and v[1] > 0])
        pbrs = sorted([v[2] for v in val_hist if v[2] is not None and v[2] > 0])
        per_pct = _self_history_percentile(per_now, pers) if per_now is not None else None
        pbr_pct = _self_history_percentile(pbr_now, pbrs) if pbr_now is not None else None
    else:
        per_now = pbr_now = dy_now = None
        per_pct = pbr_pct = None

    # 雙引擎 routing：金融股 vs 工業股
    if _is_financial(industry):
        fund_score, fund_d = _score_core_fin_fund(yoy_3m, roe, roa, ttm_income)
    else:
        fund_score, fund_d = _score_core_fund(
            yoy_3m, roe, debt_ratio, fcf, ttm_income
        )
    val_score, val_d = _score_core_valuation(
        per_now, per_pct, pbr_pct, dy_now, peer_ranks_single,
        yoy_3m=yoy_3m, yoy_1m=yoy_1m,
    )
    tech_score, tech_d = _score_core_tech(last_close, closes, highs, lows)

    # ETF chips bonus — 投信 2w + streak（chips_rows 統一用 4-tuple
    # (date, fn, tn, dn) 來 index，避免 picks/score_stock 兩邊 indexing 偏移）
    trust_2w = sum((r[2] or 0) for r in chips_rows[-10:])
    trust_streak = 0
    for r in reversed(chips_rows):
        v = r[2] or 0
        if v == 0:
            break
        if v > 0:
            if trust_streak >= 0:
                trust_streak += 1
            else:
                break
        else:
            if trust_streak <= 0:
                trust_streak -= 1
            else:
                break
    if _chips_neutral():
        chips_bonus, chips_bonus_d = 0, {"chips_neutral": True}
    else:
        chips_bonus, chips_bonus_d = _score_core_chips_bonus(
            dy_now, trust_2w, trust_streak
        )

    # Tag 給牌用「不含 bonus 的加權 total」(避免 ETF bonus 讓估值不及格的票
    # 拿到 strong)；最終 total 顯示「加 bonus 後的 cap 100 數字」
    weighted_total = 0.5 * fund_score + 0.3 * val_score + 0.2 * tech_score
    tag = _strength_tag(
        int(round(weighted_total, 1)),
        {"fund": fund_score, "val": val_score, "tech": tech_score},
        strong_total=75,
        strong_dim=60,
        watch_total=60,
    )
    total_score = round(min(weighted_total + chips_bonus, 100), 1)

    return {
        "scores": {
            "fundamental": fund_score,
            "valuation": val_score,
            "technical": tech_score,
            "chips_bonus": chips_bonus,  # 0 or 20 (ETF 護體)
            "total": total_score,        # weighted + chips_bonus, cap 100
        },
        "tag": tag,
        "details": {
            "fundamental": fund_d,
            "valuation": val_d,
            "technical": tech_d,
            "chips_bonus": chips_bonus_d,
        },
        "reasons": _build_core_reasons(fund_d, val_d, tech_d, chips_bonus_d),
    }


def weekly_core_picks(
    t: Thresholds, limit: int = 15, min_cap_yi: float = 1000
) -> dict[str, Any]:
    """大型權值股的『估值合理 + 體質穩健』screener。"""
    conn = connect()
    try:
        threshold = int(min_cap_yi * 100_000_000)
        codes_with_meta = conn.execute(
            """
            SELECT m.stock_id, COALESCE(u.stock_name, m.stock_id), u.industry,
                   m.market_cap, m.close
            FROM market_cap_snapshot m
            LEFT JOIN stock_universe u ON u.stock_id = m.stock_id
            WHERE m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
              AND m.market_cap >= ?
              AND COALESCE(u.category, 'common') = 'common'
            ORDER BY m.market_cap DESC
            """,
            (threshold,),
        ).fetchall()
        if not codes_with_meta:
            return {"snapshot_date": None, "rows": [], "total": 0}
        meta = {
            c[0]: {
                "name": c[1],
                "industry": c[2],
                "market_cap_yi": round(c[3] / 1e8, 0) if c[3] else None,
            }
            for c in codes_with_meta
        }
        codes = [c[0] for c in codes_with_meta]

        # Bulk-load prices (~14 months for tech score)
        today = _today()
        since_price = (today - timedelta(days=420)).isoformat()
        prices_by_code: dict[str, list[tuple]] = {}
        for code, d, h, l, c, v in conn.execute(
            "SELECT code, date, high, low, close, volume FROM price_daily "
            "WHERE date >= ? AND close IS NOT NULL ORDER BY code, date",
            (since_price,),
        ):
            prices_by_code.setdefault(code, []).append((d, h, l, c, v))

        # Bulk-load valuation history (24 月) for PER/PBR percentile
        val_hist: dict[str, list[tuple]] = {}
        since_val = (today - timedelta(days=760)).isoformat()
        for code, d, per, pbr, dy in conn.execute(
            "SELECT code, date, per, pbr, dividend_yield FROM per_pbr_daily "
            "WHERE date >= ? ORDER BY code, date",
            (since_val,),
        ):
            val_hist.setdefault(code, []).append((d, per, pbr, dy))

        # Bulk-load monthly revenue (computed YoY)
        rev_by_code: dict[str, list[tuple]] = {}
        for code, y, m_, rev in conn.execute(
            "SELECT code, year, month, revenue FROM revenue_monthly "
            "WHERE revenue IS NOT NULL ORDER BY code, year, month"
        ):
            rev_by_code.setdefault(code, []).append((y, m_, rev))

        # Bulk-load 投信 chips (近 35 日) — 給 ETF chips bonus 用
        since_chips = (today - timedelta(days=35)).isoformat()
        chips_by_code: dict[str, list[tuple]] = {}
        for code, d, fn, tn, dn in conn.execute(
            "SELECT code, date, foreign_net, trust_net, dealer_net "
            "FROM institutional_daily WHERE date >= ? ORDER BY code, date",
            (since_chips,),
        ):
            chips_by_code.setdefault(code, []).append((d, fn or 0, tn or 0, dn or 0))

        # Peer ranks — 一次算完，下面 loop 直接 lookup。
        # 走 stock_tags primary tag 優先（細到散熱/ABF載板等子產業），
        # tag 群組樣本不足或無 tag 才 fallback 到 FinMind industry。
        peer_group_map = _build_peer_group_map(conn)
        peer_ranks_all = _compute_peer_ranks_bulk(conn, peer_group_map)

        results: list[dict[str, Any]] = []
        for code in codes:
            m = meta.get(code, {})
            payload = _score_core_value_for_code(
                conn,
                code,
                industry=m.get("industry"),
                prices=prices_by_code.get(code, []),
                rev_rows=rev_by_code.get(code, []),
                val_hist=val_hist.get(code, []),
                chips_rows=chips_by_code.get(code, []),
                peer_ranks_single=peer_ranks_all.get(code),
            )
            if payload is None:
                continue
            last_close = prices_by_code.get(code, [])[-1][3]
            results.append(
                {
                    "code": code,
                    "name": m.get("name"),
                    "industry": m.get("industry"),
                    "market_cap_yi": m.get("market_cap_yi"),
                    "last_close": round(last_close, 2),
                    **payload,
                }
            )

        # ─── 同 Level 2 tag 同儕加分（2026-05 Hybrid Spec）───
        # 補既有 absolute scoring 缺的「ROE 8.1% vs 25% 都拿 +20」相對強度區分。
        # 兩個 bonus trigger（cap 20）：ROE 族群領先 / 品質-估值雙擊。
        # 2026-05-23：拆掉跨 Growth 的共用 helper，Core 有自己的 2-metric 版本，
        # 跟 _compute_peer_ranks_bulk 用同一份 stock_tags primary，PR 數值會對齊。
        peer_ranks_core = _compute_core_peer_ranks(conn, results)
        for r in results:
            cm = peer_ranks_core.get(r["code"]) or {}
            fund = (r.get("details") or {}).get("fundamental") or {}
            val = (r.get("details") or {}).get("valuation") or {}
            is_financial = fund.get("engine") == "financial"
            bonus, bonus_d, bonus_reasons = _score_core_peer_bonus(
                roe_pr=cm.get("roe_pr"),
                per_pr=cm.get("per_pr"),
                roe=fund.get("roe"),
                per=val.get("per"),
                is_financial=is_financial,
            )
            if bonus > 0:
                # 加進 total（與 chips_bonus 並存，全部加總後 cap 100）
                r["scores"]["peer_bonus"] = bonus
                r["scores"]["total"] = round(min(r["scores"]["total"] + bonus, 100), 1)
                if bonus_d:
                    bonus_d["peer_tag"] = cm.get("peer_tag")
                    bonus_d["peer_n"] = cm.get("peer_n")
                    r["details"]["peer_bonus"] = bonus_d
                if bonus_reasons:
                    r["reasons"]["peer_bonus"] = bonus_reasons

        results.sort(key=lambda r: r["scores"]["total"], reverse=True)
        _attach_peer_rank_in_tag(conn, results)

        # ─── 同 tag cap 防壟斷（核心版，2026-05 從 industry 切到 tag）───
        # 熱度定義：tag 內 (基本面 + 估值) 中位數 — 對齊核心策略
        # 「整個 sector 體質好 + 估值便宜 → 多買幾檔吃便宜」。
        # 動能版用 (技術 + 籌碼)，這裡用 (fund + val) 對齊 Core-Value 哲學。
        # 同時收 overflow：被 cap 擋下的高分股給「補榜面板」展示。
        DEFAULT_CAP = 2
        HOT_CAP = 4
        top, overflow, hot_tags = _apply_tag_cap(
            conn, results, limit,
            heat_score_keys=("fundamental", "valuation"),
            default_cap=DEFAULT_CAP, hot_cap=HOT_CAP,
            collect_overflow=True,
            overflow_max=10, overflow_per_group=4,
        )

        snapshot = conn.execute(
            "SELECT MAX(snapshot_date) FROM market_cap_snapshot"
        ).fetchone()[0]

        _apply_ocf_veto(conn, top)  # 現金品質 veto：severe 的 strong 降 watch
        _sort_picks_by_tag_tier(top)
        _sort_picks_by_tag_tier(overflow)
        _attach_tags(conn, top, overflow)
        return {
            "mode": "core",
            "snapshot_date": snapshot,
            "computed_at": _today().isoformat(),
            "limit": limit,
            "min_cap_yi": min_cap_yi,
            "weights": {"fundamental": 0.5, "valuation": 0.3, "technical": 0.2},
            "default_cap": DEFAULT_CAP,
            "hot_cap": HOT_CAP,
            # hot_industries 欄位 name 保留 backward-compat；內容已改為 tag
            "hot_industries": hot_tags,
            "rows": top,
            "overflow": overflow,
            "total_scored": len(results),
        }
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────────────
# 核心成長 (Core-Growth) picks：成長型權值股（半導體 / AI 伺服器 / IC 設計）
# 設計哲學：「不便宜，但獲利成長極強」的台積電、聯發科這種巨獸。
# 跟核心價值 (Core-Value) 的差異：
# - 不要求 PER / PBR 在歷史下半部，改用 PEG 校正估值（容忍 re-rating）
# - 強調毛利率擴張、OCF 品質、Capex 投資未來
# - 技術面是右側交易（順勢），不買破底
# 注意：FinMind income statement 對台股只回合併的 OperatingExpenses，
# 沒有拆出研發費用。原規格的「研發費用率前 50%」目前沒實作，30 分全部
# 給 Capex YoY > 0。日後若有 R&D 來源（TWSE XBRL）再分回 20+10。
# ──────────────────────────────────────────────────────────────────────


def _ytd_to_single_q(
    series: list[tuple[str, float]],
) -> list[tuple[str, float]]:
    """FinMind cash-flow 是 YTD 累計，需要差分回單季。
    series ASC by quarter_end；Q1 留原值，Q2/Q3/Q4 減同年前一季。
    若同年前一季缺資料就跳過該季（不能憑空算）。
    """
    indexed: dict[tuple[int, int], tuple[str, float]] = {}
    for qkey, val in series:
        try:
            year_s, month_s, _ = qkey.split("-")
            qnum = int(month_s) // 3  # 3→1, 6→2, 9→3, 12→4
            if qnum not in (1, 2, 3, 4):
                continue
            indexed[(int(year_s), qnum)] = (qkey, val)
        except (ValueError, AttributeError):
            continue
    out: list[tuple[str, float]] = []
    for (year, qnum), (qkey, val) in indexed.items():
        if qnum == 1:
            out.append((qkey, val))
        else:
            prev = indexed.get((year, qnum - 1))
            if prev:
                out.append((qkey, val - prev[1]))
    out.sort(key=lambda x: x[0])
    return out


def _yoy_change(
    series: list[tuple[str, float]], min_prev: float | None = None
) -> float | None:
    """series ASC by quarter_end。最新一季 vs 去年同季百分比 YoY。
    若 min_prev 給定，去年同季 |value| < min_prev 視為 None（避免分母太小爆炸）。
    回傳百分比（如 +12.3 代表 +12.3%）。
    """
    if len(series) < 5:
        return None
    latest_q, latest_v = series[-1]
    try:
        y, m, _ = latest_q.split("-")
        latest_qnum = int(m) // 3
        target_year = int(y) - 1
    except (ValueError, AttributeError):
        return None
    # 找去年同 qnum
    for qkey, val in reversed(series[:-1]):
        try:
            qy, qm, _ = qkey.split("-")
            if int(qy) == target_year and int(qm) // 3 == latest_qnum:
                if min_prev is not None and abs(val) < min_prev:
                    return None
                if val == 0:
                    return None
                return (latest_v - val) / abs(val) * 100
        except (ValueError, AttributeError):
            continue
    return None


def _gross_margin_series(
    by_q: dict[str, dict[str, float]],
) -> list[tuple[str, float]]:
    """從 by_q 取每季毛利率 = GrossProfit / Revenue * 100（單位 %）。
    Revenue / GrossProfit 都是單季值（income statement 是 single-Q）。"""
    out: list[tuple[str, float]] = []
    for q in sorted(by_q.keys()):
        bag = by_q[q]
        rev = bag.get("Revenue")
        gp = bag.get("GrossProfit")
        if rev and rev > 0 and gp is not None:
            out.append((q, gp / rev * 100))
    return out


def _peg_growth_rate(
    by_q: dict[str, dict[str, float]],
) -> tuple[float | None, str | None]:
    """PEG 分母估算（百分比）：
    1) EPS YoY 單季（最常用）— 前提去年同期 EPS > 0
    2) fallback：0.5 × Revenue YoY + 0.5 × OperatingIncome YoY（單季）
       **商業防呆**：走到 fallback 2 時若 OpInc YoY < 0（本業衰退、毛利被
       壓縮），即使 Revenue YoY +50% 拉高平均值也無意義 → 回傳 veto sentinel
       (`"veto_opinc_negative"`)，**且不再 fallback 3**。caller 看到此 source
       一律給 PEG 0 分（避開「降價搶單假成長」的代工廠）。
    3) fallback：TTM 淨利 YoY
    都沒值 → (None, None)。回傳 (rate_pct, source)。
    """
    # 1) EPS YoY single-Q
    eps_series = sorted(
        (q, v["EPS"]) for q, v in by_q.items() if "EPS" in v
    )
    if len(eps_series) >= 5:
        eps_yoy = _yoy_change(eps_series, min_prev=0.01)
        # 要去年同期 EPS > 0（_yoy_change 的分母用 |val| 抹去符號，這裡再 guard）
        latest_q = eps_series[-1][0]
        try:
            y, m, _ = latest_q.split("-")
            target = (int(y) - 1, int(m) // 3)
        except (ValueError, AttributeError):
            target = None
        prev_eps = None
        if target:
            for qkey, val in eps_series:
                qy, qm, _ = qkey.split("-")
                if (int(qy), int(qm) // 3) == target:
                    prev_eps = val
                    break
        if eps_yoy is not None and prev_eps is not None and prev_eps > 0:
            return eps_yoy, "eps_yoy"

    # 2) Revenue + OperatingIncome mixed — 商業防呆 veto 在此階段
    rev_series = sorted(
        (q, v["Revenue"]) for q, v in by_q.items() if "Revenue" in v
    )
    oi_series = sorted(
        (q, v["OperatingIncome"]) for q, v in by_q.items() if "OperatingIncome" in v
    )
    rev_yoy = _yoy_change(rev_series, min_prev=1) if rev_series else None
    oi_yoy = _yoy_change(oi_series, min_prev=1) if oi_series else None
    if rev_yoy is not None and oi_yoy is not None:
        if oi_yoy < 0:
            # 本業衰退 → veto，不再 fallback 3。回傳 0 + 標記 source，caller 給 0 分
            return 0.0, "veto_opinc_negative"
        return 0.5 * rev_yoy + 0.5 * oi_yoy, "rev_opinc_mix"

    # 3) TTM 淨利 YoY
    inc_series = sorted(
        (q, v.get("IncomeAfterTaxes", v.get("IncomeAfterTax")))
        for q, v in by_q.items()
        if v.get("IncomeAfterTaxes") is not None or v.get("IncomeAfterTax") is not None
    )
    inc_series = [(q, v) for q, v in inc_series if v is not None]
    if len(inc_series) >= 8:
        ttm_now = sum(v for _, v in inc_series[-4:])
        ttm_prev = sum(v for _, v in inc_series[-8:-4])
        if ttm_prev > 0:
            return (ttm_now - ttm_prev) / ttm_prev * 100, "ttm_income_yoy"

    return None, None


def _score_growth_fund(
    yoy_3m: float | None,
    yoy_12m: float | None,
    gm_now: float | None,
    gm_yoy: float | None,
    gm_yoy_prev_q_positive: bool,
    roe: float | None,
    ocf_ttm: float | None,
    ttm_income: float | None,
) -> tuple[int, dict[str, Any]]:
    """Growth 基本面（max 100）：強調三率擴張與本業現金流。
    營收動能 35 + 毛利率擴張 30 + ROE 20 + OCF 品質 15。
    gm_yoy_prev_q_positive: 前一季的 GM 是否也 YoY 擴張（連兩季）。
    """
    score = 0
    detail: dict[str, Any] = {}

    # 營收動能 35
    if yoy_3m is not None:
        detail["revenue_yoy_3m"] = round(yoy_3m, 1)
        if yoy_3m > 10:
            score += 20
    if yoy_3m is not None and yoy_12m is not None:
        detail["revenue_yoy_12m"] = round(yoy_12m, 1)
        if yoy_3m > yoy_12m:
            score += 15
            detail["revenue_accelerating"] = True

    # 毛利率擴張 30
    if gm_now is not None:
        detail["gross_margin"] = round(gm_now, 2)
    if gm_yoy is not None:
        detail["gross_margin_yoy_diff_pp"] = round(gm_yoy, 2)  # 百分點
        if gm_yoy > 0:
            score += 20
    if gm_yoy_prev_q_positive:
        detail["gm_two_q_expansion"] = True
        score += 10

    # ROE 20
    if roe is not None:
        detail["roe"] = round(roe, 1)
        if roe >= 15:
            score += 20

    # OCF 品質 15
    if ocf_ttm is not None and ttm_income is not None:
        detail["ocf_ttm_b"] = round(ocf_ttm / 1e9, 2)
        detail["ttm_income_b"] = round(ttm_income / 1e9, 2)
        if ocf_ttm > 0 and ocf_ttm > ttm_income:
            score += 15
            detail["ocf_gt_income"] = True

    return min(score, 100), detail


def _score_growth_valuation(
    per_now: float | None,
    growth_rate_pct: float | None,
    growth_rate_source: str | None,
    per_3y_mean: float | None,
    per_3y_sd: float | None,
    capex_ttm_yoy: float | None,
) -> tuple[int, dict[str, Any]]:
    """Growth 估值與成長（max 100）：PEG 40 + PE +1SD 30 + Capex TTM YoY 30。
    R&D 30 分目前合併到 Capex TTM YoY 30 — FinMind 無研發費用拆分，
    日後若補上 R&D 來源再拆回 20+10。

    PEG 安全網：
    - 數學防呆：growth_rate_pct ≤ 0（衰退期）→ 強制 0 分
    - 商業防呆：growth_rate_source 為 `"veto_opinc_negative"` → 強制 0 分
      （fallback 2 命中 OpInc YoY < 0，避免「降價搶單假成長」的代工廠）

    Capex 改成 TTM（近 4 季加總）YoY，避免「Q1 蓋廠 / Q2 沒花錢」這類塊狀
    現金流造成單季 YoY 過敏。
    """
    score = 0
    detail: dict[str, Any] = {
        "per": round(per_now, 2) if per_now is not None else None,
        "growth_rate_pct": round(growth_rate_pct, 1)
        if growth_rate_pct is not None
        else None,
        "growth_rate_source": growth_rate_source,
        "per_3y_mean": round(per_3y_mean, 2) if per_3y_mean is not None else None,
        "per_3y_sd": round(per_3y_sd, 2) if per_3y_sd is not None else None,
        "capex_ttm_yoy_pct": round(capex_ttm_yoy, 1) if capex_ttm_yoy is not None else None,
    }

    # PEG 40 — 三道防呆
    is_veto = growth_rate_source == "veto_opinc_negative"
    if is_veto:
        detail["peg_veto"] = "opinc_negative"
    if (
        per_now is not None
        and per_now > 0
        and growth_rate_pct is not None
        and growth_rate_pct > 0   # 數學防呆：≤ 0 不算 PEG（衰退期）
        and not is_veto           # 商業防呆：本業衰退一律 0 分
    ):
        # 超低基期防呆：盈虧邊緣的轉機股 EPS 0.05 → 2.00 會給 +3900% YoY，
        # 算出來 PEG ≈ 0 直接拿滿 40 分；但這不符合 Core-Growth 鎖定「穩定
        # 高成長巨獸」的哲學。Cap at 100% 把超大成長率夾住，PEG 不會失真。
        GROWTH_RATE_CAP = 100.0
        rate_capped = min(growth_rate_pct, GROWTH_RATE_CAP)
        if rate_capped < growth_rate_pct:
            detail["growth_rate_capped"] = True
        peg = per_now / rate_capped
        detail["peg"] = round(peg, 2)
        if peg < 1.0:
            score += 40
        elif peg < 1.5:
            score += 25

    # PE +1SD 30
    # 必須 per_now > 0 — 否則虧損股的負 PE 會永遠 ≤ ceiling 無腦拿 +30
    if (
        per_now is not None
        and per_now > 0
        and per_3y_mean is not None
        and per_3y_sd is not None
    ):
        ceiling = per_3y_mean + per_3y_sd
        detail["per_plus_1sd"] = round(ceiling, 2)
        if per_now <= ceiling:
            score += 30

    # Capex TTM YoY 30
    if capex_ttm_yoy is not None and capex_ttm_yoy > 0:
        score += 30

    return min(score, 100), detail


def _score_growth_tech(
    last_close: float,
    closes: list[float],
    highs: list[float],
    momentum_4w: float | None,
    momentum_top25_threshold: float | None,
    chips_2w_net: int | None = None,
) -> tuple[int, dict[str, Any]]:
    """Growth 技術面（max 100）：右側交易濾網。
    多頭排列 40 + 動能 4w 居 universe 前 25% 30 + 距 12M 高 < 15% 30。

    Divergence bonus (+20)：當「健康回檔 + 季線承接 + 主力承接」三條件同時
    成立時，給技術面 bonus（總分仍 cap 100）。三條件：
    - 距 12M 高 落在 [15%, 25%)（明顯回檔但沒崩）
    - 收盤 在 MA60 ±3%（季線支撐／壓力區內）
    - 外資+投信近 2 週（10 個交易日）合計 net buy > 0（主力承接而非散戶接刀）

    語意：「散戶恐慌殺盤、大戶低檔承接」的標準右側洗盤結束點。
    """
    score = 0
    detail: dict[str, Any] = {}
    ma60: float | None = None
    high_gap: float | None = None

    # 多頭排列 40：close > MA20 AND MA20 > MA60
    if len(closes) >= 60:
        ma20 = sum(closes[-20:]) / 20
        ma60 = sum(closes[-60:]) / 60
        detail["ma20"] = round(ma20, 2)
        detail["ma60"] = round(ma60, 2)
        if last_close > ma20 and ma20 > ma60:
            score += 40
            detail["bullish_stack"] = True

    # 動能 4w 前 25%（universe 內）30
    if momentum_4w is not None:
        detail["momentum_4w_pct"] = round(momentum_4w, 1)
        if (
            momentum_top25_threshold is not None
            and momentum_4w >= momentum_top25_threshold
        ):
            score += 30
            detail["momentum_top25"] = True

    # 距 12M 高 < 15% 30
    if len(highs) >= 252:
        high_gap = (max(highs[-252:]) - last_close) / last_close * 100
        detail["high_gap_pct"] = round(high_gap, 1)
        if high_gap < 15:
            score += 30

    # Divergence bonus +20（cap 100）
    if (
        high_gap is not None
        and 15 <= high_gap < 25
        and ma60 is not None
        and abs(last_close - ma60) / ma60 < 0.03
        and chips_2w_net is not None
        and chips_2w_net > 0
    ):
        score += 20
        detail["divergence_bonus"] = True
        detail["chips_2w_net"] = chips_2w_net

    return min(score, 100), detail


# Chips veto / divergence 用的小匯總
def _growth_chips_summary(
    chips_rows: list[tuple],   # ASC: [(date, foreign_net, trust_net, dealer_net), ...]
    shares: int | None,
) -> dict[str, Any]:
    """從原始 institutional_daily rows 算 growth 用得到的籌碼 summary。
    foreign_net / trust_net 單位為「張」（lots）。shares 是流通在外股數（股）。

    回傳：
    - foreign_streak: int  連續淨買賣日數（+ 連買 / − 連賣）
    - foreign_4w / trust_4w / foreign_2w / trust_2w: int  累計張數
    - foreign_4w_pct: float | None  4 週外資淨買賣 / 流通張數 × 100（%）
    - chips_2w_net: int  外資 2w + 投信 2w（divergence bonus 用）
    """
    summary: dict[str, Any] = {
        "foreign_streak": 0,
        "foreign_4w": 0,
        "trust_4w": 0,
        "foreign_2w": 0,
        "trust_2w": 0,
        "foreign_4w_pct": None,
        "chips_2w_net": 0,
    }
    if not chips_rows:
        return summary
    # ASC → 最後 20 筆 = 最近 4 週、最後 10 筆 = 最近 2 週
    last4w = chips_rows[-20:]
    last2w = chips_rows[-10:]
    foreign_4w = sum((r[1] or 0) for r in last4w)
    trust_4w = sum((r[2] or 0) for r in last4w)
    foreign_2w = sum((r[1] or 0) for r in last2w)
    trust_2w = sum((r[2] or 0) for r in last2w)
    summary["foreign_4w"] = foreign_4w
    summary["trust_4w"] = trust_4w
    summary["foreign_2w"] = foreign_2w
    summary["trust_2w"] = trust_2w
    summary["chips_2w_net"] = foreign_2w + trust_2w
    if shares and shares > 0:
        summary["foreign_4w_pct"] = foreign_4w / (shares / 1000) * 100
    streak = 0
    for r in reversed(chips_rows):
        v = r[1] or 0
        if v == 0:
            break
        if v > 0:
            if streak >= 0:
                streak += 1
            else:
                break
        else:
            if streak <= 0:
                streak -= 1
            else:
                break
    summary["foreign_streak"] = streak
    return summary


def _growth_veto_cap(
    chips_summary: dict[str, Any] | None,
    last_close: float,
    ma60: float | None,
) -> str | None:
    """籌碼一票否決：外資連賣 ≥ 5 日 且 4 週外資累計淨賣 < -0.5% 流通量
    → 強度上限 watch；若同時跌破 MA60 → 直接降為 ref。
    其他情況回 None（不限制）。"""
    if not chips_summary:
        return None
    streak = chips_summary.get("foreign_streak")
    pct = chips_summary.get("foreign_4w_pct")
    if streak is None or pct is None:
        return None
    if streak <= -5 and pct < -0.5:
        if ma60 is not None and last_close < ma60:
            return "ref"
        return "watch"
    return None


_TAG_RANK = {"strong": 2, "watch": 1, "ref": 0}


def _tag_apply_cap(tag: str, cap: str | None) -> str:
    """若 cap 給定且嚴於 tag → 降為 cap；否則回 tag。"""
    if cap is None:
        return tag
    return cap if _TAG_RANK[cap] < _TAG_RANK[tag] else tag


def _build_growth_reasons(fund: dict, val: dict, tech: dict) -> dict[str, list[str]]:
    f: list[str] = []
    v: list[str] = []
    t: list[str] = []

    if (r := fund.get("revenue_yoy_3m")) is not None and r > 10:
        f.append(f"營收 3M YoY +{r:.1f}%")
    if fund.get("revenue_accelerating"):
        f.append("近 3M 動能 > 近 12M（加速）")
    gd = fund.get("gross_margin_yoy_diff_pp")
    if gd is not None and gd > 0:
        f.append(f"毛利率 YoY +{gd:.1f}pp")
    if fund.get("gm_two_q_expansion"):
        f.append("連續兩季毛利擴張")
    if (roe := fund.get("roe")) is not None and roe >= 15:
        f.append(f"ROE {roe:.1f}%")
    if fund.get("ocf_gt_income"):
        f.append("OCF 大於淨利（賺真錢）")

    peg = val.get("peg")
    if peg is not None:
        capped_note = "・成長率已 cap @100%（防低基期失真）" if val.get("growth_rate_capped") else ""
        if peg < 1.0:
            v.append(f"PEG {peg:.2f}（極度低估）{capped_note}")
        elif peg < 1.5:
            v.append(f"PEG {peg:.2f}（合理）{capped_note}")
    if val.get("peg_veto") == "opinc_negative":
        v.append("⚠️ PEG 0 分（fallback 2 OpInc YoY < 0：本業衰退）")
    per = val.get("per")
    ceiling = val.get("per_plus_1sd")
    if per is not None and ceiling is not None and per <= ceiling:
        v.append(f"PER {per:.1f}（≤ 3 年均 +1SD = {ceiling:.1f}）")
    cy = val.get("capex_ttm_yoy_pct")
    if cy is not None and cy > 0:
        v.append(f"近 4 季 Capex YoY +{cy:.1f}%")

    if tech.get("bullish_stack"):
        t.append("多頭排列（收 > MA20 > MA60）")
    if tech.get("momentum_top25"):
        m = tech.get("momentum_4w_pct")
        t.append(f"4 週動能居前 25%（+{m:.1f}%）" if m is not None else "4 週動能居前 25%")
    hg = tech.get("high_gap_pct")
    if hg is not None and hg < 15:
        t.append(f"距 12M 高 {hg:.1f}%（抗跌）")
    if tech.get("divergence_bonus"):
        chips = tech.get("chips_2w_net", 0)
        t.append(f"📈 Bonus +20：健康回檔 + 季線承接 + 主力 2 週承接（外資+投信 +{chips:,} 張）")

    return {"fundamental": f, "valuation": v, "technical": t}


def _gm_yoy_diff(
    gm_series: list[tuple[str, float]], offset_from_end: int = 0
) -> float | None:
    """gm_series ASC。回傳 series[-1 - offset] vs 同 q y-1 的毛利率差（百分點）。
    offset=0 → 最新季；offset=1 → 上一季。"""
    if len(gm_series) < 5 + offset_from_end:
        return None
    idx = len(gm_series) - 1 - offset_from_end
    if idx < 0:
        return None
    q, v = gm_series[idx]
    try:
        y, m, _ = q.split("-")
        target = (int(y) - 1, int(m) // 3)
    except (ValueError, AttributeError):
        return None
    for qkey, val in gm_series[:idx]:
        qy, qm, _ = qkey.split("-")
        if (int(qy), int(qm) // 3) == target:
            return v - val
    return None


def _score_growth_for_code(
    conn,
    code: str,
    industry: str | None,
    by_q: dict[str, dict[str, float]],
    rev_rows: list[tuple[int, int, float]],
    prices: list[tuple],
    pers_3y: list[float],
    per_now: float | None,
    momentum_4w: float | None,
    momentum_top25_threshold: float | None,
    chips_summary: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """共用：把已 pre-load 的資料算出 Core-Growth payload。
    回傳 {scores, tag, details, reasons}；caller 補 `in_universe`。
    `chips_summary` 為 `_growth_chips_summary` 的輸出：用來算 veto + divergence
    bonus。None 表示沒籌碼資料（保守）— veto 不啟動、divergence bonus 不啟動。
    """
    if len(prices) < 60:
        return None
    closes = [p[3] for p in prices]
    highs = [p[1] for p in prices]
    last_close = closes[-1]

    # Revenue YoY 3M / 12M
    yoy_3m: float | None = None
    yoy_12m: float | None = None
    if len(rev_rows) >= 15:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        yoys3 = [
            (r - rev_map[(y - 1, m_)]) / rev_map[(y - 1, m_)] * 100
            for y, m_, r in rev_rows[-3:]
            if rev_map.get((y - 1, m_)) and rev_map[(y - 1, m_)] > 0
        ]
        if yoys3:
            yoy_3m = sum(yoys3) / len(yoys3)
    if len(rev_rows) >= 24:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        yoys12 = [
            (r - rev_map[(y - 1, m_)]) / rev_map[(y - 1, m_)] * 100
            for y, m_, r in rev_rows[-12:]
            if rev_map.get((y - 1, m_)) and rev_map[(y - 1, m_)] > 0
        ]
        if yoys12:
            yoy_12m = sum(yoys12) / len(yoys12)

    # 毛利率
    gm_series = _gross_margin_series(by_q)
    gm_now = gm_series[-1][1] if gm_series else None
    gm_yoy = _gm_yoy_diff(gm_series, offset_from_end=0)
    gm_yoy_prev = _gm_yoy_diff(gm_series, offset_from_end=1)
    gm_yoy_prev_q_positive = gm_yoy_prev is not None and gm_yoy_prev > 0

    # ROE via _financial_health（跟 core 一致，內部 TTM 淨利 / 同期 equity 已對齊）
    health = _financial_health(conn, code, industry)
    roe = health["roe"] if health else None

    # OCF TTM / TTM 淨利：兩者單季序列分別差分，**對齊到最新共同季**再各取 4
    # 季 — 否則財報季 OCF 跟 IncomeAfterTaxes 入庫時間差會造成 TTM 視窗錯位。
    ocf_series_ytd = sorted(
        (q, v["CashFlowsFromOperatingActivities"])
        for q, v in by_q.items()
        if "CashFlowsFromOperatingActivities" in v
    )
    ocf_single = _ytd_to_single_q(ocf_series_ytd)
    inc_single_all = sorted(
        (q, v.get("IncomeAfterTaxes", v.get("IncomeAfterTax")))
        for q, v in by_q.items()
        if v.get("IncomeAfterTaxes") is not None or v.get("IncomeAfterTax") is not None
    )
    inc_single = [(q, v) for q, v in inc_single_all if v is not None]

    ocf_ttm: float | None = None
    ttm_income_aligned: float | None = None
    ocf_qs = {q for q, _ in ocf_single}
    inc_qs = {q for q, _ in inc_single}
    common = ocf_qs & inc_qs
    if common:
        latest_common = max(common)
        ocf_window = [v for q, v in ocf_single if q <= latest_common][-4:]
        inc_window = [v for q, v in inc_single if q <= latest_common][-4:]
        if len(ocf_window) == 4 and len(inc_window) == 4:
            ocf_ttm = sum(ocf_window)
            ttm_income_aligned = sum(inc_window)

    # PEG 分母
    growth_rate, growth_src = _peg_growth_rate(by_q)

    # PE 3y mean / SD
    per_mean = per_sd = None
    if len(pers_3y) >= 200:
        per_mean = sum(pers_3y) / len(pers_3y)
        var = sum((x - per_mean) ** 2 for x in pers_3y) / len(pers_3y)
        per_sd = var ** 0.5

    # Capex TTM YoY：YTD → 單季 → **只取真正的現金流出（v < 0）轉正值，正值（淨
    # 處分廠房 / 設備）視為 0 不列入投資計算** — 否則衰退靠賣資產求生的公司會
    # 在 abs() 後看起來 Capex 暴增、虛拿 30 分。改完之後「正值期 = 該季沒在投資」。
    # 科技廠 Capex 是「塊狀」現金流（Q1 蓋廠 100 億、Q2-Q4 只買設備幾億），
    # 用 TTM（近 4 季加總）vs 上一個 4 季 TTM 平滑掉時間差雜訊。
    capex_series_ytd = sorted(
        (q, v["PropertyAndPlantAndEquipment"])
        for q, v in by_q.items()
        if "PropertyAndPlantAndEquipment" in v
    )
    capex_single = _ytd_to_single_q(capex_series_ytd)
    capex_outflow_only = [abs(v) if v < 0 else 0 for _, v in capex_single]
    capex_ttm_yoy: float | None = None
    if len(capex_outflow_only) >= 8:
        ttm_now = sum(capex_outflow_only[-4:])
        ttm_prev = sum(capex_outflow_only[-8:-4])
        if ttm_prev > 0:
            capex_ttm_yoy = (ttm_now / ttm_prev - 1) * 100

    # MA60（給 veto 判斷 + tech 用）
    ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else None

    fund_score, fund_d = _score_growth_fund(
        yoy_3m, yoy_12m, gm_now, gm_yoy, gm_yoy_prev_q_positive,
        roe, ocf_ttm, ttm_income_aligned,
    )
    val_score, val_d = _score_growth_valuation(
        per_now, growth_rate, growth_src, per_mean, per_sd, capex_ttm_yoy,
    )
    chips_2w_net = chips_summary.get("chips_2w_net") if chips_summary else None
    tech_score, tech_d = _score_growth_tech(
        last_close, closes, highs, momentum_4w, momentum_top25_threshold,
        chips_2w_net=chips_2w_net,
    )
    total_score = round(
        0.4 * fund_score + 0.4 * val_score + 0.2 * tech_score, 1
    )
    base_tag = _strength_tag(
        int(total_score),
        {"fund": fund_score, "val": val_score, "tech": tech_score},
        strong_total=75,
        strong_dim=60,
        watch_total=60,
    )

    # 籌碼一票否決 veto：覆寫 tag 上限
    # 籌碼中性模式下不能讓 veto 靜默失效（沒資料 → streak=0 → 永不觸發），
    # 明確傳 None 表示「這個 regime 不做籌碼否決」，回測報告才講得清楚。
    veto_cap = _growth_veto_cap(
        None if _chips_neutral() else chips_summary, last_close, ma60
    )
    tag = _tag_apply_cap(base_tag, veto_cap)

    reasons = _build_growth_reasons(fund_d, val_d, tech_d)
    if veto_cap is not None and chips_summary:
        # 把 veto 訊息 prepend 到 tech reasons 開頭（保持 response shape 不變）
        streak = chips_summary.get("foreign_streak", 0)
        pct = chips_summary.get("foreign_4w_pct")
        pct_str = f"{pct:.2f}%" if pct is not None else "—"
        warn = (
            f"⚠️ 外資連賣 {abs(streak)} 日 + 4 週淨賣 {pct_str}（"
            f"強度上限 {veto_cap}"
            + ("、跌破 MA60" if veto_cap == "ref" else "")
            + "）"
        )
        reasons["technical"].insert(0, warn)
        # 也保留在 details 給除錯用
        tech_d["veto_cap"] = veto_cap
        tech_d["veto_foreign_streak"] = streak
        tech_d["veto_foreign_4w_pct"] = round(pct, 2) if pct is not None else None

    return {
        "scores": {
            "fundamental": fund_score,
            "valuation": val_score,
            "technical": tech_score,
            "total": total_score,
        },
        "tag": tag,
        "tag_base": base_tag,  # veto 前的原始 tag，供前端對照
        "details": {
            "fundamental": fund_d,
            "valuation": val_d,
            "technical": tech_d,
        },
        "reasons": reasons,
    }


def _compute_momentum_top25_threshold(conn, min_cap_yi: float = 500) -> float | None:
    """跑一次 universe 4 週 momentum，取 75th percentile 當門檻。
    給 score_stock / watchlist_dashboard 共用，避免每次 score_stock 都重算。
    """
    from datetime import date as _date, timedelta as _td
    today = _today()
    threshold = int(min_cap_yi * 100_000_000)
    since = (today - _td(days=60)).isoformat()
    codes_rows = conn.execute(
        """
        SELECT m.stock_id FROM market_cap_snapshot m
        LEFT JOIN stock_universe u ON u.stock_id = m.stock_id
        WHERE m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
          AND m.market_cap >= ?
          AND COALESCE(u.category, 'common') = 'common'
        """,
        (threshold,),
    ).fetchall()
    codes = {r[0] for r in codes_rows}
    if not codes:
        return None
    prices_by_code: dict[str, list[float]] = {}
    for code, _, close in conn.execute(
        "SELECT code, date, close FROM price_daily "
        "WHERE date >= ? AND close IS NOT NULL ORDER BY code, date",
        (since,),
    ):
        if code in codes:
            prices_by_code.setdefault(code, []).append(close)
    moms = []
    for closes in prices_by_code.values():
        if len(closes) >= 22 and closes[-21] > 0:
            moms.append((closes[-1] / closes[-21] - 1) * 100)
    if not moms:
        return None
    moms.sort()
    idx = int(len(moms) * 0.75)
    return moms[idx] if idx < len(moms) else moms[-1]


def _compute_core_peer_ranks(
    conn,
    results: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """為每檔 Core-Value result 計算「同 Level 2 primary tag 內」的 ROE / PER PR。

    Core-Value 哲學「品質 + 估值雙擊」只需要兩個指標：
      - roe (高 = 好)
      - per (低 = 便宜，PR 低反而好；過濾 > 0 才入樣本，避免虧損股負 PE 污染)

    與 `_compute_growth_peer_ranks` 平行設計（同 SQL pattern、同 PEER_MIN_N
    fallback 規則、同 _percentile 計算法），但只算 Core 用到的 2 個指標，
    不浪費 sort + percentile 在用不到的 yoy_3m / gm 上。

    2026-05-23 從 Growth helper 拆出來：原本 Core call _compute_growth_peer_ranks
    取 roe_pr + per_pr，4 算 2 用浪費 50%，且 cross-domain coupling
    （Growth 未來改 helper 會默默影響 Core）。

    Returns {code: {roe_pr, per_pr, peer_tag, peer_n}}.
    """
    code_to_tag: dict[str, str] = dict(
        conn.execute(
            "SELECT code, tag FROM stock_tags WHERE is_primary = 1"
        ).fetchall()
    )

    by_tag: dict[str, dict[str, list[float]]] = {}
    code_metrics: dict[str, dict[str, Any]] = {}
    for r in results:
        code = r.get("code") or ""
        tag = code_to_tag.get(code)
        if not tag:
            continue
        fund = (r.get("details") or {}).get("fundamental") or {}
        val = (r.get("details") or {}).get("valuation") or {}
        roe = fund.get("roe")
        per = val.get("per")

        code_metrics[code] = {
            "tag": tag,
            "roe": roe,
            "per": per if (per is not None and per > 0) else None,
        }

        slot = by_tag.setdefault(tag, {"roe": [], "per": []})
        if roe is not None:
            slot["roe"].append(roe)
        if per is not None and per > 0:
            slot["per"].append(per)

    sorted_by_tag: dict[str, dict[str, list[float]]] = {
        tag: {k: sorted(v) for k, v in metrics.items()}
        for tag, metrics in by_tag.items()
    }

    out: dict[str, dict[str, Any]] = {}
    for code, cm in code_metrics.items():
        tag: str = cm["tag"]
        sorted_metrics = sorted_by_tag.get(tag) or {}

        def _pr(metric_key: str, value: float | None) -> float | None:
            if value is None:
                return None
            sample = sorted_metrics.get(metric_key) or []
            if len(sample) < PEER_MIN_N:
                return None
            return _percentile(value, sample)

        out[code] = {
            "roe_pr": _pr("roe", cm["roe"]),
            "per_pr": _pr("per", cm["per"]),
            "peer_tag": tag,
            # peer_n 拿 roe 樣本數當代表（per 因 > 0 filter 可能略少）
            "peer_n": len(by_tag.get(tag, {}).get("roe", [])),
        }
    return out


def _compute_growth_peer_ranks(
    conn,
    results: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """為每檔 Core-Growth result 計算「同 Level 2 primary tag 內」的成長指標 PR。

    撈 4 個指標 → PR (0–1, 1=最高):
      - revenue_yoy_3m  (高 = 好)
      - gross_margin   (高 = 好)
      - roe            (高 = 好)
      - per            (低 = 便宜, **PR 低反而是好**)

    這 4 個指標對齊 Growth 4-factor model（營收加速 + 品質 + ROE + 估值便宜），
    刻意不通用化。Core-Value 有自己的 helper `_compute_core_peer_ranks`
    （2026-05-23 拆出），不要再 cross-domain 共用此函數。

    防呆：
      - PR 取得自 `_percentile`；需該 tag 內 ≥ 5 個樣本帶該 metric
      - 沒 primary tag 的個股不計（回空 dict）
      - PER 過濾 > 0 才入樣本（虧損股負 PER 不算「便宜」）

    Returns {code: {yoy_3m_pr, gm_pr, roe_pr, per_pr, peer_tag, peer_n}}.
    """
    code_to_tag: dict[str, str] = dict(
        conn.execute(
            "SELECT code, tag FROM stock_tags WHERE is_primary = 1"
        ).fetchall()
    )

    # 收集每個 tag 的各 metric 樣本
    by_tag: dict[str, dict[str, list[float]]] = {}
    code_metrics: dict[str, dict[str, float | None]] = {}
    for r in results:
        code = r.get("code") or ""
        tag = code_to_tag.get(code)
        if not tag:
            continue
        fund = (r.get("details") or {}).get("fundamental") or {}
        val = (r.get("details") or {}).get("valuation") or {}
        yoy_3m = fund.get("revenue_yoy_3m")
        gm = fund.get("gross_margin")
        roe = fund.get("roe")
        per = val.get("per")

        code_metrics[code] = {
            "tag": tag,
            "yoy_3m": yoy_3m,
            "gm": gm,
            "roe": roe,
            "per": per if (per is not None and per > 0) else None,
        }

        slot = by_tag.setdefault(tag, {"yoy_3m": [], "gm": [], "roe": [], "per": []})
        if yoy_3m is not None:
            slot["yoy_3m"].append(yoy_3m)
        if gm is not None:
            slot["gm"].append(gm)
        if roe is not None:
            slot["roe"].append(roe)
        if per is not None and per > 0:
            slot["per"].append(per)

    # 預排好同 tag 各 metric sorted lists（複用給多個 stock 算 PR）
    sorted_by_tag: dict[str, dict[str, list[float]]] = {
        tag: {k: sorted(v) for k, v in metrics.items()}
        for tag, metrics in by_tag.items()
    }

    out: dict[str, dict[str, Any]] = {}
    for code, cm in code_metrics.items():
        tag: str = cm["tag"]  # type: ignore
        sorted_metrics = sorted_by_tag.get(tag) or {}

        def _pr(metric_key: str, value: float | None) -> float | None:
            if value is None:
                return None
            sample = sorted_metrics.get(metric_key) or []
            if len(sample) < PEER_MIN_N:
                return None
            return _percentile(value, sample)

        out[code] = {
            "yoy_3m_pr": _pr("yoy_3m", cm["yoy_3m"]),
            "gm_pr": _pr("gm", cm["gm"]),
            "roe_pr": _pr("roe", cm["roe"]),
            "per_pr": _pr("per", cm["per"]),
            "peer_tag": tag,
            "peer_n": len(by_tag.get(tag, {}).get("yoy_3m", [])),
        }
    return out


def _score_growth_peer_bonus(
    yoy_3m_pr: float | None,
    gm_pr: float | None,
    roe_pr: float | None,
    per_pr: float | None,
    gm_yoy: float | None,
    gm_now: float | None,
    roe: float | None,
    per: float | None,
) -> tuple[int, dict[str, Any], list[str]]:
    """Core-Growth 同 tag 同儕加分 (cap 20)。Returns (bonus, detail, reasons).

    觸發條件（含「絕對閥值」防呆，避免「最不爛的爛」拿到 PR 高分）:
      族群動能王     YoY PR > 0.80                                    → +10
      毛利率擴張領先 GM PR > 0.75 + GM YoY > 0 + 絕對 GM ≥ 5%        →  +5
      ROE 領先      ROE PR > 0.80 + 絕對 ROE ≥ 5%                    →  +5
      估值錯置      YoY PR > 0.75 + PER PR < 0.50 + PER > 0           → +10

    Cap 20 — 最多兩個 bonus 同時觸發；估值錯置 + 動能王是最常見組合。
    """
    bonus = 0
    detail: dict[str, Any] = {}
    reasons: list[str] = []

    if yoy_3m_pr is not None and yoy_3m_pr > 0.80:
        bonus += 10
        detail["momentum_king"] = True
        detail["yoy_3m_pr"] = round(yoy_3m_pr, 2)
        reasons.append(f"族群動能王（3M YoY 族群前 {round((1 - yoy_3m_pr) * 100)}%）+10")

    if (
        gm_pr is not None and gm_pr > 0.75
        and gm_yoy is not None and gm_yoy > 0
        and gm_now is not None and gm_now >= 5
    ):
        bonus += 5
        detail["margin_leader"] = True
        detail["gm_pr"] = round(gm_pr, 2)
        reasons.append(
            f"毛利率族群領先 + 季增（GM {gm_now:.1f}%, 族群前 {round((1 - gm_pr) * 100)}%）+5"
        )

    if (
        roe_pr is not None and roe_pr > 0.80
        and roe is not None and roe >= 5
    ):
        bonus += 5
        detail["roe_leader"] = True
        detail["roe_pr"] = round(roe_pr, 2)
        reasons.append(
            f"ROE 族群領先（{roe:.1f}%，族群前 {round((1 - roe_pr) * 100)}%）+5"
        )

    if (
        yoy_3m_pr is not None and yoy_3m_pr > 0.75
        and per_pr is not None and per_pr < 0.50
        and per is not None and per > 0
    ):
        bonus += 10
        detail["valuation_anomaly"] = True
        detail["per_pr"] = round(per_pr, 2)
        reasons.append(
            f"估值錯置（成長前 {round((1 - yoy_3m_pr) * 100)}%、PE 族群下 "
            f"{round(per_pr * 100)}%，戴維斯雙擊潛力）+10"
        )

    return min(bonus, 20), detail, reasons


def weekly_growth_picks(
    t: Thresholds, limit: int = 15, min_cap_yi: float = 500
) -> dict[str, Any]:
    """成長型權值股 picks — 半導體 / AI 伺服器 / IC 設計這類「不便宜但獲利極強」。
    universe：market_cap >= min_cap_yi 億 且 category='common'。
    """
    conn = connect()
    try:
        threshold = int(min_cap_yi * 100_000_000)
        codes_with_meta = conn.execute(
            """
            SELECT m.stock_id, COALESCE(u.stock_name, m.stock_id), u.industry,
                   m.market_cap
            FROM market_cap_snapshot m
            LEFT JOIN stock_universe u ON u.stock_id = m.stock_id
            WHERE m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
              AND m.market_cap >= ?
              AND COALESCE(u.category, 'common') = 'common'
            ORDER BY m.market_cap DESC
            """,
            (threshold,),
        ).fetchall()
        if not codes_with_meta:
            return {"snapshot_date": None, "rows": [], "total": 0}
        meta = {
            c[0]: {
                "name": c[1],
                "industry": c[2],
                "market_cap_yi": round(c[3] / 1e8, 0) if c[3] else None,
            }
            for c in codes_with_meta
        }
        codes = [c[0] for c in codes_with_meta]

        today = _today()

        # ── Prices (14M) for tech ──
        since_price = (today - timedelta(days=420)).isoformat()
        prices_by_code: dict[str, list[tuple]] = {}
        for code, d, h, l, c, v in conn.execute(
            "SELECT code, date, high, low, close, volume FROM price_daily "
            "WHERE date >= ? AND close IS NOT NULL ORDER BY code, date",
            (since_price,),
        ):
            prices_by_code.setdefault(code, []).append((d, h, l, c, v))

        # ── PER history 3y for +1SD test ──
        # 注意：SQL 不能再加 `AND per > 0` 過濾 — 若公司最近一季轉虧為負 PER，
        # 整列被濾掉會讓 per_latest 卡在「最後一次是正數」的舊日期（資料滯後）。
        # 改在 Python 拆：per_hist 只收正值（用來算歷史均 + SD），per_latest
        # 永遠用最新值（即使是負或 None）— PEG 與 +1SD 區段內部已 guard `> 0`。
        since_per = (today - timedelta(days=1100)).isoformat()
        per_hist: dict[str, list[float]] = {}
        per_latest: dict[str, float | None] = {}
        for code, d, per in conn.execute(
            "SELECT code, date, per FROM per_pbr_daily "
            "WHERE date >= ? AND per IS NOT NULL ORDER BY code, date",
            (since_per,),
        ):
            if per > 0:
                per_hist.setdefault(code, []).append(per)
            per_latest[code] = per  # 永遠 last write wins，可能是負值

        # ── Monthly revenue (24m) for 3M / 12M YoY ──
        rev_by_code: dict[str, list[tuple]] = {}
        for code, y, m_, rev in conn.execute(
            "SELECT code, year, month, revenue FROM revenue_monthly "
            "WHERE revenue IS NOT NULL ORDER BY code, year, month"
        ):
            rev_by_code.setdefault(code, []).append((y, m_, rev))

        # ── Quarterly metrics in one bulk pull ──
        growth_metrics = (
            "Revenue",
            "GrossProfit",
            "OperatingIncome",
            "EPS",
            "IncomeAfterTaxes",
            "IncomeAfterTax",  # 金融股 fallback
            "CashFlowsFromOperatingActivities",
            "PropertyAndPlantAndEquipment",
            "TotalAssets",
            "Equity",
            "Liabilities",
        )
        since_fin = (today - timedelta(days=4 * 365 + 30)).isoformat()
        fin_by_code: dict[str, dict[str, dict[str, float]]] = {}
        for code, q, m_, val in conn.execute(
            f"SELECT code, quarter_end, metric, value FROM financials_effective "
            f"WHERE quarter_end >= ? AND metric IN ({','.join('?' * len(growth_metrics))}) "
            f"ORDER BY code, quarter_end",
            (since_fin, *growth_metrics),
        ):
            fin_by_code.setdefault(code, {}).setdefault(q, {})[m_] = val

        # ── Pre-compute 4w momentum for every code → percentile threshold ──
        momentum_map: dict[str, float] = {}
        for code in codes:
            prices = prices_by_code.get(code, [])
            if len(prices) < 22:
                continue
            closes = [p[3] for p in prices]
            if closes[-21] > 0:
                momentum_map[code] = (closes[-1] / closes[-21] - 1) * 100
        if momentum_map:
            sorted_mom = sorted(momentum_map.values())
            idx = int(len(sorted_mom) * 0.75)
            momentum_top25_threshold = sorted_mom[idx] if idx < len(sorted_mom) else None
        else:
            momentum_top25_threshold = None

        # ── Chips (近 35 日 institutional_daily) — veto + divergence bonus 用 ──
        since_chips = (today - timedelta(days=35)).isoformat()
        chips_by_code: dict[str, list[tuple]] = {}
        for code, d, fn, tn, dn in conn.execute(
            "SELECT code, date, foreign_net, trust_net, dealer_net "
            "FROM institutional_daily WHERE date >= ? ORDER BY code, date",
            (since_chips,),
        ):
            chips_by_code.setdefault(code, []).append(
                (d, fn or 0, tn or 0, dn or 0)
            )
        # 流通股數（給 4w 賣超 % 用）
        shares_by_code: dict[str, int] = {}
        for code, shares in conn.execute(
            "SELECT stock_id, shares FROM shares_outstanding WHERE shares > 0"
        ):
            shares_by_code[code] = shares

        results: list[dict[str, Any]] = []
        for code in codes:
            prices = prices_by_code.get(code, [])
            mrow = meta.get(code, {})
            chips_summary = _growth_chips_summary(
                chips_by_code.get(code, []), shares_by_code.get(code)
            )
            payload = _score_growth_for_code(
                conn,
                code,
                mrow.get("industry"),
                fin_by_code.get(code, {}),
                rev_by_code.get(code, []),
                prices,
                per_hist.get(code, []),
                per_latest.get(code),
                momentum_map.get(code),
                momentum_top25_threshold,
                chips_summary=chips_summary,
            )
            if payload is None:
                continue
            last_close = prices[-1][3]
            results.append(
                {
                    "code": code,
                    "name": mrow.get("name"),
                    "industry": mrow.get("industry"),
                    "market_cap_yi": mrow.get("market_cap_yi"),
                    "last_close": round(last_close, 2),
                    **payload,
                }
            )

        # ─── 同 Level 2 tag 同儕加分（2026-05 Hybrid Spec）───
        # 抓四種同儕 leader pattern 加 bonus（cap 20）：族群動能王 / 毛利率擴張
        # 領先 / ROE 領先 / 估值錯置（成長 vs PER 反差）。每個 bonus 都帶絕對
        # 閥值防呆，避免「最不爛的爛」（族群全衰退 -10%，最不爛的 -3% 拿 PR
        # 90）這類陷阱。
        # 加分前 total 已是 0.4F + 0.4V + 0.2T 加權，bonus 直接相加並 cap 100。
        peer_ranks_growth = _compute_growth_peer_ranks(conn, results)
        for r in results:
            cm = peer_ranks_growth.get(r["code"]) or {}
            fund = (r.get("details") or {}).get("fundamental") or {}
            val = (r.get("details") or {}).get("valuation") or {}
            bonus, bonus_d, bonus_reasons = _score_growth_peer_bonus(
                yoy_3m_pr=cm.get("yoy_3m_pr"),
                gm_pr=cm.get("gm_pr"),
                roe_pr=cm.get("roe_pr"),
                per_pr=cm.get("per_pr"),
                gm_yoy=fund.get("gross_margin_yoy_diff_pp"),
                gm_now=fund.get("gross_margin"),
                roe=fund.get("roe"),
                per=val.get("per"),
            )
            # 寫入結果
            r["scores"]["peer_bonus"] = bonus
            r["scores"]["total"] = round(min(r["scores"]["total"] + bonus, 100), 1)
            if bonus_d:
                bonus_d["peer_tag"] = cm.get("peer_tag")
                bonus_d["peer_n"] = cm.get("peer_n")
                r["details"]["peer_bonus"] = bonus_d
            if bonus_reasons:
                r["reasons"]["peer_bonus"] = bonus_reasons

        results.sort(key=lambda r: r["scores"]["total"], reverse=True)
        _attach_peer_rank_in_tag(conn, results)

        # 核心成長刻意不套產業 cap — 想直接看「全市場按分數排」會冒出哪些族群。
        # 動能 / 核心價值有 cap 是為了避免單一產業壟斷主榜；核心成長階段想觀察
        # 半導體 / IC 設計這類目標族群會不會自然霸榜 + 集中程度多高。
        top = results[:limit]

        snapshot = conn.execute(
            "SELECT MAX(snapshot_date) FROM market_cap_snapshot"
        ).fetchone()[0]

        _apply_ocf_veto(conn, top)  # 現金品質 veto：severe 的 strong 降 watch
        _sort_picks_by_tag_tier(top)
        _attach_tags(conn, top)
        return {
            "mode": "growth",
            "snapshot_date": snapshot,
            "computed_at": today.isoformat(),
            "limit": limit,
            "min_cap_yi": min_cap_yi,
            "weights": {"fundamental": 0.4, "valuation": 0.4, "technical": 0.2},
            "default_cap": None,
            "hot_cap": None,
            "hot_industries": [],
            "momentum_top25_threshold_pct": round(momentum_top25_threshold, 1)
            if momentum_top25_threshold is not None
            else None,
            "rows": top,
            "overflow": [],
            "total_scored": len(results),
        }
    finally:
        conn.close()


# ──────────────────────────────────────────────────────────────────────
# 強勢創高 (Breakout / High-making Momentum) picks
# 「買貴，賣更貴」— 專抓營收爆發 + 股價創新高 + 帶量上攻 + 法人急買的飆股。
# 跟其他三套的差異：
# - 動能 (weekly_picks)：找「在動的好公司」，含 bounce／near support，是
#   左側交易（買在回檔反彈）。
# - 強勢創高：找「正在飛的好公司」，完全捨棄 bounce／support，只看右側
#   突破與急買集中度。風險較高，所以 strong tag 門檻嚴格（同動能）。
# 跟動能的篩選差：本模式必須 category='common'（排除高息 ETF 因成分股大漲洗榜）。
# ──────────────────────────────────────────────────────────────────────


def _score_breakout_fund(
    yoy_1m: float | None,
    yoy_3m: float | None,
    yoy_12m: float | None,
    roe: float | None,
) -> tuple[int, dict[str, Any]]:
    """強勢創高 基本面 (max 100)：獲利底線 + 短期成長爆發 + 動能加速。
    捨棄 FCF / 負債比 / 殖利率等價值陷阱項目，因為「飛上去」的股票通常都不便宜。
    """
    score = 0
    detail: dict[str, Any] = {}

    # 獲利底線 (20)：ROE ≥ 8%（防雷：不買純炒夢想、本業虧損的妖股）
    if roe is not None:
        detail["roe"] = round(roe, 1)
        if roe >= 8:
            score += 20

    # 基礎成長 (30)：3M 營收 YoY > 10%
    if yoy_3m is not None:
        detail["revenue_yoy_3m"] = round(yoy_3m, 1)
        if yoy_3m > 10:
            score += 30

    # 動能加速 (20)：3M YoY > 12M YoY（成長斜率變陡）
    if yoy_3m is not None and yoy_12m is not None:
        detail["revenue_yoy_12m"] = round(yoy_12m, 1)
        if yoy_3m > yoy_12m:
            score += 20
            detail["revenue_accelerating"] = True

    # 極短線催化 (30)：1M YoY > 3M YoY（最新一個月的業績把平均往上拉）
    if yoy_1m is not None and yoy_3m is not None:
        detail["revenue_yoy_1m"] = round(yoy_1m, 1)
        if yoy_1m > yoy_3m:
            score += 30
            detail["revenue_short_term_burst"] = True

    return min(score, 100), detail


def _score_breakout_tech(
    last_close: float,
    closes: list[float],
    highs: list[float],
    volumes: list[int],
) -> tuple[int, dict[str, Any]]:
    """強勢創高 技術面 (max 100)：位階強勢 + 短線爆發 + 多頭排列 + 量能表態。
    完全剃除 bouncing / near_support — 我們要的是「正在天上飛」且「帶量上攻」。
    """
    score = 0
    detail: dict[str, Any] = {}

    # 位階絕對強勢 (40)：距 12M 高 < 5%（含創新高）→ 40，5-10% → 20，> 10% → 0
    if len(highs) >= 252:
        gap = (max(highs[-252:]) - last_close) / last_close * 100
        detail["high_gap_pct"] = round(gap, 1)
        if gap < 5:
            score += 40
            detail["position"] = "near_or_new_high"
        elif gap < 10:
            score += 20
            detail["position"] = "strong_pullback"

    # 短線爆發力 (20)：4 週 momentum > 10%
    if len(closes) >= 22 and closes[-21] > 0:
        mom_4w = (closes[-1] / closes[-21] - 1) * 100
        detail["momentum_4w_pct"] = round(mom_4w, 1)
        if mom_4w > 10:
            score += 20

    # 趨勢多頭 (20)：close > MA20 且 MA20 > MA60
    if len(closes) >= 60:
        ma20 = sum(closes[-20:]) / 20
        ma60 = sum(closes[-60:]) / 60
        detail["ma20"] = round(ma20, 2)
        detail["ma60"] = round(ma60, 2)
        if last_close > ma20 and ma20 > ma60:
            score += 20
            detail["bullish_stack"] = True

    # 量能表態 (20)：5 日均量 > 20 日均量 × 1.5
    if len(volumes) >= 20:
        vol_5 = sum(volumes[-5:]) / 5
        vol_20 = sum(volumes[-20:]) / 20
        if vol_20 > 0:
            ratio = vol_5 / vol_20
            detail["vol_ratio_5_20"] = round(ratio, 2)
            if ratio > 1.5:
                score += 20
                detail["volume_breakout"] = True

    return min(score, 100), detail


def _score_breakout_chips(
    total_4w: int,
    total_5d: int,
    foreign_streak: int,
    trust_streak: int,
) -> tuple[int, dict[str, Any]]:
    """強勢創高 籌碼面 (max 100)：基礎參與 + 短線點火 + 急買集中度 + 連續性。
    跟動能 (weekly_picks) 的差異：重點放在「最近 5 天」抓大戶突然狂掃貨的異常。
    """
    score = 0
    detail: dict[str, Any] = {
        "total_4w": total_4w,
        "total_5d": total_5d,
        "foreign_streak": foreign_streak,
        "trust_streak": trust_streak,
    }

    # 基礎法人參與 (20)：4 週合計 > 0
    if total_4w > 0:
        score += 20

    # 短線點火 (30)：5 日合計 > 0
    if total_5d > 0:
        score += 30

    # 急買集中度 (30)：5 日合計 > 4 週合計 × 50%（且 5 日必須是淨買超，
    # 避免「賣超中、5 日賣較少」也觸發 — 違反『急買點火』語意）
    if total_5d > 0 and total_5d > 0.5 * total_4w:
        score += 30
        detail["concentrated_buying"] = True

    # 連續性 (20)：外資 OR 投信 連買 ≥ 3 日（streak 是 signed，正 = 連買）
    if foreign_streak >= 3 or trust_streak >= 3:
        score += 20
        detail["streak_buy"] = True

    return min(score, 100), detail


def _build_breakout_reasons(fund: dict, tech: dict, chips: dict) -> dict[str, list[str]]:
    f: list[str] = []
    t: list[str] = []
    c: list[str] = []

    if (roe := fund.get("roe")) is not None and roe >= 8:
        f.append(f"ROE {roe:.1f}%")
    if (r := fund.get("revenue_yoy_3m")) is not None and r > 10:
        f.append(f"營收 3M YoY +{r:.1f}%")
    if fund.get("revenue_accelerating"):
        f.append("3M YoY > 12M YoY（加速）")
    if fund.get("revenue_short_term_burst"):
        m = fund.get("revenue_yoy_1m")
        f.append(f"最新單月 YoY +{m:.1f}% 高於 3M（極短線催化）" if m is not None else "最新單月 YoY 高於 3M（極短線催化）")

    pos = tech.get("position")
    hg = tech.get("high_gap_pct")
    if pos == "near_or_new_high":
        t.append(f"距 12M 高 {hg:.1f}%（近高/創新高）")
    elif pos == "strong_pullback":
        t.append(f"距 12M 高 {hg:.1f}%（剛突破後強勢震盪）")
    m4 = tech.get("momentum_4w_pct")
    if m4 is not None and m4 > 10:
        t.append(f"4 週 momentum +{m4:.1f}%")
    if tech.get("bullish_stack"):
        t.append("多頭排列（收 > MA20 > MA60）")
    if tech.get("volume_breakout"):
        vr = tech.get("vol_ratio_5_20")
        t.append(f"量能表態（5日均量 / 20日均量 = {vr:.2f}×）" if vr is not None else "量能表態（5日均量 > 20日均量×1.5）")

    if chips.get("total_4w", 0) > 0:
        c.append(f"外資+投信 4 週 +{chips['total_4w']:,} 張")
    if chips.get("total_5d", 0) > 0:
        c.append(f"外資+投信 5 日 +{chips['total_5d']:,} 張")
    if chips.get("concentrated_buying"):
        c.append("🔥 急買集中（5 日佔 4 週 > 50%）")
    fs = chips.get("foreign_streak", 0)
    ts = chips.get("trust_streak", 0)
    if fs >= 3:
        c.append(f"外資連買 {fs} 日")
    if ts >= 3:
        c.append(f"投信連買 {ts} 日")

    return {"fundamental": f, "technical": t, "chips": c}


def _breakout_chips_summary(chips_rows: list[tuple]) -> dict[str, int]:
    """從 institutional_daily ASC rows 取 breakout 用的籌碼匯總。
    chips_rows: [(date, foreign_net, trust_net, dealer_net), ...]

    **總額只算外資 + 投信，剔除自營商**：
    台股 dealer_net 在 ETL 是 `Dealer_self + Dealer_Hedging` 兩者加總，
    後者是發行權證的券商被動避險買盤 — 散戶買認購權證 → 自營商被迫買現股
    避險；散戶倒權證 → 自營商隔天倒貨。這種被動 / 反向 flow 在 5 日急買
    窗特別容易污染訊號，違反「資金集中點火」的純度需求。動能 / 核心兩套
    沒這層敏感度（4 週窗 + 不看急買集中度）所以照樣用三大法人合計。
    日後若想精修「保留自營商自行買賣、只剃 hedging」，需要動 ETL 拆兩欄。
    """
    summary = {
        "total_4w": 0,
        "total_5d": 0,
        "foreign_streak": 0,
        "trust_streak": 0,
    }
    if not chips_rows:
        return summary

    def _streak(idx: int) -> int:
        s = 0
        for r in reversed(chips_rows):
            v = r[idx] or 0
            if v == 0:
                break
            if v > 0:
                if s >= 0:
                    s += 1
                else:
                    break
            else:
                if s <= 0:
                    s -= 1
                else:
                    break
        return s

    last4w = chips_rows[-20:]
    last5d = chips_rows[-5:]
    # 只算外資 (r[1]) + 投信 (r[2])，不算自營商 (r[3]) — 見 docstring
    summary["total_4w"] = sum((r[1] or 0) + (r[2] or 0) for r in last4w)
    summary["total_5d"] = sum((r[1] or 0) + (r[2] or 0) for r in last5d)
    summary["foreign_streak"] = _streak(1)
    summary["trust_streak"] = _streak(2)
    return summary


def _score_breakout_for_code(
    conn,
    code: str,
    industry: str | None,
    rev_rows: list[tuple[int, int, float]],
    prices: list[tuple],  # (date, high, low, close, volume)
    chips_rows: list[tuple],  # (date, foreign_net, trust_net, dealer_net) — ASC
) -> dict[str, Any] | None:
    """共用：把已 pre-load 的資料算出 Breakout payload。
    回傳 {scores, tag, details, reasons}；caller 補 `in_universe`。
    """
    if len(prices) < 60:
        return None
    closes = [p[3] for p in prices]
    highs = [p[1] for p in prices]
    volumes = [p[4] or 0 for p in prices]
    last_close = closes[-1]

    # Revenue YoY 1M / 3M / 12M
    yoy_1m: float | None = None
    yoy_3m: float | None = None
    yoy_12m: float | None = None
    if len(rev_rows) >= 13:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        y, m_, r = rev_rows[-1]
        prev = rev_map.get((y - 1, m_))
        if prev and prev > 0:
            yoy_1m = (r - prev) / prev * 100
    if len(rev_rows) >= 15:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        yoys3 = [
            (r - rev_map[(y - 1, m_)]) / rev_map[(y - 1, m_)] * 100
            for y, m_, r in rev_rows[-3:]
            if rev_map.get((y - 1, m_)) and rev_map[(y - 1, m_)] > 0
        ]
        if yoys3:
            yoy_3m = sum(yoys3) / len(yoys3)
    if len(rev_rows) >= 24:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        yoys12 = [
            (r - rev_map[(y - 1, m_)]) / rev_map[(y - 1, m_)] * 100
            for y, m_, r in rev_rows[-12:]
            if rev_map.get((y - 1, m_)) and rev_map[(y - 1, m_)] > 0
        ]
        if yoys12:
            yoy_12m = sum(yoys12) / len(yoys12)

    # ROE via _financial_health（跟其他模式一致）
    health = _financial_health(conn, code, industry)
    roe = health["roe"] if health else None

    # Chips summary
    cs = _breakout_chips_summary(chips_rows)

    fund_score, fund_d = _score_breakout_fund(yoy_1m, yoy_3m, yoy_12m, roe)
    tech_score, tech_d = _score_breakout_tech(last_close, closes, highs, volumes)
    chips_score, chips_d = _score_breakout_chips(
        cs["total_4w"], cs["total_5d"], cs["foreign_streak"], cs["trust_streak"]
    )

    if _chips_neutral():
        total_score, tag_dims = _neutralize_chips(
            fund_score, tech_score, chips_score, 0.3, 0.4, 0.3
        )
    else:
        total_score = round(
            0.4 * fund_score + 0.3 * tech_score + 0.3 * chips_score, 1
        )
        tag_dims = {"fund": fund_score, "tech": tech_score, "chips": chips_score}
    tag = _strength_tag(
        int(total_score), tag_dims,
    )  # 用預設嚴格門檻：strong ≥ 85 + 各維 ≥ 70，watch ≥ 70

    return {
        "scores": {
            "fundamental": fund_score,
            "technical": tech_score,
            "chips": chips_score,
            "total": total_score,
        },
        "tag": tag,
        "details": {
            "fundamental": fund_d,
            "technical": tech_d,
            "chips": chips_d,
        },
        "reasons": _build_breakout_reasons(fund_d, tech_d, chips_d),
    }


def weekly_breakout_picks(
    t: Thresholds, limit: int = 15, min_cap_yi: float = 100
) -> dict[str, Any]:
    """強勢創高 picks — 業績爆發 + 創新高 + 帶量上攻 + 法人急買的飆股。
    universe：market_cap >= min_cap_yi 億 且 category='common'。
    """
    conn = connect()
    try:
        threshold = int(min_cap_yi * 100_000_000)
        codes_with_meta = conn.execute(
            """
            SELECT m.stock_id, COALESCE(u.stock_name, m.stock_id), u.industry,
                   m.market_cap
            FROM market_cap_snapshot m
            LEFT JOIN stock_universe u ON u.stock_id = m.stock_id
            WHERE m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
              AND m.market_cap >= ?
              AND COALESCE(u.category, 'common') = 'common'
            ORDER BY m.market_cap DESC
            """,
            (threshold,),
        ).fetchall()
        if not codes_with_meta:
            return {"snapshot_date": None, "rows": [], "total": 0}
        meta = {
            c[0]: {
                "name": c[1],
                "industry": c[2],
                "market_cap_yi": round(c[3] / 1e8, 0) if c[3] else None,
            }
            for c in codes_with_meta
        }
        codes = [c[0] for c in codes_with_meta]
        today = _today()

        # ── Prices (14M) for tech + volumes ──
        since_price = (today - timedelta(days=420)).isoformat()
        prices_by_code: dict[str, list[tuple]] = {}
        for code, d, h, l, c, v in conn.execute(
            "SELECT code, date, high, low, close, volume FROM price_daily "
            "WHERE date >= ? AND close IS NOT NULL ORDER BY code, date",
            (since_price,),
        ):
            prices_by_code.setdefault(code, []).append((d, h, l, c, v))

        # ── Monthly revenue (24m) for 1M / 3M / 12M YoY ──
        rev_by_code: dict[str, list[tuple]] = {}
        for code, y, m_, rev in conn.execute(
            "SELECT code, year, month, revenue FROM revenue_monthly "
            "WHERE revenue IS NOT NULL ORDER BY code, year, month"
        ):
            rev_by_code.setdefault(code, []).append((y, m_, rev))

        # ── Chips (近 35 日 institutional_daily) ──
        since_chips = (today - timedelta(days=35)).isoformat()
        chips_by_code: dict[str, list[tuple]] = {}
        for code, d, fn, tn, dn in conn.execute(
            "SELECT code, date, foreign_net, trust_net, dealer_net "
            "FROM institutional_daily WHERE date >= ? ORDER BY code, date",
            (since_chips,),
        ):
            chips_by_code.setdefault(code, []).append(
                (d, fn or 0, tn or 0, dn or 0)
            )

        results: list[dict[str, Any]] = []
        for code in codes:
            prices = prices_by_code.get(code, [])
            mrow = meta.get(code, {})
            payload = _score_breakout_for_code(
                conn,
                code,
                mrow.get("industry"),
                rev_by_code.get(code, []),
                prices,
                chips_by_code.get(code, []),
            )
            if payload is None:
                continue
            last_close = prices[-1][3]
            results.append(
                {
                    "code": code,
                    "name": mrow.get("name"),
                    "industry": mrow.get("industry"),
                    "market_cap_yi": mrow.get("market_cap_yi"),
                    "last_close": round(last_close, 2),
                    **payload,
                }
            )

        results.sort(key=lambda r: r["scores"]["total"], reverse=True)
        _attach_peer_rank_in_tag(conn, results)

        # ── 同 tag cap 防壟斷（Breakout，2026-05 從 industry 切到 tag）──
        # 熱度 = (tech + chips) 跟動能版同；強勢創高同樣是「右側 momentum 鏈」
        DEFAULT_CAP = 2
        HOT_CAP = 4
        top, _, hot_tags = _apply_tag_cap(
            conn, results, limit,
            heat_score_keys=("technical", "chips"),
            default_cap=DEFAULT_CAP, hot_cap=HOT_CAP,
        )

        snapshot = conn.execute(
            "SELECT MAX(snapshot_date) FROM market_cap_snapshot"
        ).fetchone()[0]

        _apply_ocf_veto(conn, top)  # 現金品質 veto：severe 的 strong 降 watch
        _sort_picks_by_tag_tier(top)
        _attach_tags(conn, top)
        return {
            "mode": "breakout",
            "snapshot_date": snapshot,
            "computed_at": today.isoformat(),
            "limit": limit,
            "min_cap_yi": min_cap_yi,
            "weights": {"fundamental": 0.4, "technical": 0.3, "chips": 0.3},
            "default_cap": DEFAULT_CAP,
            "hot_cap": HOT_CAP,
            # hot_industries 欄位 name 保留 backward-compat；內容已改為 tag
            "hot_industries": hot_tags,
            "rows": top,
            "total_scored": len(results),
        }
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════
# 初升成長（Emerging Growth，2026-06）— 小中型成長股「初升段」第五模式
# 哲學：基本面剛轉強加速 + 估值還沒 re-rate + 股價剛起漲未過熱。補前四模式因
# 「市值門檻 + 估值紀律」抓不到的早期成長（catch 8358 在 500億、還便宜、還沒噴）。
# ═══════════════════════════════════════════════════════════════════════

def _score_emerging_fund(
    yoy_3m: float | None,
    yoy_12m: float | None,
    gm_yoy: float | None,
    eps_yoy: float | None,
    roe: float | None,
    ttm_income: float | None,
    debt_ratio: float | None,
) -> tuple[int, dict[str, Any]]:
    """初升成長 基本面（max 100）：加速(40) + 獲利轉強(30) + 體質防雷(30)。
    防雷維度排除 6182 型「噴出但沒獲利」的投機殼。"""
    score = 0
    detail: dict[str, Any] = {}

    # 營收加速 40
    if yoy_3m is not None:
        detail["revenue_yoy_3m"] = round(yoy_3m, 1)
        if yoy_3m > 15:
            score += 20
    if yoy_3m is not None and yoy_12m is not None:
        detail["revenue_yoy_12m"] = round(yoy_12m, 1)
        if yoy_3m > yoy_12m:
            score += 20
            detail["revenue_accelerating"] = True

    # 獲利轉強 30：毛利率剛開始 YoY 擴張 + EPS 轉強
    if gm_yoy is not None:
        detail["gross_margin_yoy_diff_pp"] = round(gm_yoy, 2)
        if gm_yoy > 0:
            score += 15
    if eps_yoy is not None:
        detail["eps_yoy"] = round(eps_yoy, 1)
        if eps_yoy > 0:
            score += 15

    # 體質防雷 30：ROE 過及格 + 真的有賺錢(TTM 淨利 > 0)且非高槓桿
    if roe is not None:
        detail["roe"] = round(roe, 1)
        if roe > 8:
            score += 15
    if ttm_income is not None:
        detail["ttm_income_b"] = round(ttm_income / 1e9, 2)
        # debt_ratio 為 None = 金融股（負債比不可比），只看 TTM 淨利
        if ttm_income > 0 and (debt_ratio is None or debt_ratio < 60):
            score += 15
            detail["profitable_low_debt"] = True

    return min(score, 100), detail


def _score_emerging_valuation(
    per_now: float | None,
    growth_rate_pct: float | None,
    growth_rate_source: str | None,
    pbr_now: float | None,
) -> tuple[int, dict[str, Any]]:
    """初升成長 估值（max 100）：PEG(50) + PER 絕對水位(30) + PBR(20)。
    「還沒被炒」是這模式最大的 edge。PEG 套核心成長同款防呆。"""
    score = 0
    detail: dict[str, Any] = {
        "per": round(per_now, 2) if per_now is not None else None,
        "pbr": round(pbr_now, 2) if pbr_now is not None else None,
        "growth_rate_pct": round(growth_rate_pct, 1) if growth_rate_pct is not None else None,
        "growth_rate_source": growth_rate_source,
    }

    # PEG 50 — 數學 / 商業 / 超低基期 三道防呆（同核心成長）
    is_veto = growth_rate_source == "veto_opinc_negative"
    if is_veto:
        detail["peg_veto"] = "opinc_negative"
    if (
        per_now is not None
        and per_now > 0
        and growth_rate_pct is not None
        and growth_rate_pct > 0
        and not is_veto
    ):
        rate_capped = min(growth_rate_pct, 100.0)
        was_capped = rate_capped < growth_rate_pct
        if was_capped:
            detail["growth_rate_capped"] = True
        peg = per_now / rate_capped
        detail["peg"] = round(peg, 2)
        # 低基期防呆：成長率被 cap（原 > 100%，多是低基期暴衝）時 PEG 會失真地小，
        # 不給「極度低估 +50」最高分，最多視為「合理 +30」。
        if peg < 0.75 and not was_capped:
            score += 50
        elif peg < 1.0:
            score += 30
        elif peg < 1.5:
            score += 15

    # PER 絕對水位 30：小型成長股還在 20 倍以下 = 還沒被炒
    if per_now is not None and per_now > 0:
        if per_now <= 20:
            score += 30
        elif per_now <= 30:
            score += 15

    # PBR 20
    if pbr_now is not None and pbr_now > 0:
        if pbr_now <= 2:
            score += 20
        elif pbr_now <= 3:
            score += 10

    return min(score, 100), detail


def _score_emerging_tech(
    last_close: float,
    closes: list[float],
    highs: list[float],
    momentum_4w: float | None,
) -> tuple[int, dict[str, Any]]:
    """初升成長 技術面（max 100）：剛起漲、未過熱 — 趨勢確立(40) + 未過熱位階(30)
    + 動能溫和(30)。刻意跟 Breakout（創高爆衝）相反，抓「move 剛啟動」。"""
    score = 0
    detail: dict[str, Any] = {}
    ma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
    ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else None
    if ma20 is not None:
        detail["ma20"] = round(ma20, 2)
    if ma60 is not None:
        detail["ma60"] = round(ma60, 2)

    # 趨勢確立 40：中期多頭剛成形
    if ma20 is not None and ma60 is not None and last_close > ma60 and ma20 > ma60:
        score += 40
        detail["uptrend_forming"] = True

    # 未過熱位階 30：距 12M 高 ∈ [10%, 40%]（還沒衝到高點、有空間）
    if len(highs) >= 252:
        gap = (max(highs[-252:]) - last_close) / last_close * 100
        detail["high_gap_pct"] = round(gap, 1)
        if 10 <= gap <= 40:
            score += 30
            detail["not_overheated"] = True

    # 動能溫和 30：4 週漲幅 ∈ (0%, 30%]（剛起漲；> 30% 算追高）
    if momentum_4w is not None:
        detail["momentum_4w_pct"] = round(momentum_4w, 1)
        if 0 < momentum_4w <= 30:
            score += 30
            detail["early_momentum"] = True

    return min(score, 100), detail


def _build_emerging_reasons(fund: dict, val: dict, tech: dict, chips: dict) -> dict[str, list[str]]:
    f: list[str] = []
    v: list[str] = []
    t: list[str] = []
    c: list[str] = []
    y3 = fund.get("revenue_yoy_3m")
    if y3 is not None and y3 > 15:
        f.append(f"營收 3M YoY +{y3:.1f}%（加速中）")
    if fund.get("revenue_accelerating"):
        f.append("✨ 3M 動能 > 12M（業績轉強）")
    if fund.get("gross_margin_yoy_diff_pp") is not None and fund["gross_margin_yoy_diff_pp"] > 0:
        f.append(f"毛利率 YoY +{fund['gross_margin_yoy_diff_pp']:.1f}pp（剛開始擴張）")
    if fund.get("eps_yoy") is not None and fund["eps_yoy"] > 0:
        f.append(f"EPS YoY +{fund['eps_yoy']:.0f}%")
    if fund.get("roe") is not None and fund["roe"] > 8:
        f.append(f"ROE {fund['roe']:.1f}%（過及格線）")
    if fund.get("profitable_low_debt"):
        f.append("真有獲利 + 低負債（防雷）")
    if val.get("peg") is not None:
        f2 = f"PEG {val['peg']:.2f}"
        if val["peg"] < 0.75:
            f2 += "（極度低估，成長還沒被 price-in）"
        elif val["peg"] < 1.0:
            f2 += "（低估）"
        v.append(f2)
    if val.get("growth_rate_capped"):
        v.append("成長率已 cap @100%（防低基期失真）")
    if val.get("per") is not None and val["per"] > 0 and val["per"] <= 20:
        v.append(f"PER {val['per']:.1f}（≤ 20，還沒被炒）")
    if val.get("pbr") is not None and val["pbr"] > 0 and val["pbr"] <= 2:
        v.append(f"PBR {val['pbr']:.2f}（≤ 2）")
    if tech.get("uptrend_forming"):
        t.append("中期多頭剛成形（收 > MA60、MA20 > MA60）")
    if tech.get("not_overheated") and tech.get("high_gap_pct") is not None:
        t.append(f"未過熱（距 12M 高 {tech['high_gap_pct']:.0f}%，有空間）")
    if tech.get("early_momentum") and tech.get("momentum_4w_pct") is not None:
        t.append(f"剛起漲（4 週 +{tech['momentum_4w_pct']:.0f}%、未爆衝）")
    if chips.get("inst_4w_net", 0) > 0:
        c.append(f"✨ 外資+投信 4 週 +{chips['inst_4w_net']:,} 張（早期法人承接）")
    return {"fundamental": f, "valuation": v, "technical": t, "chips_bonus": c}


def _score_emerging_for_code(
    conn,
    code: str,
    industry: str | None,
    by_q: dict[str, dict[str, float]],
    rev_rows: list[tuple[int, int, float]],
    prices: list[tuple],
    per_now: float | None,
    pbr_now: float | None,
    chips_rows: list[tuple],
) -> dict[str, Any] | None:
    """把 pre-load 的資料算出 初升成長 payload。回傳 {scores, tag, details, reasons}。"""
    if len(prices) < 60:
        return None
    closes = [p[3] for p in prices]
    highs = [p[1] for p in prices]
    last_close = closes[-1]

    # Revenue YoY 3M / 12M
    yoy_3m = yoy_12m = None
    if len(rev_rows) >= 15:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        yoys3 = [
            (r - rev_map[(y - 1, m_)]) / rev_map[(y - 1, m_)] * 100
            for y, m_, r in rev_rows[-3:]
            if rev_map.get((y - 1, m_)) and rev_map[(y - 1, m_)] > 0
        ]
        if yoys3:
            yoy_3m = sum(yoys3) / len(yoys3)
    if len(rev_rows) >= 24:
        rev_map = {(y, m_): r for y, m_, r in rev_rows}
        yoys12 = [
            (r - rev_map[(y - 1, m_)]) / rev_map[(y - 1, m_)] * 100
            for y, m_, r in rev_rows[-12:]
            if rev_map.get((y - 1, m_)) and rev_map[(y - 1, m_)] > 0
        ]
        if yoys12:
            yoy_12m = sum(yoys12) / len(yoys12)

    gm_series = _gross_margin_series(by_q)
    gm_yoy = _gm_yoy_diff(gm_series, offset_from_end=0)

    eps_series = sorted((q, v["EPS"]) for q, v in by_q.items() if "EPS" in v)
    eps_yoy = _yoy_change(eps_series, min_prev=0.01)

    health = _financial_health(conn, code, industry)
    # 金融股排除：保險/銀行的波動獲利會讓 PEG 嚴重失真（低基期 YoY → 假超低 PEG），
    # 且初升成長鎖定產業/科技成長故事，非金融板塊。
    if health and health.get("is_financial"):
        return None
    roe = health["roe"] if health else None
    debt_ratio = health["debt_ratio"] if health else None
    ttm_income = health["ttm_net_income"] if health else None

    growth_rate, growth_src = _peg_growth_rate(by_q)

    momentum_4w = None
    if len(closes) >= 22 and closes[-21] > 0:
        momentum_4w = (closes[-1] / closes[-21] - 1) * 100

    # 籌碼：外資+投信近 4 週（最後 20 個交易日）淨買，> 0 → bonus
    last20 = chips_rows[-20:]
    inst_4w_net = sum((r[1] + r[2]) for r in last20)  # foreign_net + trust_net
    chips_d = {"inst_4w_net": int(inst_4w_net)}

    fund_score, fund_d = _score_emerging_fund(
        yoy_3m, yoy_12m, gm_yoy, eps_yoy, roe, ttm_income, debt_ratio
    )
    val_score, val_d = _score_emerging_valuation(per_now, growth_rate, growth_src, pbr_now)
    tech_score, tech_d = _score_emerging_tech(last_close, closes, highs, momentum_4w)

    weighted = 0.4 * fund_score + 0.35 * val_score + 0.25 * tech_score
    chips_bonus = 0 if _chips_neutral() else (15 if inst_4w_net > 0 else 0)
    total = round(min(weighted + chips_bonus, 100), 1)

    tag = _strength_tag(
        int(total),
        {"fund": fund_score, "val": val_score, "tech": tech_score},
        # 80/60：strong 收到 ~25（≈ 核心成長），每維 60 跟價值/成長一致；總分門檻
        # 80 比 75-group 高一點，補償 emerging 多吃的 +15 chips bonus（避免 strong 浮濫）。
        strong_total=80, strong_dim=60, watch_total=55,
    )
    return {
        "tag": tag,
        "scores": {
            "fundamental": fund_score,
            "valuation": val_score,
            "technical": tech_score,
            "chips_bonus": chips_bonus,
            "total": total,
        },
        "details": {
            "fundamental": fund_d,
            "valuation": val_d,
            "technical": tech_d,
            "chips_bonus": chips_d,
        },
        "reasons": _build_emerging_reasons(fund_d, val_d, tech_d, chips_d),
    }


def weekly_emerging_picks(
    t: Thresholds, limit: int = 15, min_cap_yi: float = 50, max_cap_yi: float = 500
) -> dict[str, Any]:
    """初升成長 picks — 小中型成長股初升段。universe：min_cap_yi ≤ market_cap <
    max_cap_yi 億（填補前四模式市值門檻看不到的缺口）且 category='common'。"""
    conn = connect()
    try:
        floor = int(min_cap_yi * 100_000_000)
        ceil = int(max_cap_yi * 100_000_000)
        codes_with_meta = conn.execute(
            """
            SELECT m.stock_id, COALESCE(u.stock_name, m.stock_id), u.industry, m.market_cap
            FROM market_cap_snapshot m
            LEFT JOIN stock_universe u ON u.stock_id = m.stock_id
            WHERE m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
              AND m.market_cap >= ? AND m.market_cap < ?
              AND COALESCE(u.category, 'common') = 'common'
            ORDER BY m.market_cap DESC
            """,
            (floor, ceil),
        ).fetchall()
        if not codes_with_meta:
            return {"snapshot_date": None, "rows": [], "total": 0}
        meta = {
            c[0]: {
                "name": c[1],
                "industry": c[2],
                "market_cap_yi": round(c[3] / 1e8, 0) if c[3] else None,
            }
            for c in codes_with_meta
        }
        codes = [c[0] for c in codes_with_meta]
        today = _today()

        since_price = (today - timedelta(days=420)).isoformat()
        prices_by_code: dict[str, list[tuple]] = {}
        for code, d, h, l, c, v in conn.execute(
            "SELECT code, date, high, low, close, volume FROM price_daily "
            "WHERE date >= ? AND close IS NOT NULL ORDER BY code, date",
            (since_price,),
        ):
            prices_by_code.setdefault(code, []).append((d, h, l, c, v))

        # 最新 PER / PBR（最近 60 日內 last write wins）
        since_val = (today - timedelta(days=60)).isoformat()
        per_latest: dict[str, float | None] = {}
        pbr_latest: dict[str, float | None] = {}
        for code, per, pbr in conn.execute(
            "SELECT code, per, pbr FROM per_pbr_daily "
            "WHERE date >= ? ORDER BY code, date",
            (since_val,),
        ):
            if per is not None:
                per_latest[code] = per
            if pbr is not None:
                pbr_latest[code] = pbr

        rev_by_code: dict[str, list[tuple]] = {}
        for code, y, m_, rev in conn.execute(
            "SELECT code, year, month, revenue FROM revenue_monthly "
            "WHERE revenue IS NOT NULL ORDER BY code, year, month"
        ):
            rev_by_code.setdefault(code, []).append((y, m_, rev))

        emerging_metrics = (
            "Revenue", "GrossProfit", "OperatingIncome", "EPS",
            "IncomeAfterTaxes", "IncomeAfterTax",
        )
        since_fin = (today - timedelta(days=3 * 365 + 30)).isoformat()
        fin_by_code: dict[str, dict[str, dict[str, float]]] = {}
        for code, q, m_, val in conn.execute(
            f"SELECT code, quarter_end, metric, value FROM financials_effective "
            f"WHERE quarter_end >= ? AND metric IN ({','.join('?' * len(emerging_metrics))}) "
            f"ORDER BY code, quarter_end",
            (since_fin, *emerging_metrics),
        ):
            fin_by_code.setdefault(code, {}).setdefault(q, {})[m_] = val

        since_chips = (today - timedelta(days=35)).isoformat()
        chips_by_code: dict[str, list[tuple]] = {}
        for code, d, fn, tn, dn in conn.execute(
            "SELECT code, date, foreign_net, trust_net, dealer_net "
            "FROM institutional_daily WHERE date >= ? ORDER BY code, date",
            (since_chips,),
        ):
            chips_by_code.setdefault(code, []).append((d, fn or 0, tn or 0, dn or 0))

        results: list[dict[str, Any]] = []
        for code in codes:
            prices = prices_by_code.get(code, [])
            mrow = meta.get(code, {})
            payload = _score_emerging_for_code(
                conn, code, mrow.get("industry"),
                fin_by_code.get(code, {}), rev_by_code.get(code, []),
                prices, per_latest.get(code), pbr_latest.get(code),
                chips_by_code.get(code, []),
            )
            if payload is None:
                continue
            results.append({
                "code": code,
                "name": mrow.get("name"),
                "industry": mrow.get("industry"),
                "market_cap_yi": mrow.get("market_cap_yi"),
                "last_close": round(prices[-1][3], 2),
                **payload,
            })

        results.sort(key=lambda r: r["scores"]["total"], reverse=True)
        _attach_peer_rank_in_tag(conn, results)

        DEFAULT_CAP = 2
        HOT_CAP = 4
        top, _, hot_tags = _apply_tag_cap(
            conn, results, limit,
            heat_score_keys=("fundamental", "valuation"),
            default_cap=DEFAULT_CAP, hot_cap=HOT_CAP,
        )
        snapshot = conn.execute(
            "SELECT MAX(snapshot_date) FROM market_cap_snapshot"
        ).fetchone()[0]
        _apply_ocf_veto(conn, top)  # 現金品質 veto：severe 的 strong 降 watch
        _sort_picks_by_tag_tier(top)
        _attach_tags(conn, top)
        return {
            "mode": "emerging",
            "snapshot_date": snapshot,
            "computed_at": today.isoformat(),
            "limit": limit,
            "min_cap_yi": min_cap_yi,
            "max_cap_yi": max_cap_yi,
            "weights": {"fundamental": 0.4, "valuation": 0.35, "technical": 0.25},
            "default_cap": DEFAULT_CAP,
            "hot_cap": HOT_CAP,
            "hot_industries": hot_tags,
            "rows": top,
            "overflow": [],  # 初升成長不做補榜；欄位留著讓前端 CoreTable 共用
            "total_scored": len(results),
        }
    finally:
        conn.close()


def _compute_growth_peer_bonus_lookup() -> dict[str, dict[str, Any]]:
    """跑一次 weekly_growth_picks 全 universe，回傳 {code: {bonus, detail, reasons}}。

    給 `watchlist_dashboard` / 其他 N-code 迴圈外層預算一次後，pass 給
    `score_stock` 避免每檔重算 peer rank（peer rank 需全 universe 上下文，
    不能 per-code 算）。

    weekly_growth_picks 內部已包含 _compute_growth_peer_ranks +
    _score_growth_peer_bonus 計算 + 寫入 results。這裡 limit=99999 拿全 universe。
    """
    res = weekly_growth_picks(Thresholds(), limit=99999, min_cap_yi=500)
    out: dict[str, dict[str, Any]] = {}
    for r in res.get("rows", []):
        bonus = (r.get("scores") or {}).get("peer_bonus") or 0
        if bonus > 0:
            out[r["code"]] = {
                "bonus": bonus,
                "detail": (r.get("details") or {}).get("peer_bonus"),
                "reasons": (r.get("reasons") or {}).get("peer_bonus"),
            }
    return out


def _compute_core_peer_bonus_lookup() -> dict[str, dict[str, Any]]:
    """同 _compute_growth_peer_bonus_lookup 但跑 weekly_core_picks (1000億+)。

    Top 列表 + overflow 都納入 lookup（補榜面板上的 stock 也該拿到 bonus）。
    """
    res = weekly_core_picks(Thresholds(), limit=99999, min_cap_yi=1000)
    out: dict[str, dict[str, Any]] = {}
    for r in (res.get("rows") or []) + (res.get("overflow") or []):
        bonus = (r.get("scores") or {}).get("peer_bonus") or 0
        if bonus > 0:
            out[r["code"]] = {
                "bonus": bonus,
                "detail": (r.get("details") or {}).get("peer_bonus"),
                "reasons": (r.get("reasons") or {}).get("peer_bonus"),
            }
    return out


# ── 景氣循環股偵測（2026-06，提示用，不影響評分）────────────────────────
# 商品循環股：獲利由「產品報價」決定（price-taker、標準品），毛利率隨產業供需
# 大起大落。最大風險是「峰值時低 PER 看似便宜 = 循環陷阱」（南亞科/創見案例）。
# 用 primary tag 認定族群 + 自身毛利率歷史百分位判斷現在在循環的哪個位置。
CYCLICAL_TAGS = {
    "半導體_記憶體", "半導體_材料", "面板", "LED", "被動元件", "功率分立元件",
    "鋼鐵", "水泥", "塑化", "化工", "造紙", "橡膠輪胎", "海運", "紡織",
}
_CYCLE_PEAK_PCTL = 0.80
_CYCLE_TROUGH_PCTL = 0.20
_CYCLE_MIN_QUARTERS = 8


def _cyclical_position(conn, code: str) -> dict[str, Any]:
    """回該檔的景氣循環提示：是否循環股 + 目前毛利率落在自身近 ~4 年區間的位置。
    position: 'peak'（毛利歷史高檔→低 PER 慎防陷阱）/ 'trough'（歷史低檔→可能佈局區）
    / 'mid' / None（資料不足）。只用毛利率歷史，不需商品報價；純提示，不影響評分。"""
    prim = conn.execute(
        "SELECT tag FROM stock_tags WHERE code = ? AND is_primary = 1", (code,)
    ).fetchone()
    primary_tag = prim[0] if prim else None
    if primary_tag not in CYCLICAL_TAGS:
        return {"is_cyclical": False}

    rows = conn.execute(
        """SELECT quarter_end, metric, value FROM financials_effective
           WHERE code = ? AND metric IN ('GrossProfit', 'Revenue')
           ORDER BY quarter_end""",
        (code,),
    ).fetchall()
    by_q: dict[str, dict[str, float]] = {}
    for q, m, v in rows:
        by_q.setdefault(q, {})[m] = v
    gm: list[float] = []
    for q in sorted(by_q):
        rev = by_q[q].get("Revenue")
        gp = by_q[q].get("GrossProfit")
        if rev and rev > 0 and gp is not None:
            gm.append(gp / rev * 100)
    gm = gm[-16:]  # 近 ~4 年

    out: dict[str, Any] = {
        "is_cyclical": True, "primary_tag": primary_tag,
        "position": None, "n_quarters": len(gm),
    }
    if len(gm) < _CYCLE_MIN_QUARTERS:
        return out
    gm_now = gm[-1]
    pctl = sum(1 for x in gm if x <= gm_now) / len(gm)
    out["gm_now"] = round(gm_now, 1)
    out["gm_percentile"] = round(pctl, 2)
    out["position"] = (
        "peak" if pctl >= _CYCLE_PEAK_PCTL
        else "trough" if pctl <= _CYCLE_TROUGH_PCTL
        else "mid"
    )
    return out


# ── 業外/一次性獲利偵測（2026-06，提示用，不影響評分）────────────────────
# 陷阱：本業（營業利益）弱/虧，但靠業外（處分資產/轉投資/匯兌）撐起稅後淨利 →
# EPS/ROE 漂亮、PER 看似便宜，但獲利不可持續。模型用稅後淨利（含業外）會被騙。
# 用近 4 季 TTM 營業利益 vs 稅後淨利 判定。金融股排除（業外/投資收益是其本業）。
_NONOP_OP_TO_NET_THRESHOLD = 0.5  # 本業獲利 < 稅後淨利一半 → 業外占比高
# 單季業外佔稅前 > 30% → 該季 EPS 有相當部分不是本業賺的（2026-10 起 badge 也用，
# 原本只有年化 PER 用）。TTM 判定會把「單季一次性處分利益」攤薄到看不見，
# 而那正是最會讓人誤讀 EPS 跳升的情境（3037 欣興 2026Q2 業外佔 57%）。
_NONOP_QUARTER_SHARE_WARN = 0.3


def _nonop_split(op: float | None, pretax: float | None) -> tuple[float | None, float | None]:
    """單季拆解：回 (業外金額, 業外佔稅前比)。

    業外 = 稅前淨利 − 營業利益（不用 FinMind `TotalNonoperatingIncomeAndExpense`：
    重訊推算的 `financials_prelim` 沒有那個欄位，用差額兩個來源才一致）。
    佔比只在稅前 > 0 時有意義 —— 稅前虧損時比值的正負號會反過來，回 None，
    前端只顯示金額。
    """
    if op is None or pretax is None:
        return None, None
    nonop = pretax - op
    share = nonop / pretax if pretax > 0 else None
    return nonop, share


def _ttm_ocf_income(by_q: dict[str, dict[str, float]]) -> tuple[float | None, float | None]:
    """近 4 季 TTM 營業現金流 & 稅後淨利，**對齊到兩者最新共同季**再各取 4 季。
    OCF 是 YTD 累計 → `_ytd_to_single_q` 差分成單季；淨利是單季。對齊邏輯與
    `_score_growth_for_code` 內一致（兩 series 入庫時點在財報季可能差一季）。
    回 (ocf_ttm, net_ttm) 或 (None, None)。"""
    ocf_ytd = sorted(
        (q, v["CashFlowsFromOperatingActivities"])
        for q, v in by_q.items()
        if "CashFlowsFromOperatingActivities" in v
    )
    ocf_single = _ytd_to_single_q(ocf_ytd)
    inc = sorted(
        (q, v.get("IncomeAfterTaxes", v.get("IncomeAfterTax")))
        for q, v in by_q.items()
        if v.get("IncomeAfterTaxes") is not None or v.get("IncomeAfterTax") is not None
    )
    inc = [(q, v) for q, v in inc if v is not None]
    common = {q for q, _ in ocf_single} & {q for q, _ in inc}
    if not common:
        return None, None
    lc = max(common)
    ow = [v for q, v in ocf_single if q <= lc][-4:]
    iw = [v for q, v in inc if q <= lc][-4:]
    if len(ow) == 4 and len(iw) == 4:
        return sum(ow), sum(iw)
    return None, None


# ── 賺帳面不賺現金偵測（2026-06，提示 + 跨模式 veto）──────────────────────
# 陷阱：淨利/EPS 漂亮但營業現金流跟不上（應收暴增/塞貨/積極認列）→ 獲利品質差、
# 可能灌水。會計地雷最強的單一預警。核心成長本來就獎勵「OCF > 淨利」，但其他模式
# 沒看 → 這裡補成通用 badge + severe 時跨模式 tag veto。
_OCF_WEAK_RATIO = 0.5  # TTM OCF < 淨利一半 → 現金轉換偏弱（badge）
# 結構性負 OCF 產業排除：金融(OCF 無意義)、建設/營造(專案型,蓋時燒現金交屋才收)、
# 租賃(借錢出去)。這些負 OCF 是常態、非灌水訊號。
_OCF_NA_TAGS = {"建設", "營造", "租賃", "半導體_通路"}


def _ocf_quality(conn, code: str) -> dict[str, Any]:
    """回現金品質提示：近 4 季 TTM 營業現金流 vs 稅後淨利。
    level: 'severe'（OCF≤0 但淨利>0 → 賺錢卻燒現金,最嚴重,會觸發跨模式 veto）
    / 'weak'（OCF < 淨利一半）/ None。結構性負 OCF 產業(金融/建設/營造/租賃)排除。"""
    info = conn.execute(
        "SELECT industry FROM stock_universe WHERE stock_id = ?", (code,)
    ).fetchone()
    industry = info[0] if info else None
    # 結構性負 OCF 產業排除：金融、建設營造、電子通路（通路商營運資金重、薄利、
    # 負 OCF 為常態，非灌水訊號）。
    if _is_financial(industry) or (
        industry and ("建材營造" in industry or "通路" in industry)
    ):
        return {"flagged": False}
    prim = conn.execute(
        "SELECT tag FROM stock_tags WHERE code = ? AND is_primary = 1", (code,)
    ).fetchone()
    if prim and prim[0] in _OCF_NA_TAGS:
        return {"flagged": False}

    rows = conn.execute(
        """SELECT quarter_end, metric, value FROM financials_effective
           WHERE code = ? AND metric IN
             ('CashFlowsFromOperatingActivities', 'IncomeAfterTaxes', 'IncomeAfterTax')
           ORDER BY quarter_end""",
        (code,),
    ).fetchall()
    by_q: dict[str, dict[str, float]] = {}
    for q, m, v in rows:
        bag = by_q.setdefault(q, {})
        if m == "IncomeAfterTax":
            bag.setdefault("IncomeAfterTaxes", v)
        else:
            bag[m] = v
    ocf, net = _ttm_ocf_income(by_q)
    if ocf is None or net is None or net <= 0:
        return {"flagged": False}  # 資料不足 / 虧損公司(另一種風險)不適用
    ratio = ocf / net
    out: dict[str, Any] = {
        "flagged": False,
        "ocf_to_net": round(ratio, 2),
        "ocf_ttm_b": round(ocf / 1e9, 2),
        "net_ttm_b": round(net / 1e9, 2),
    }
    if ocf <= 0:
        out.update(flagged=True, level="severe")
    elif ratio < _OCF_WEAK_RATIO:
        out.update(flagged=True, level="weak")
    return out


def _apply_ocf_veto(conn, rows: list[dict[str, Any]]) -> None:
    """跨模式現金品質 veto（in-place）：severe（賺錢卻燒現金）的個股,strong tag 上限
    降為 watch（只降一級、不到 ref）。同時把 ocf 提示掛到 row 上。補「賺帳面不賺現金
    在各模式都沒被 strong 推薦」。只在最明確的 'severe' 觸發,'weak' 僅 badge 不 veto。"""
    for r in rows:
        info = _ocf_quality(conn, r["code"])
        r["ocf"] = info
        if info.get("level") == "severe" and r.get("tag") == "strong":
            r["tag"] = "watch"
            r["tag_ocf_veto"] = True


def _nonop_earnings(conn, code: str) -> dict[str, Any]:
    """回業外獲利拆解 + 提示。純提示，不影響評分。

    level（`flagged=True` 時才有）：
      - 'pure' ：近 4 季本業虧損但淨利為正 → 獲利全來自業外
      - 'high' ：近 4 季本業 < 半數淨利（控股/轉投資公司會自然觸發，tooltip 提醒人判斷）
      - 'spike'：TTM 看不出問題，但**最近一季**業外佔稅前 > 30% → 單季一次性損益
    `quarters` / `latest_nonop_share` / `ttm_nonop_share` 不論是否 flagged 都回，
    給個股頁「獲利來源」常駐顯示用（2026-10：原本只有出事才看得到業外）。
    """
    info = conn.execute(
        "SELECT industry FROM stock_universe WHERE stock_id = ?", (code,)
    ).fetchone()
    industry = info[0] if info else None
    if _is_financial(industry):
        # 金融股業外/投資收益本就是本業，不適用
        return {"flagged": False, "applicable": False}

    rows = conn.execute(
        """SELECT quarter_end, metric, value FROM financials_effective
           WHERE code = ? AND metric IN ('OperatingIncome', 'PreTaxIncome',
                                         'IncomeAfterTaxes', 'IncomeAfterTax')
           ORDER BY quarter_end""",
        (code,),
    ).fetchall()
    by_q: dict[str, dict[str, float]] = {}
    for q, m, v in rows:
        bag = by_q.setdefault(q, {})
        if m == "IncomeAfterTax":
            bag.setdefault("IncomeAfterTaxes", v)  # 金融股單數欄當 fallback（此處已排除金融，保險用）
        else:
            bag[m] = v

    # 單季拆解：只取「營業利益 + 稅前」都有的季，最近 4 季，舊 → 新
    split_qs = [
        q for q in sorted(by_q)
        if by_q[q].get("OperatingIncome") is not None and by_q[q].get("PreTaxIncome") is not None
    ][-4:]
    quarters: list[dict[str, Any]] = []
    for q in split_qs:
        op, pretax = by_q[q]["OperatingIncome"], by_q[q]["PreTaxIncome"]
        nonop, share = _nonop_split(op, pretax)
        quarters.append({
            "quarter_end": q,
            "op_yi": round(op / 1e8, 1),
            "nonop_yi": round(nonop / 1e8, 1),
            "pretax_yi": round(pretax / 1e8, 1),
            "nonop_share": round(share, 3) if share is not None else None,
        })
    latest_share = quarters[-1]["nonop_share"] if quarters else None
    ttm_share = None
    if len(quarters) == 4:
        ttm_pretax = sum(by_q[q]["PreTaxIncome"] for q in split_qs)
        ttm_op = sum(by_q[q]["OperatingIncome"] for q in split_qs)
        _, s = _nonop_split(ttm_op, ttm_pretax)
        ttm_share = round(s, 3) if s is not None else None

    out: dict[str, Any] = {
        "flagged": False,
        "applicable": True,
        "quarters": quarters,
        "latest_nonop_share": latest_share,
        "ttm_nonop_share": ttm_share,
    }

    # TTM 本業 vs 稅後淨利（原判定，維持不變）
    pairs = [
        (by_q[q].get("OperatingIncome"), by_q[q].get("IncomeAfterTaxes")) for q in sorted(by_q)
    ]
    pairs = [(o, n) for o, n in pairs if o is not None and n is not None][-4:]
    if len(pairs) == 4:
        ttm_op = sum(o for o, _ in pairs)
        ttm_net = sum(n for _, n in pairs)
        # 虧損公司不是「EPS 灌水」的對象，另一種風險 → 不判 pure/high
        if ttm_net > 0:
            op_to_net = ttm_op / ttm_net
            out.update(
                op_to_net=round(op_to_net, 2),
                ttm_op_b=round(ttm_op / 1e9, 2),
                ttm_net_b=round(ttm_net / 1e9, 2),
            )
            if ttm_op <= 0:
                out.update(flagged=True, level="pure")
            elif op_to_net < _NONOP_OP_TO_NET_THRESHOLD:
                out.update(flagged=True, level="high")

    if not out["flagged"] and latest_share is not None and latest_share > _NONOP_QUARTER_SHARE_WARN:
        out.update(flagged=True, level="spike")
    return out


# ── 近期年化 PER（2026-08，個股頁對照用，不影響評分）──────────────────────
# 動機：`per_pbr_daily.per` 是 trailing（分母含一年前的舊獲利），對「獲利正在陡升」
# 的公司會系統性判貴。實證案例 3037 欣興：毛利率一年內 13.1% → 24.8%，trailing
# PER 66.6 倍，但把最近一季 EPS 年化後只有 ~30 倍。賣方報告用的 forward P/E 更低
# （他們拿明年預估 EPS），我們沒有預估數字，年化是最接近且不需外部資料的替代。
#
# 反向陷阱：年化會把「單季一次性業外」放大 4 倍 → 假便宜。所以一律附帶該期間的
# 業外佔比警示（3037 那季稅前 155.8 億裡有 89.2 億是業外，佔 57%）。
_ANNUALIZED_NONOP_WARN = _NONOP_QUARTER_SHARE_WARN  # 年化期間內業外佔稅前 > 30% → 標警示


def _annualized_per(conn, code: str, industry: str | None) -> dict[str, Any] | None:
    """近期年化 PER：拿最近 1 季 / 2 季的單季 EPS 年化當分母，跟 trailing TTM 對照。

    三個口徑一起回，因為它們各自的偏誤方向相反、要並排看才有意義：
      - `ttm`：近 4 季，最穩但最滯後（等同 `per_pbr_daily.per` 的口徑）
      - `q2` ：近 2 季 ×2，平滑掉單季雜訊，反應中等
      - `q1` ：最近 1 季 ×4，最即時但最容易被單季一次性損益扭曲

    EPS 在 `financials_quarterly` 是**單季值**（見 開發筆記 quirks），可直接相加。
    分母 ≤ 0（虧損）時該口徑回 None —— 負 PER 沒有解讀意義。
    """
    px = conn.execute(
        "SELECT date, close FROM price_daily WHERE code = ? ORDER BY date DESC LIMIT 1",
        (code,),
    ).fetchone()
    if not px or not px[1]:
        return None
    close_date, close = px[0], float(px[1])

    rows = conn.execute(
        """SELECT quarter_end, metric, value FROM financials_effective
           WHERE code = ? AND metric IN ('EPS', 'OperatingIncome', 'PreTaxIncome')
           ORDER BY quarter_end""",
        (code,),
    ).fetchall()
    by_q: dict[str, dict[str, float]] = {}
    for q, m, v in rows:
        by_q.setdefault(q, {})[m] = v
    # 只留有 EPS 的季（財報三表入庫時點可能不同步，balance/cash 先到不代表損益表到了）
    qs = [q for q in sorted(by_q) if by_q[q].get("EPS") is not None]
    if not qs:
        return None

    def _bucket(n: int) -> dict[str, Any] | None:
        """取最近 n 季，年化成全年 EPS 後算 PER。"""
        if len(qs) < n:
            return None
        picked = qs[-n:]
        eps_sum = sum(by_q[q]["EPS"] for q in picked)
        eps_annual = eps_sum * (4.0 / n)
        return {
            "quarters": picked,
            "eps_sum": round(eps_sum, 2),
            "eps_annualized": round(eps_annual, 2),
            # 虧損 → PER 無意義，留 None 讓前端顯示 "—"（而不是負數或無限大）
            "per": round(close / eps_annual, 1) if eps_annual > 0 else None,
        }

    # 業外佔比只看「最近一季」——q1 口徑放大最兇，警示也以它為準。
    # 金融股排除：業外/投資收益本就是其本業（比照 `_nonop_earnings`）。
    nonop_share = None
    if not _is_financial(industry):
        latest = by_q[qs[-1]]
        _, share = _nonop_split(latest.get("OperatingIncome"), latest.get("PreTaxIncome"))
        if share is not None:
            nonop_share = round(share, 3)

    return {
        "close": close,
        "close_date": close_date,
        "ttm": _bucket(4),
        "q2": _bucket(2),
        "q1": _bucket(1),
        "latest_quarter": qs[-1],
        "nonop_share": nonop_share,
        "nonop_warn": nonop_share is not None and nonop_share > _ANNUALIZED_NONOP_WARN,
    }


def score_stock(
    code: str,
    t: Thresholds,
    momentum_top25_threshold: float | None = None,
) -> dict[str, Any] | None:
    """單檔評分（不限 universe），同時回傳動能 + 核心價值 + 核心成長 + 強勢創高
    四種模式分數。

    給「即時薦股清單」頁的個股查分卡 + watchlist dashboard 用。Core-Value /
    Core-Growth 同 tag 同儕 bonus 透過 module-level cache 自動 apply（取代
    舊版 caller pass-in lookup 模式），結果跟 weekly_*_picks 完全對齊。

    `momentum_top25_threshold` 是 Core-Growth 的「動能前 25%」門檻；若 None
    會自己跑 `_compute_momentum_top25_threshold(conn)`。從 `watchlist_dashboard`
    這種 N-code 迴圈呼叫時，caller 應先算一次再傳進來，避免每次重跑 universe。

    Returns None if the stock has no price data (likely doesn't exist or too new).
    """
    conn = connect()
    try:
        # 取 industry 優先用 stock_universe（全市場、init job 季度更新、
        # 跟 weekly_core_picks 同一份來源），這樣個股查分 score_stock 跟
        # picks/core bulk 計算給出來的分數 / 同業 peer 都對得起來。
        # 沒在 universe 的（罕見）fallback 到 stock_info 的舊紀錄。
        uni = conn.execute(
            "SELECT stock_name, industry FROM stock_universe WHERE stock_id = ?",
            (code,),
        ).fetchone()
        if uni and uni[0]:
            name, industry = uni[0], uni[1]
        else:
            info = conn.execute(
                "SELECT name, industry FROM stock_info WHERE code = ?", (code,)
            ).fetchone()
            name = info[0] if info else None
            industry = info[1] if info else None

        cap_row = conn.execute(
            "SELECT market_cap FROM market_cap_snapshot "
            "WHERE stock_id = ? ORDER BY snapshot_date DESC LIMIT 1",
            (code,),
        ).fetchone()
        market_cap_yi = (
            round(cap_row[0] / 1e8, 0) if cap_row and cap_row[0] else None
        )

        today = _today()
        prices = conn.execute(
            "SELECT high, low, close, volume FROM price_daily "
            "WHERE code = ? AND date >= ? AND close IS NOT NULL ORDER BY date ASC",
            (code, (today - timedelta(days=420)).isoformat()),
        ).fetchall()
        if len(prices) < 60:
            return None

        highs = [r[0] for r in prices]
        lows = [r[1] for r in prices]
        closes = [r[2] for r in prices]
        volumes = [r[3] or 0 for r in prices]
        last_close = closes[-1]

        # bouncing
        lookback_idx = max(0, len(closes) - t.lookback_months * 21)
        window_lows = lows[lookback_idx:]
        support = min(window_lows) if window_lows else last_close
        distance_pct = (last_close - support) / support * 100
        near_support = abs(distance_pct) <= t.near_support_pct
        touch_zone = support * (1 + t.near_support_pct / 100)
        recent_touch = any(lo <= touch_zone for lo in lows[-t.bounce_lookback_days :])
        bouncing = recent_touch and len(closes) >= 2 and closes[-1] > closes[-2]

        # Revenue YoY 3M + 最新單月 YoY
        rev_rows = conn.execute(
            "SELECT year, month, revenue FROM revenue_monthly "
            "WHERE code = ? AND revenue IS NOT NULL ORDER BY year, month",
            (code,),
        ).fetchall()
        yoy_3m: float | None = None
        yoy_1m: float | None = None
        if len(rev_rows) >= 15:
            rev_map = {(y, m_): r for y, m_, r in rev_rows}
            last3 = rev_rows[-3:]
            yoys = []
            for y, m_, r in last3:
                prev = rev_map.get((y - 1, m_))
                if prev and prev > 0:
                    yoys.append((r - prev) / prev * 100)
            if yoys:
                yoy_3m = sum(yoys) / len(yoys)
        if len(rev_rows) >= 13:
            rev_map = {(y, m_): r for y, m_, r in rev_rows}
            y, m_, r = rev_rows[-1]
            prev = rev_map.get((y - 1, m_))
            if prev and prev > 0:
                yoy_1m = (r - prev) / prev * 100

        # Health
        health = _financial_health(conn, code, industry)
        roe = health["roe"] if health else None
        roa = health["roa"] if health else None
        debt_ratio = health["debt_ratio"] if health else None
        fcf = health["fcf"] if health else None
        ttm_income = health["ttm_net_income"] if health else None

        # Valuation history — 拉 3 年（core 用其中 24M 算 percentile，
        # growth 用 3 年算 mean + 1SD）
        val_rows = conn.execute(
            "SELECT date, per, pbr, dividend_yield FROM per_pbr_daily "
            "WHERE code = ? AND date >= ? ORDER BY date ASC",
            (code, (today - timedelta(days=1100)).isoformat()),
        ).fetchall()
        if val_rows:
            per_now = val_rows[-1][1]
            pbr_now = val_rows[-1][2]
            dy_now = val_rows[-1][3]
            cutoff_24m = (today - timedelta(days=760)).isoformat()
            # 過濾負 PER / PBR — 同 weekly_core_picks，避免歷史虧損日把
            # percentile 整體往右推、誤判合理估值為「便宜」。
            pers_24m = sorted(
                [v[1] for v in val_rows
                 if v[0] >= cutoff_24m and v[1] is not None and v[1] > 0]
            )
            pbrs_24m = sorted(
                [v[2] for v in val_rows
                 if v[0] >= cutoff_24m and v[2] is not None and v[2] > 0]
            )
            per_pct = _self_history_percentile(per_now, pers_24m) if per_now is not None else None
            pbr_pct = _self_history_percentile(pbr_now, pbrs_24m) if pbr_now is not None else None
            pers_3y = [v[1] for v in val_rows if v[1] is not None and v[1] > 0]
        else:
            per_now = pbr_now = dy_now = per_pct = pbr_pct = None
            pers_3y = []

        # Chips
        chips_rows = conn.execute(
            "SELECT foreign_net, trust_net, dealer_net FROM institutional_daily "
            "WHERE code = ? AND date >= ? ORDER BY date ASC",
            (code, (today - timedelta(days=35)).isoformat()),
        ).fetchall()
        recent = chips_rows[-20:]
        foreign_4w = sum((r[0] or 0) for r in recent)
        trust_4w = sum((r[1] or 0) for r in recent)
        dealer_4w = sum((r[2] or 0) for r in recent)
        total_4w = foreign_4w + trust_4w + dealer_4w

        def _streak_score_stock(idx: int) -> int:
            s = 0
            for r in reversed(chips_rows):
                v = r[idx] or 0
                if v == 0:
                    break
                if v > 0:
                    if s >= 0:
                        s += 1
                    else:
                        break
                else:
                    if s <= 0:
                        s -= 1
                    else:
                        break
            return s

        streak = _streak_score_stock(0)         # foreign
        trust_streak = _streak_score_stock(1)   # trust (給 swing 用)

        shares_row = conn.execute(
            "SELECT shares FROM shares_outstanding WHERE stock_id = ?", (code,)
        ).fetchone()
        shares = shares_row[0] if shares_row else None
        total_pct_4w = (
            total_4w / (shares / 1000) * 100 if shares and shares > 0 else None
        )

        # ── 波段回檔 (Swing/Pullback) scoring — response key 仍叫 momentum，
        #    保留向後相容；走共用 _score_momentum_for_code helper 與 weekly_picks
        #    對齊（2026-05 refactor）。score_stock 拿到的 prices/chips 是 4/3-tuple
        #    無 date，用 prices_padded_for_core / chips_padded_for_core 補 None
        #    date 變 5/4-tuple — 那兩個變數會在下面 Core-Value section 才建立，
        #    這邊先構造同樣形狀的本地版本。
        prices_padded_for_momentum = [
            (None, highs[i], lows[i], closes[i], volumes[i]) for i in range(len(closes))
        ]
        chips_padded_for_momentum = [(None, r[0] or 0, r[1] or 0, r[2] or 0) for r in chips_rows]
        momentum_payload = _score_momentum_for_code(
            conn,
            code,
            industry=industry,
            prices=prices_padded_for_momentum,
            rev_rows=rev_rows,
            chips_rows=chips_padded_for_momentum,
            t=t,
        )
        # momentum_payload 一定非 None（caller 已過 prices >= 60 gate）

        # ── Core-Value scoring (2026-05 refactor) — 走 _score_core_value_for_code
        # 共用 helper，與 weekly_core_picks 完全對齊。peer_ranks_single 用 module
        # cache（_get_peer_ranks_cached），其結果跟 picks bulk path 是同一份。
        # 把 score_stock 拿到的 4-tuple (h,l,c,v) 與 3-tuple (fn,tn,dn) 補 None
        # date 撐殼成 helper 需要的 (d,h,l,c,v) 與 (d,fn,tn,dn)。
        peer_ranks_cache = _get_peer_ranks_cached()
        prices_padded_for_core = [
            (None, highs[i], lows[i], closes[i], volumes[i]) for i in range(len(closes))
        ]
        chips_padded_for_core = [(None, r[0] or 0, r[1] or 0, r[2] or 0) for r in chips_rows]
        val_hist_for_core = val_rows  # already (date, per, pbr, dy)
        core_value_payload_inner = _score_core_value_for_code(
            conn,
            code,
            industry=industry,
            prices=prices_padded_for_core,
            rev_rows=rev_rows,
            val_hist=val_hist_for_core,
            chips_rows=chips_padded_for_core,
            peer_ranks_single=peer_ranks_cache.get(code),
        )
        core_value_payload = None
        if core_value_payload_inner is not None:
            core_value_payload = {
                "in_universe": market_cap_yi is not None and market_cap_yi >= 1000,
                **core_value_payload_inner,
            }
            # Core-Value peer_bonus — 從 module cache 取（取代舊版 caller 預算 lookup
            # pass-in 模式；自動跟 weekly_core_picks 一致）。
            cv_bonus_info = _get_core_bonus_lookup_cached().get(code)
            if cv_bonus_info and (cv_bonus_info.get("bonus") or 0) > 0:
                cv_bonus = cv_bonus_info["bonus"]
                scores = core_value_payload["scores"]
                scores["peer_bonus"] = cv_bonus
                scores["total"] = round(min(scores["total"] + cv_bonus, 100), 1)
                if cv_bonus_info.get("detail"):
                    core_value_payload["details"]["peer_bonus"] = cv_bonus_info["detail"]
                if cv_bonus_info.get("reasons"):
                    core_value_payload["reasons"]["peer_bonus"] = cv_bonus_info["reasons"]

        # ── Core-Growth scoring ──
        growth_metrics = (
            "Revenue", "GrossProfit", "OperatingIncome", "EPS",
            "IncomeAfterTaxes", "IncomeAfterTax",
            "CashFlowsFromOperatingActivities",
            "PropertyAndPlantAndEquipment",
        )
        since_fin = (today - timedelta(days=4 * 365 + 30)).isoformat()
        by_q: dict[str, dict[str, float]] = {}
        for q, m_, val in conn.execute(
            f"SELECT quarter_end, metric, value FROM financials_effective "
            f"WHERE code = ? AND quarter_end >= ? "
            f"AND metric IN ({','.join('?' * len(growth_metrics))}) "
            f"ORDER BY quarter_end",
            (code, since_fin, *growth_metrics),
        ):
            by_q.setdefault(q, {})[m_] = val

        rev_rows_full = [(y, m_, r) for y, m_, r in rev_rows]
        momentum_4w = None
        if len(closes) >= 22 and closes[-21] > 0:
            momentum_4w = (closes[-1] / closes[-21] - 1) * 100

        threshold_to_use = momentum_top25_threshold
        if threshold_to_use is None:
            threshold_to_use = _compute_momentum_top25_threshold(conn)

        # 重建 prices tuple 餵給 _score_growth_for_code / _score_breakout_for_code
        # （它們需要 (d, h, l, c, v) 形）— score_stock 拉了 high/low/close/volume，
        # date 補 None 撐殼。
        prices_padded = [
            (None, highs[i], lows[i], closes[i], volumes[i]) for i in range(len(closes))
        ]
        # 建 growth chips summary：score_stock 已經算好 streak / foreign_4w /
        # trust_4w / shares，這邊只要補上 2 週合計
        foreign_2w_sum = sum((r[0] or 0) for r in chips_rows[-10:])
        trust_2w_sum = sum((r[1] or 0) for r in chips_rows[-10:])
        chips_summary_growth = {
            "foreign_streak": streak,
            "foreign_4w": foreign_4w,
            "trust_4w": trust_4w,
            "foreign_2w": foreign_2w_sum,
            "trust_2w": trust_2w_sum,
            "foreign_4w_pct": (
                foreign_4w / (shares / 1000) * 100
                if shares and shares > 0
                else None
            ),
            "chips_2w_net": foreign_2w_sum + trust_2w_sum,
        }
        growth_payload = _score_growth_for_code(
            conn,
            code,
            industry,
            by_q,
            rev_rows_full,
            prices_padded,
            pers_3y,
            per_now,
            momentum_4w,
            threshold_to_use,
            chips_summary=chips_summary_growth,
        )
        core_growth_payload = None
        if growth_payload is not None:
            core_growth_payload = {
                "in_universe": market_cap_yi is not None and market_cap_yi >= 500,
                **growth_payload,
            }
            # Apply peer_bonus 從 module cache（取代舊版 caller 預算 lookup
            # pass-in；自動跟 weekly_growth_picks 一致）。
            cg_bonus_info = _get_growth_bonus_lookup_cached().get(code)
            if cg_bonus_info and (cg_bonus_info.get("bonus") or 0) > 0:
                bonus = cg_bonus_info["bonus"]
                scores = core_growth_payload["scores"]
                scores["peer_bonus"] = bonus
                scores["total"] = round(min(scores["total"] + bonus, 100), 1)
                if cg_bonus_info.get("detail"):
                    core_growth_payload["details"]["peer_bonus"] = cg_bonus_info["detail"]
                if cg_bonus_info.get("reasons"):
                    core_growth_payload["reasons"]["peer_bonus"] = cg_bonus_info["reasons"]

        # ── 強勢創高 scoring ──
        # chips_rows 在 score_stock 是 3-tuple (foreign, trust, dealer)；
        # _breakout_chips_summary 要 (date, fn, tn, dn) — pad None at index 0
        chips_rows_for_breakout = [(None, r[0], r[1], r[2]) for r in chips_rows]
        breakout_payload = _score_breakout_for_code(
            conn,
            code,
            industry,
            rev_rows_full,
            prices_padded,
            chips_rows_for_breakout,
        )
        breakout_full = None
        if breakout_payload is not None:
            breakout_full = {
                "in_universe": market_cap_yi is not None and market_cap_yi >= 100,
                **breakout_payload,
            }

        # ── 初升成長 scoring（小中型成長股初升段）──
        emerging_payload = _score_emerging_for_code(
            conn,
            code,
            industry,
            by_q,
            rev_rows_full,
            prices_padded,
            per_now,
            pbr_now,
            chips_rows_for_breakout,  # (date, fn, tn, dn) 4-tuple
        )
        emerging_full = None
        if emerging_payload is not None:
            emerging_full = {
                "in_universe": (
                    market_cap_yi is not None and 50 <= market_cap_yi < 500
                ),
                **emerging_payload,
            }

        # ── 現金品質 veto：severe（賺錢燒現金）→ 各模式 strong 降 watch ──
        ocf_info = _ocf_quality(conn, code)
        if ocf_info.get("level") == "severe":
            for _p in (momentum_payload, core_value_payload, core_growth_payload,
                       breakout_full, emerging_full):
                if _p and _p.get("tag") == "strong":
                    _p["tag"] = "watch"
                    _p["tag_ocf_veto"] = True

        return {
            "code": code,
            "name": name,
            "industry": industry,
            "market_cap_yi": market_cap_yi,
            "last_close": round(last_close, 2),
            "momentum": {
                "in_universe": market_cap_yi is not None and market_cap_yi >= 100,
                **momentum_payload,
            },
            # `core` 保留為 core_value 的 alias 以維持向後相容（前端尚未遷移時用）
            "core": core_value_payload,
            "core_value": core_value_payload,
            "core_growth": core_growth_payload,
            "breakout": breakout_full,
            "emerging": emerging_full,
            "cyclical": _cyclical_position(conn, code),
            "nonop": _nonop_earnings(conn, code),
            "ocf": ocf_info,
        }
    finally:
        conn.close()


def _modes_digest(score: dict[str, Any] | None) -> dict[str, Any]:
    """從 score_stock 結果抽五模式精簡 digest（tag / total / in_universe）給持股頁用。"""
    if not score:
        return {}
    out: dict[str, Any] = {}
    for mode in ("momentum", "core_value", "core_growth", "breakout", "emerging"):
        d = score.get(mode) or {}
        if not d:
            continue
        out[mode] = {
            "tag": d.get("tag"),
            "total": (d.get("scores") or {}).get("total"),
            "in_universe": d.get("in_universe"),
        }
    return out


_PORTFOLIO_OWNER_LABELS = {"self": "本人", "spouse": "配偶"}
_PORTFOLIO_OWNER_ORDER = ["self", "spouse"]


def _is_etf_code(conn, code: str) -> bool:
    """判斷是否 ETF/REIT（→ 持股頁置底、無基本面分析）。優先 stock_universe.category；
    主動式 ETF（如 00990A）可能不在 universe → fallback「代號以 00 開頭」（台股 ETF 慣例）。"""
    row = conn.execute(
        "SELECT category FROM stock_universe WHERE stock_id = ?", (code,)
    ).fetchone()
    if row and row[0]:
        return row[0] in ("etf", "reit")
    return code[:2] == "00"


def _portfolio_group_totals(holdings: list[dict[str, Any]]) -> dict[str, Any]:
    tot_mv = tot_cost_known = tot_mv_known = 0.0
    for h in holdings:
        if h["market_value"] is not None:
            tot_mv += h["market_value"]
        if h["cost"] is not None and h["market_value"] is not None:
            tot_cost_known += h["cost"]
            tot_mv_known += h["market_value"]
    total_pnl = tot_mv_known - tot_cost_known if tot_cost_known else None
    return {
        "market_value": round(tot_mv, 2),
        "cost_known": round(tot_cost_known, 2),
        "pnl": round(total_pnl, 2) if total_pnl is not None else None,
        "pnl_pct": round(total_pnl / tot_cost_known * 100.0, 2) if tot_cost_known else None,
        "count": len(holdings),
        "currency": "TWD",
    }


# 股票合計權重低於此值的 ETF 不納入穿透式曝險：它主要不是靠直接持股取得曝險
# （槓桿型用期貨，實測 00631L 股票僅 40.2%、期貨名目 4,134 億 vs 淨值 2,584 億），
# 照 PCF 的 StockWeights 攤下去會**嚴重低估**真實曝險，比不算更誤導。
LOOKTHROUGH_MIN_STOCK_WEIGHT = 60.0


def portfolio_lookthrough(owner: str | None = None, top: int = 30) -> dict[str, Any]:
    """穿透式曝險：把 ETF 拆開，算「這些錢實際上壓在哪幾檔股票」。

    直接持股 + 透過各 ETF 的間接持股合併，依總曝險排序。這是券商 App 看不到的東西 ——
    帳面上你持有 6 檔 ETF 和 9 檔個股，實際上資金高度集中在少數幾檔標的。

    **涵蓋率是這個功能的成敗關鍵**，所以一定回傳 `coverage`：只有做了 adapter 的投信
    才有 PCF，沒有的 ETF 會被完全略過。0050 光台積電就佔六成，少算一檔就會整個失真，
    因此前端必須把涵蓋率顯示出來，不能讓使用者以為看到的是全貌。

    每檔 ETF 各自取自己的 MAX(date) —— 不同投信/基金的 PCF 更新時點不同（實測同一天
    元大 00713 已標 08-03、0050 還是 07-31），要求共同日期會系統性漏掉基金。
    """
    conn = connect()
    try:
        params: list[Any] = []
        where = ""
        if owner:
            where = "WHERE owner = ?"
            params.append(owner)
        rows = conn.execute(
            f"""SELECT owner, stock_no, name, shares, et_market_value
                FROM portfolio_holdings {where}""",
            params,
        ).fetchall()
        if not rows:
            return {"owner": owner, "rows": [], "coverage": None}

        etf_flags = {r[1]: _is_etf_code(conn, r[1]) for r in rows}

        # 每檔 ETF 的最新 PCF（各自 MAX(date)）
        pcf: dict[str, dict[str, Any]] = {}
        for code in {c for c, is_etf in etf_flags.items() if is_etf}:
            p = conn.execute(
                """SELECT date, stock_weight_pct FROM etf_pcf_daily
                   WHERE etf_code = ? ORDER BY date DESC LIMIT 1""",
                (code,),
            ).fetchone()
            if not p:
                continue
            holds = conn.execute(
                """SELECT stock_no, stock_name, weight FROM etf_holdings
                   WHERE etf_code = ? AND date = ?""",
                (code, p[0]),
            ).fetchall()
            pcf[code] = {"date": p[0], "stock_weight_pct": p[1], "holdings": holds}

        names = {
            r[0]: r[1]
            for r in conn.execute("SELECT stock_id, stock_name FROM stock_universe").fetchall()
        }
    finally:
        conn.close()

    # underlying → {value, direct, via: {etf: value}}
    expo: dict[str, dict[str, Any]] = {}

    def _add(code: str, name: str | None, value: float, src: str | None) -> None:
        e = expo.setdefault(code, {"stock_no": code, "name": name, "value": 0.0,
                                   "direct": 0.0, "via": {}})
        e["value"] += value
        if src is None:
            e["direct"] += value
        else:
            e["via"][src] = e["via"].get(src, 0.0) + value
        if not e["name"] and name:
            e["name"] = name

    total_value = 0.0
    etf_total = 0.0
    etf_covered = 0.0
    skipped: list[dict[str, Any]] = []

    for _owner, code, name, _shares, mv in rows:
        mv = float(mv or 0)
        total_value += mv
        if not etf_flags.get(code):
            _add(code, name, mv, None)
            continue

        etf_total += mv
        p = pcf.get(code)
        if not p:
            skipped.append({"etf_code": code, "name": name, "market_value": mv,
                            "reason": "尚無 adapter"})
            continue
        swp = p["stock_weight_pct"]
        if swp is not None and swp < LOOKTHROUGH_MIN_STOCK_WEIGHT:
            skipped.append({"etf_code": code, "name": name, "market_value": mv,
                            "reason": f"槓桿/期貨型（股票僅 {swp:.0f}%）"})
            continue

        etf_covered += mv
        for stock_no, stock_name, weight in p["holdings"]:
            if not weight:
                continue
            _add(stock_no, stock_name or names.get(stock_no), mv * weight / 100.0, code)

    out = sorted(expo.values(), key=lambda x: -x["value"])
    for e in out:
        e["value"] = round(e["value"])
        e["direct"] = round(e["direct"])
        e["via"] = {k: round(v) for k, v in sorted(e["via"].items(), key=lambda kv: -kv[1])}
        e["pct_of_total"] = round(e["value"] / total_value * 100, 2) if total_value else None
        # 台股代號才連得到個股頁（00990A 之類的海外持股是 'AMD US' 這種外國代號）
        e["is_tw"] = bool(re.fullmatch(r"\d{4}[A-Z]?", e["stock_no"] or ""))

    return {
        "owner": owner,
        "total_value": round(total_value),
        "rows": out[:top] if top else out,
        "row_count": len(out),
        "coverage": {
            "etf_total": round(etf_total),
            "etf_covered": round(etf_covered),
            "pct": round(etf_covered / etf_total * 100, 1) if etf_total else None,
            "skipped": sorted(skipped, key=lambda x: -x["market_value"]),
        },
    }


def portfolio_overview(t: Thresholds) -> dict[str, Any]:
    """家庭持股總覽（admin/family）：依持有人分區塊，每區塊內個股在上、
    ETF 置底，每檔帶損益 + 分析疊加（五模式 tag + 風險 badge）。

    持股來自 `portfolio_holdings`（etl/sync_portfolio.py 每日從 ExpenseTracker 同步、含 owner）。
    損益用快照收盤 `et_close`（含主動式 ETF）算；分析走 `score_stock`（ETF / 資料不足回 None）。
    """
    conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT owner, stock_no, name, shares, avg_cost, et_close,
                   et_market_value, currency, as_of, synced_at
            FROM portfolio_holdings
            ORDER BY et_market_value DESC
            """
        ).fetchall()
        if not rows:
            return {"groups": [], "synced_at": None}
        mom_threshold = _compute_momentum_top25_threshold(conn)
        synced_at = rows[0][9]
        etf_flags = {r[1]: _is_etf_code(conn, r[1]) for r in rows}
    finally:
        conn.close()

    # owner → {as_of, stocks:[...], etfs:[...]}
    by_owner: dict[str, dict[str, Any]] = {}
    for (owner, stock_no, name, shares, avg_cost, et_close,
         et_mv, currency, as_of, _synced) in rows:
        market_value = (
            et_mv if et_mv is not None
            else (et_close * shares if et_close is not None else None)
        )
        cost = avg_cost * shares if avg_cost is not None else None
        pnl = (market_value - cost) if (market_value is not None and cost is not None) else None
        pnl_pct = (pnl / cost * 100.0) if (pnl is not None and cost) else None

        try:
            score = score_stock(stock_no, t, mom_threshold)
        except Exception:
            score = None

        holding = {
            "code": stock_no,
            "name": name,
            "shares": shares,
            "avg_cost": avg_cost,
            "cur_price": et_close,
            "cost": cost,
            "market_value": market_value,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "currency": currency,
            "is_etf": etf_flags.get(stock_no, False),
            "has_analysis": score is not None,
            "modes": _modes_digest(score),
            "cyclical": (score or {}).get("cyclical"),
            "nonop": (score or {}).get("nonop"),
            "ocf": (score or {}).get("ocf"),
            "market_cap_yi": (score or {}).get("market_cap"),
        }
        g = by_owner.setdefault(owner, {"as_of": as_of, "stocks": [], "etfs": []})
        (g["etfs"] if holding["is_etf"] else g["stocks"]).append(holding)

    # 排序：已知 owner 先（self → spouse），其餘照字母。組內 stocks / etfs 已是市值 desc（query order）。
    ordered = [o for o in _PORTFOLIO_OWNER_ORDER if o in by_owner]
    ordered += sorted(o for o in by_owner if o not in _PORTFOLIO_OWNER_ORDER)

    groups = []
    for owner in ordered:
        g = by_owner[owner]
        all_h = g["stocks"] + g["etfs"]
        groups.append({
            "owner": owner,
            "label": _PORTFOLIO_OWNER_LABELS.get(owner, owner),
            "as_of": g["as_of"],
            "totals": _portfolio_group_totals(all_h),
            "stocks": g["stocks"],
            "etfs": g["etfs"],
        })

    return {"groups": groups, "synced_at": synced_at}


def peers(code: str, t: Thresholds, watchlist_codes: list[str]) -> dict[str, Any] | None:
    """Find caller-supplied watchlist tickers in the same industry as `code`.

    `watchlist_codes` is the user's per-user list (passed from the client).
    Returns None if the focal code has no industry on record (e.g. ETF without
    industry, or stock_info row missing).
    """
    conn = connect()
    try:
        focal = conn.execute(
            "SELECT name, industry FROM stock_info WHERE code = ?", (code,)
        ).fetchone()
        if not focal or not focal[1]:
            return None
        industry = focal[1]

        peer_codes = []
        for c in watchlist_codes:
            if c == code:
                continue
            row = conn.execute(
                "SELECT industry FROM stock_info WHERE code = ?", (c,)
            ).fetchone()
            if row and row[0] == industry:
                peer_codes.append(c)

        results: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        for c in peer_codes:
            try:
                r = analyze(conn, c, t)
            except Exception as e:
                skipped.append({"code": c, "reason": str(e)})
                continue
            if r is None:
                skipped.append({"code": c, "reason": "not enough data"})
                continue
            results.append(r)

        return {
            "code": code,
            "industry": industry,
            "rows": results,
            "skipped": skipped,
            "total": len(results),
            "hits": sum(1 for r in results if r["signal"]),
        }
    finally:
        conn.close()


def chart_data(code: str, lookback_months: int, trend_window: int) -> dict[str, Any] | None:
    conn = connect()
    try:
        # 為了 MA60 / MA240 在 chart 起始點就有值，從更早的 close
        # 開始拉，但只**顯示**從 `since` 之後的 bars。
        since = _today() - timedelta(days=lookback_months * 31)
        # MA240 需要 240 個交易日 ≈ 340 calendar days；乘 1.8 留安全
        # 緩衝（避開連假 / 休市干擾，確保 visible_start 就有 MA240 值）
        buffer_days = 240 * 1.8
        fetch_since = since - timedelta(days=int(buffer_days))
        rows = conn.execute(
            """
            SELECT date, open, high, low, close, volume FROM price_daily
            WHERE code = ? AND date >= ? ORDER BY date ASC
            """,
            (code, fetch_since.isoformat()),
        ).fetchall()
        if not rows:
            return None

        closes_all = [r[4] for r in rows]

        def ma_series(window: int) -> list[float | None]:
            if len(closes_all) < window:
                return [None] * len(closes_all)
            return [None] * (window - 1) + _ma(closes_all, window)

        ma_5 = ma_series(5)
        ma_20 = ma_series(20)
        ma_60 = ma_series(60)
        ma_240 = ma_series(240)
        ma_trend = ma_series(trend_window)  # 給 bouncing signal 用，沿用 trend_window

        # 只回傳 since 之後的 bars（buffer 期間的 MA 已在這幾條序列裡）
        visible_start = next(
            (i for i, r in enumerate(rows) if r[0] >= since.isoformat()),
            len(rows),
        )
        visible_rows = rows[visible_start:]
        visible_closes = [r[4] for r in visible_rows]
        if not visible_rows:
            return None

        # 以「最低／最高收盤」為支撐／壓力，而非盤中 low/high。
        # 理由：圖只畫一條 close 線，盤中影線拿來當 S/R 會跟視覺對不上；
        # close 也比較貼近「市場真的願意收在那裡」的 commitment 哲學，
        # 跟系統其他 close-based 邏輯（bouncing、MA、評分）一致。
        support = min(visible_closes)
        resistance = max(visible_closes)

        bars = [
            {
                "date": r[0],
                "open": r[1],
                "high": r[2],
                "low": r[3],
                "close": r[4],
                "volume": r[5],
                "ma": ma_trend[visible_start + i],
                "ma5": ma_5[visible_start + i],
                "ma20": ma_20[visible_start + i],
                "ma60": ma_60[visible_start + i],
                "ma240": ma_240[visible_start + i],
            }
            for i, r in enumerate(visible_rows)
        ]

        return {
            "code": code,
            "support": support,
            "resistance": resistance,
            "high_6m": resistance,  # 沿用舊欄位名（前端可能還在讀）
            "last_close": visible_closes[-1],
            "last_date": visible_rows[-1][0],
            "trend_window": trend_window,
            "lookback_months": lookback_months,
            "bars": bars,
        }
    finally:
        conn.close()


def macro_snapshot() -> dict[str, Any]:
    """獨立 endpoint：給 /market 等沒 watchlist 但要顯示 macro band 的頁面用。

    跟 watchlist_dashboard 內帶的 macro 是同一份資料（共用 _macro_snapshot）。
    """
    conn = connect()
    try:
        return _macro_snapshot(conn)
    finally:
        conn.close()


def futures_sentiment(lookback_days: int = 90, contract: str = "TX") -> dict[str, Any] | None:
    """期貨三大法人 sentiment series (Tier 1，2026-05-27 上線)。

    回傳近 N 天 (contract) 的三大法人 net_volume + net_oi 時序，外加最新一日 summary。
    UI 在 macro page 顯示 OI net 折線，給使用者判讀 sentiment shift。

    重點解讀指引：
      foreign net_oi 正 = 外資期貨偏多 / 負 = 偏空（最常用 signal）
      foreign net_volume = 今日加減多少多空單（leading 短中線轉折）
      trust net_oi 大多偏多（投信長期護盤），動能變化 > 絕對值 informative
      dealer 噪音多，多為避險，不主導 sentiment

    Returns None 若 futures_daily 還沒任何資料。
    """
    conn = connect()
    try:
        since = (_today() - timedelta(days=lookback_days)).isoformat()
        rows = conn.execute(
            """SELECT date, institution, net_volume, net_oi
               FROM futures_daily
               WHERE contract = ? AND date >= ?
               ORDER BY date ASC, institution""",
            (contract, since),
        ).fetchall()
        if not rows:
            return None
        # Pivot: date → {foreign/trust/dealer: {net_volume, net_oi}}
        by_date: dict[str, dict[str, dict[str, int]]] = {}
        for d, inst, nv, noi in rows:
            by_date.setdefault(d, {})[inst] = {"net_volume": nv, "net_oi": noi}
        days_sorted = sorted(by_date.keys())

        # 期現價差 basis = TX 近月日盤收盤 − TAIEX(TWII) 現貨同日收盤。
        # 正價差(>0)=期貨溢價、實證偏多續強；逆價差(<0)=避險/恐慌需求。實證 basis 是
        # 期貨欄位裡對後續大盤報酬最有預測力的(r≈0.15，仍弱，當 context 不當擇時訊號)。
        basis_by_date: dict[str, dict[str, float | None]] = {}
        fp_rows = conn.execute(
            "SELECT date, close FROM futures_price_daily WHERE contract = ? AND date >= ?",
            (contract, since),
        ).fetchall()
        twii_rows = conn.execute(
            "SELECT date, value FROM macro_daily WHERE series = 'TWII' AND date >= ?",
            (since,),
        ).fetchall()
        twii_map = {d: v for d, v in twii_rows}
        for d, fclose in fp_rows:
            spot = twii_map.get(d)
            if fclose is not None and spot:
                b = fclose - spot
                basis_by_date[d] = {"basis": round(b, 1), "basis_pct": round(b / spot * 100, 3)}

        days = [
            {"date": d, **{k: v for k, v in by_date[d].items()},
             **(basis_by_date.get(d, {}))}
            for d in days_sorted
        ]
        # Latest day summary（前端風險 panel 可直接讀）
        latest_d = days_sorted[-1]
        latest = by_date[latest_d]
        prev_d = days_sorted[-2] if len(days_sorted) >= 2 else None
        prev = by_date[prev_d] if prev_d else {}

        def _change(inst: str, field: str) -> int | None:
            cur = latest.get(inst, {}).get(field)
            old = prev.get(inst, {}).get(field) if prev else None
            if cur is None or old is None:
                return None
            return cur - old

        # 5-trading-day window for cross-check vs 現股
        foreign_oi_5d_change: int | None = None
        if len(days_sorted) >= 6:
            cur_oi = latest.get("foreign", {}).get("net_oi")
            old_oi = by_date[days_sorted[-6]].get("foreign", {}).get("net_oi")
            if cur_oi is not None and old_oi is not None:
                foreign_oi_5d_change = cur_oi - old_oi

        # 全市場外資現股 5 日累計 net buy-sell (元) — 跟 OI 5d 對齊看期現背離。
        # 用 market_institutional_daily (FinMind 全市場每日合計 1 row) 而非舊的
        # SUM(institutional_daily)，避免被 ETL universe (681 檔、排除 ETF) 切掉
        # 導致跟全市場真實方向反向（實證 2026-05/26-27 兩天 281/262k 張 proxy 賣超
        # vs 全市場其實是 354/381 億買超 — ETF + 中小型股部位漏抓造成）。
        foreign_cash_5d_amount: int | None = None
        r = conn.execute(
            "SELECT COALESCE(SUM(foreign_net), NULL) FROM ("
            "  SELECT foreign_net FROM market_institutional_daily "
            "  WHERE date <= ? ORDER BY date DESC LIMIT 5"
            ")",
            (latest_d,),
        ).fetchone()
        if r and r[0] is not None:
            foreign_cash_5d_amount = int(r[0])

        cross_check = _classify_futures_cross_check(foreign_oi_5d_change, foreign_cash_5d_amount)

        return {
            "contract": contract,
            "lookback_days": lookback_days,
            "days": days,
            "latest_date": latest_d,
            "prev_date": prev_d,
            "summary": {
                "foreign_net_oi": latest.get("foreign", {}).get("net_oi"),
                "foreign_net_oi_change": _change("foreign", "net_oi"),
                "foreign_net_volume": latest.get("foreign", {}).get("net_volume"),
                "trust_net_oi": latest.get("trust", {}).get("net_oi"),
                "trust_net_oi_change": _change("trust", "net_oi"),
                "trust_net_volume": latest.get("trust", {}).get("net_volume"),
                "dealer_net_oi": latest.get("dealer", {}).get("net_oi"),
                "dealer_net_volume": latest.get("dealer", {}).get("net_volume"),
                "foreign_oi_5d_change": foreign_oi_5d_change,
                "foreign_cash_5d_amount": foreign_cash_5d_amount,
                "cross_check": cross_check,
                "basis": basis_by_date.get(latest_d, {}).get("basis"),
                "basis_pct": basis_by_date.get(latest_d, {}).get("basis_pct"),
                "basis_label": _classify_basis(basis_by_date.get(latest_d, {}).get("basis_pct")),
            },
        }
    finally:
        conn.close()


def etf_holdings(code: str, top: int = 0) -> dict[str, Any] | None:
    """ETF 最新 PCF 持股明細 + 對前一個 PCF 日的異動。純顯示，不影響任何 scoring。

    異動（`changes`）對**主動式 ETF** 特別有意義 —— 它的賣點就是經理人會調倉，而
    調倉只有比對兩天的 PCF 才看得出來。被動式 ETF 平常會是空的（只在成分股調整時動）。
    第一次抓的當天沒有前一日可比，`changes` 為 None。

    Returns None 若該代號沒有任何 PCF 資料（例如 adapter 還沒做的投信）。
    """
    conn = connect()
    try:
        row = conn.execute(
            """SELECT date, pcf_date, nav, total_units, stock_count, stock_weight_pct,
                      cash, cash_pct, adapter, fetched_at
               FROM etf_pcf_daily WHERE etf_code = ? ORDER BY date DESC LIMIT 1""",
            (code,),
        ).fetchone()
        if not row:
            return None
        (d, pcf_date, nav, total_units, stock_count, stock_wpct,
         cash, cash_pct, adapter, fetched_at) = row

        holdings = [
            {"stock_no": r[0], "stock_name": r[1], "weight": r[2], "shares": r[3]}
            for r in conn.execute(
                """SELECT stock_no, stock_name, weight, shares FROM etf_holdings
                   WHERE etf_code = ? AND date = ?
                   ORDER BY weight DESC NULLS LAST""",
                (code, d),
            ).fetchall()
        ]
        # 累計權重讓前端可以直接畫「前 N 大佔 X%」
        cum = 0.0
        for h in holdings:
            cum += h["weight"] or 0.0
            h["cum_weight"] = round(cum, 3)

        prev_date = conn.execute(
            "SELECT MAX(date) FROM etf_pcf_daily WHERE etf_code = ? AND date < ?", (code, d)
        ).fetchone()[0]

        changes = None
        if prev_date:
            prev = {
                r[0]: {"name": r[1], "weight": r[2], "shares": r[3]}
                for r in conn.execute(
                    "SELECT stock_no, stock_name, weight, shares FROM etf_holdings "
                    "WHERE etf_code = ? AND date = ?",
                    (code, prev_date),
                ).fetchall()
            }
            cur = {h["stock_no"]: h for h in holdings}
            added = [
                {"stock_no": c, "stock_name": cur[c]["stock_name"], "weight": cur[c]["weight"]}
                for c in cur if c not in prev
            ]
            removed = [
                {"stock_no": c, "stock_name": prev[c]["name"], "weight": prev[c]["weight"]}
                for c in prev if c not in cur
            ]
            # 只回報股數真的變動的（權重會因股價波動而變，不代表經理人動作）
            adjusted = []
            for c, h in cur.items():
                p = prev.get(c)
                if not p or p["shares"] is None or h["shares"] is None:
                    continue
                if h["shares"] != p["shares"]:
                    adjusted.append({
                        "stock_no": c, "stock_name": h["stock_name"],
                        "shares": h["shares"], "prev_shares": p["shares"],
                        "share_change": h["shares"] - p["shares"],
                        "share_change_pct": (round((h["shares"] / p["shares"] - 1) * 100, 2)
                                             if p["shares"] else None),
                        "weight": h["weight"],
                    })
            adjusted.sort(key=lambda x: abs(x["share_change"]), reverse=True)
            changes = {
                "prev_date": prev_date,
                "added": sorted(added, key=lambda x: -(x["weight"] or 0)),
                "removed": sorted(removed, key=lambda x: -(x["weight"] or 0)),
                "adjusted": adjusted,
            }

        return {
            "etf_code": code,
            "date": d,
            "pcf_date": pcf_date,
            "nav": nav,
            "total_units": total_units,
            "stock_count": stock_count,
            "stock_weight_pct": stock_wpct,
            "cash": cash,
            "cash_pct": cash_pct,
            "adapter": adapter,
            "fetched_at": fetched_at,
            "holdings": holdings[:top] if top else holdings,
            "truncated": bool(top and len(holdings) > top),
            "changes": changes,
        }
    finally:
        conn.close()


MARGIN_FLUSH_THRESHOLD = -8.0    # 20 日變化 < -8% = 徹底去槓桿
MARGIN_PARTIAL_THRESHOLD = -4.0  # -8% ~ -4% = 半吊子（歷史上最差的一桶）


def _classify_margin(chg20: float | None) -> dict[str, Any]:
    """融資餘額 20 日變化率 → 判讀。

    門檻是從 2015 起 2618 天的分桶實證讀出來的，**非單調**是重點：

        20日變化      n     fwd20     fwd60
        < -8%       118    +5.10%    +7.32%   ← 清乾淨了
        -8% ~ -4%   239    -0.30%    -0.70%   ← 全表最差
        -4% ~ 0%    768    +0.77%    +2.58%
        0% ~ +4%   1039    +1.35%    +4.84%
        +4% ~ +8%   324    +2.26%    +8.02%
        > +8%        90    +3.41%    +6.33%
        (基準)      2618    +1.42%    +4.22%

    直覺會以為「融資減越多越該買」，但半吊子的去槓桿代表**還沒殺完** —— 有人走了
    但大部分槓桿還在。只有一次清乾淨（< -8%）才是歷史上值得接的位置。

    順帶推翻兩個常見說法：融資暴增不是賣訊（> +8% 那桶優於基準）；「指數跌但融資
    不減 = 散戶不認輸 = 看空」的四象限背離框架實測沒有鑑別度（fwd20 全落在
    +0.68% ~ +1.77%），故不實作。

    caveat：20~60 日尺度的統計平均，對隔日漲跌零資訊；只在空頭有效（空頭觸發
    n=43 fwd20 +6.21% / 多頭 n=7 -0.09%）；2022 年整年失效。當方向感用，別當
    機械訊號。門檻由分桶事後讀出，有 overfit 風險。
    """
    if chg20 is None:
        return {"state": None, "label": None, "note": None}
    if chg20 < MARGIN_FLUSH_THRESHOLD:
        return {
            "state": "flush",
            "label": "徹底去槓桿",
            "note": "槓桿一次清乾淨。歷史上這區間後續 20 日平均 +5.1%（基準 +1.4%），是相對值得留意的位置。",
        }
    if chg20 < MARGIN_PARTIAL_THRESHOLD:
        return {
            "state": "partial",
            "label": "半吊子去槓桿",
            "note": "有人被洗掉但大部分槓桿還在。歷史上這是最差的一桶（後續 20 日平均 -0.3%），通常代表還沒殺完。",
        }
    if chg20 > 8:
        return {
            "state": "leveraging",
            "label": "加槓桿",
            "note": "散戶追價中。實證上不是賣訊（後續 20 日平均 +3.4%，優於基準），但槓桿水位墊高了未來的回檔幅度。",
        }
    return {
        "state": "normal",
        "label": "無明顯訊號",
        "note": "融資變化在常態區間，這個維度目前沒有可解讀的資訊。",
    }


def margin_overview(lookback_days: int = 120) -> dict[str, Any] | None:
    """全市場信用交易（融資融券）序列 + 判讀。純顯示，不影響任何 scoring。

    刻意只回「張數」版的變化率當主訊號：融資**金額** = 張數 × 股價 × 融資成數，
    是內生於指數的（指數跌 12.5%，金額自動掉，哪怕一張都沒賣），實證訊號強度也
    明顯較弱（極端桶 fwd20 +2.57% vs 張數版 +5.10%）。金額仍回傳給 UI 顯示水位，
    但不拿來判讀。

    Returns None 若 margin_daily 還沒資料。
    """
    conn = connect()
    try:
        since = (_today() - timedelta(days=lookback_days + 40)).isoformat()  # +40 暖機給 20 日變化率
        rows = conn.execute(
            """SELECT date, margin_balance, margin_balance_amt, short_balance
               FROM margin_daily WHERE date >= ? ORDER BY date ASC""",
            (since,),
        ).fetchall()
        if not rows:
            return None

        days: list[dict[str, Any]] = []
        for i, (d, mb, amt, sb) in enumerate(rows):
            chg5 = chg20 = None
            if mb:
                if i >= 5 and rows[i - 5][1]:
                    chg5 = round((mb / rows[i - 5][1] - 1) * 100, 2)
                if i >= 20 and rows[i - 20][1]:
                    chg20 = round((mb / rows[i - 20][1] - 1) * 100, 2)
            days.append({
                "date": d,
                "margin_balance": mb,
                "margin_balance_amt": amt,
                "short_balance": sb,
                # 券資比 = 融券/融資。台股急漲常靠軋空推動，券資比極低 = 沒有空單燃料。
                "short_margin_ratio": round(sb / mb * 100, 2) if mb and sb is not None else None,
                "chg5": chg5,
                "chg20": chg20,
            })

        # 水位百分位用全表（不只 lookback 視窗），否則「歷史高檔」會失真
        cutoff = days[-1]["margin_balance"]
        pct_row = conn.execute(
            "SELECT AVG(CASE WHEN margin_balance < ? THEN 1.0 ELSE 0.0 END) FROM margin_daily "
            "WHERE margin_balance IS NOT NULL",
            (cutoff,),
        ).fetchone()
        level_percentile = round(pct_row[0] * 100) if pct_row and pct_row[0] is not None else None

        latest = days[-1]
        # 只回傳使用者要求的視窗（前面多抓的 40 天只是為了算變化率）
        visible = [x for x in days if x["date"] >= (_today() - timedelta(days=lookback_days)).isoformat()]

        return {
            "lookback_days": lookback_days,
            "days": visible or days,
            "latest_date": latest["date"],
            "summary": {
                "margin_balance": latest["margin_balance"],
                "margin_balance_amt": latest["margin_balance_amt"],
                "short_balance": latest["short_balance"],
                "short_margin_ratio": latest["short_margin_ratio"],
                "chg5": latest["chg5"],
                "chg20": latest["chg20"],
                "level_percentile": level_percentile,
                **_classify_margin(latest["chg20"]),
            },
            "thresholds": {"flush": MARGIN_FLUSH_THRESHOLD, "partial": MARGIN_PARTIAL_THRESHOLD},
        }
    finally:
        conn.close()


INDEX_DEV60_DEEP = -8.0   # 距 MA60 乖離 < -8% = 深度超跌（唯一明顯偏離基準的一桶）
INDEX_DEV60_HOT = 8.0     # > +8% = 強勢乖離（實證上不是賣訊）
TURNOVER_HEAVY = 1.3      # 成交金額 ÷ 前 20 日均 > 1.3 = 放量（約 8% 的交易日）
TURNOVER_LIGHT = 0.8      # < 0.8 = 量縮（約 11% 的交易日）


def _classify_index_dev60(dev60: float | None) -> dict[str, Any]:
    """加權指數距 MA60 乖離 → 判讀。

    2015-11 起 2,670 天分桶（後續報酬平均；基準 fwd20 +1.41%／勝率 63%／fwd60 +4.47%）：

        dev60        n     fwd5    fwd20   勝率   fwd60
        < -8%        84   +1.73%  +7.58%   85%  +12.10%
        -8% ~ -4%   182   +0.03%  +1.20%   58%   +2.88%
        -4% ~ 0%    553   +0.19%  +0.06%   60%   +2.42%   ← 全表最差
        0% ~ +4%   1015   +0.22%  +1.30%   62%   +3.23%
        +4% ~ +8%   585   +0.42%  +1.79%   66%   +5.57%
        > +8%       251   +0.73%  +2.09%   66%  +10.10%

    這條均線乖離是本專案所有大盤訊號的**對照組**，而且至今沒有被任何新訊號打贏
    （寬度、外資現股、PC 比都輸，見 開發筆記「大盤 regime 訊號」）。

    兩個反直覺的地方：(a) 不是單調的 —— 剛跌破 MA60（-4%~0%）是最差的一桶，
    「跌一點就接」沒有優勢；(b) 強勢乖離不是賣訊（> +8% 優於基準）。

    caveat（跟融資同一個老問題）：< -8% 的 84 天分散在 2018/2020/2022/2024/2025/2026
    六個年份，但**觸發後 5 日最差 -16.7%** —— 極端讀數分不出「崩盤中段」與「底部」。
    20~60 日尺度的統計平均，對明天零資訊。純顯示，不影響任何 scoring。
    """
    if dev60 is None:
        return {"state": None, "label": None, "note": None}
    if dev60 < INDEX_DEV60_DEEP:
        return {
            "state": "deep",
            "label": "深度超跌",
            "note": "指數低於季線超過 8%。歷史上這區間後續 20 日平均 +7.6%、勝率 85%（基準 +1.4%／63%），"
                    "但觸發後 5 日最差曾再跌 16.7% —— 分不出是底部還是崩盤中段。",
        }
    if dev60 < 0:
        return {
            "state": "below",
            "label": "季線之下",
            "note": "指數在季線下方但未到深度超跌。歷史上這區間後續 20 日平均只有 +0.1% ~ +1.2%，"
                    "是全表最差的位置：跌得不夠深，沒有超跌反彈的優勢。",
        }
    if dev60 > INDEX_DEV60_HOT:
        return {
            "state": "hot",
            "label": "強勢乖離",
            "note": "指數高於季線超過 8%。實證上不是賣訊（後續 20 日平均 +2.1%，優於基準），"
                    "但乖離越大、回檔時的幅度也越大。",
        }
    return {
        "state": "above",
        "label": "季線之上",
        "note": "指數在季線上方的常態區間，後續報酬接近歷史基準，這個維度沒有特別的資訊。",
    }


def _classify_turnover(chg1d: float | None, ratio: float | None) -> str | None:
    """當日價量組合（純描述）。量能門檻見 TURNOVER_HEAVY / TURNOVER_LIGHT。

    量能比實證很弱（r≈+0.11，>1.4 那桶 n 僅 26），所以這裡只描述、不給方向判斷。
    """
    if chg1d is None or ratio is None:
        return None
    vol = "放量" if ratio > TURNOVER_HEAVY else "量縮" if ratio < TURNOVER_LIGHT else "量平"
    direction = "上漲" if chg1d > 0.3 else "下跌" if chg1d < -0.3 else "平盤"
    return f"{vol}{direction}"


def market_price_volume(lookback_days: int = 120) -> dict[str, Any] | None:
    """大盤價量 + 市場寬度序列。純顯示，不影響任何 scoring。

    三張表按日期併起來：加權指數（`macro_daily.TWII`，2015 起，給均線與乖離）、
    成交金額（`market_turnover_daily`，TWSE 上市，2023-08 起）、市場寬度
    （`market_breadth_daily`，2024-04 起）。以指數為主軸，另兩者缺日就給 None。

    成交金額一律配「量能比」（÷ **前** 20 日均，不含當日）：金額會隨市場規模漂移，
    原始數字跨期不可比（同 `market_institutional_daily` 的去尺度理由）。

    Returns None 若 TWII 還沒資料。
    """
    conn = connect()
    try:
        # +130 天暖機：MA60 需要 60 個交易日 ≈ 90 個日曆日，另留假期餘裕
        since = (_today() - timedelta(days=lookback_days + 130)).isoformat()
        px = conn.execute(
            "SELECT date, value FROM macro_daily WHERE series='TWII' AND date >= ? "
            "AND value IS NOT NULL ORDER BY date ASC",
            (since,),
        ).fetchall()
        if not px:
            return None
        turnover = dict(conn.execute(
            "SELECT date, turnover FROM market_turnover_daily WHERE date >= ?", (since,),
        ).fetchall())
        breadth = {
            r[0]: r[1:] for r in conn.execute(
                """SELECT date, pct_advancing, pct_above_ma20, pct_above_ma60, pct_net_new_high
                   FROM market_breadth_daily WHERE date >= ?""",
                (since,),
            ).fetchall()
        }

        closes = [v for _, v in px]
        tv_hist: list[float] = []   # 只收有成交金額的日子，算前 20 日均
        days: list[dict[str, Any]] = []
        for i, (d, close) in enumerate(px):
            ma20 = sum(closes[i - 19:i + 1]) / 20 if i >= 19 else None
            ma60 = sum(closes[i - 59:i + 1]) / 60 if i >= 59 else None
            tv = turnover.get(d)
            ratio = None
            if tv and len(tv_hist) >= 20:
                ratio = round(tv / (sum(tv_hist[-20:]) / 20), 2)
            if tv:
                tv_hist.append(tv)
            b = breadth.get(d)
            days.append({
                "date": d,
                "close": round(close, 2),
                "chg1d": round((close / closes[i - 1] - 1) * 100, 2) if i >= 1 else None,
                "ma20": round(ma20, 2) if ma20 else None,
                "ma60": round(ma60, 2) if ma60 else None,
                "dev60": round((close / ma60 - 1) * 100, 2) if ma60 else None,
                "turnover": tv,
                "turnover_ratio": ratio,
                "pct_advancing": b[0] if b else None,
                "pct_above_ma20": b[1] if b else None,
                "pct_above_ma60": b[2] if b else None,
                "pct_net_new_high": b[3] if b else None,
            })

        latest = days[-1]
        n = len(closes)

        def _chg(k: int) -> float | None:
            return round((closes[-1] / closes[-1 - k] - 1) * 100, 2) if n > k else None

        # 距 250 日高點的回檔 + dev60 的歷史百分位都用全表，不受 lookback 視窗影響
        hi_row = conn.execute(
            """SELECT MAX(value) FROM (SELECT value FROM macro_daily WHERE series='TWII'
               AND value IS NOT NULL ORDER BY date DESC LIMIT 250)"""
        ).fetchone()
        drawdown = round((closes[-1] / hi_row[0] - 1) * 100, 2) if hi_row and hi_row[0] else None

        dev60_pctl = None
        if latest["dev60"] is not None:
            allpx = [r[0] for r in conn.execute(
                "SELECT value FROM macro_daily WHERE series='TWII' AND value IS NOT NULL ORDER BY date ASC"
            ).fetchall()]
            run = sum(allpx[:60])
            below = total = 0
            for j in range(59, len(allpx)):
                if j > 59:
                    run += allpx[j] - allpx[j - 60]
                dv = (allpx[j] / (run / 60) - 1) * 100
                total += 1
                if dv < latest["dev60"]:
                    below += 1
            dev60_pctl = round(below / total * 100, 1) if total else None

        last_b = next((x for x in reversed(days) if x["pct_above_ma20"] is not None), None)
        last_t = next((x for x in reversed(days) if x["turnover"] is not None), None)
        visible_from = (_today() - timedelta(days=lookback_days)).isoformat()
        visible = [x for x in days if x["date"] >= visible_from]

        return {
            "lookback_days": lookback_days,
            "days": visible or days,
            "latest_date": latest["date"],
            "summary": {
                "close": latest["close"],
                "chg1d": latest["chg1d"],
                "chg5": _chg(5),
                "chg20": _chg(20),
                "drawdown_250d": drawdown,
                "ma20": latest["ma20"],
                "ma60": latest["ma60"],
                "dev60": latest["dev60"],
                "dev60_percentile": dev60_pctl,
                "turnover": last_t["turnover"] if last_t else None,
                "turnover_ratio": last_t["turnover_ratio"] if last_t else None,
                "turnover_date": last_t["date"] if last_t else None,
                "price_volume": _classify_turnover(
                    last_t["chg1d"], last_t["turnover_ratio"]) if last_t else None,
                "breadth_date": last_b["date"] if last_b else None,
                "pct_advancing": last_b["pct_advancing"] if last_b else None,
                "pct_above_ma20": last_b["pct_above_ma20"] if last_b else None,
                "pct_above_ma60": last_b["pct_above_ma60"] if last_b else None,
                "pct_net_new_high": last_b["pct_net_new_high"] if last_b else None,
                **_classify_index_dev60(latest["dev60"]),
            },
            "thresholds": {
                "dev60_deep": INDEX_DEV60_DEEP, "dev60_hot": INDEX_DEV60_HOT,
                "turnover_heavy": TURNOVER_HEAVY, "turnover_light": TURNOVER_LIGHT,
            },
        }
    finally:
        conn.close()


def _classify_basis(basis_pct: float | None) -> str | None:
    """期現價差判讀。門檻 ±0.2%：>0.2% 正價差(偏多)、<-0.2% 逆價差(避險)、之間平水。"""
    if basis_pct is None:
        return None
    if basis_pct > 0.2:
        return "正價差"
    if basis_pct < -0.2:
        return "逆價差"
    return "平水"


def _classify_futures_cross_check(
    oi_5d_change: int | None,
    cash_5d_amount: int | None,
) -> dict[str, Any]:
    """期貨 OI 5d 變化 × 全市場外資現股 5d 累計 → 期現 cross-check 判讀。

    為什麼：機械標籤只看當日 OI 絕對值（< -3000 = 偏空）會誤判「避險換倉」為
    真看空。期貨 OI 加深空 + 現股仍買 = 只是避險加碼、不是真看空訊號。要兩邊
    cross-check 才有 actionable interpretation。

    Thresholds:
      OI 5d change ±3000 口 — 對齊既有機械標籤門檻
      Cash 5d amount ±500 億元 — 依 2023-05~2026-05 (747 day) 實證 5d rolling
        abs median 476 億選的中庸值。47% 機率被判方向性、53% flat（兩邊都
        ambiguous 時不亂下結論）。
    """
    OI_TH = 3000
    CASH_TH = 500 * 100_000_000  # 500 億元 (raw 元 unit)

    if oi_5d_change is None or cash_5d_amount is None:
        return {"label": "—", "color": "gray", "note": "5 日窗資料不足"}

    oi_dir = (
        "add_long" if oi_5d_change > OI_TH
        else "deepen_short" if oi_5d_change < -OI_TH
        else "flat"
    )
    cash_dir = (
        "buying" if cash_5d_amount > CASH_TH
        else "selling" if cash_5d_amount < -CASH_TH
        else "flat"
    )

    if oi_dir == "deepen_short" and cash_dir == "selling":
        return {
            "label": "⚠️ 期現雙殺",
            "color": "red",
            "note": "外資期貨加空 + 現股賣超 — 真實看空訊號，考慮減碼",
        }
    if oi_dir == "deepen_short" and cash_dir == "buying":
        return {
            "label": "🟡 避險換倉",
            "color": "yellow",
            "note": "現股仍在買、期貨同步建空避險 — 不是真看空，照原計畫",
        }
    if oi_dir == "add_long" and cash_dir == "buying":
        return {
            "label": "🟢 多頭共振",
            "color": "green",
            "note": "期貨現股同步作多 — 多頭氛圍最強",
        }
    if oi_dir == "add_long" and cash_dir == "selling":
        return {
            "label": "🟡 期多現空",
            "color": "yellow",
            "note": "期貨作多但現股出貨 — 方向矛盾，少見雜訊",
        }
    if cash_dir == "selling" or oi_dir == "deepen_short":
        return {
            "label": "🟡 單邊偏空",
            "color": "yellow",
            "note": "一邊偏空、另一邊持平 — 等下一步確認",
        }
    if cash_dir == "buying" or oi_dir == "add_long":
        return {
            "label": "🟡 單邊偏多",
            "color": "yellow",
            "note": "一邊偏多、另一邊持平 — 等下一步確認",
        }
    return {"label": "🟡 中性", "color": "gray", "note": "期現雙方向都不明顯"}


FOREIGN_EXTREME_SELL_X = -30.0  # 外資 20 日累計 < -30 個平常日：歷史最低 2.4% 的日子
FOREIGN_HEAVY_SELL_X = -10.0    # < -10 個平常日：佔 26% 的日子（外資長期結構性賣超）
FOREIGN_HEAVY_BUY_X = 6.0       # > +6 個平常日：佔 24% 的日子


def _classify_foreign_flow(x20: float | None) -> dict[str, Any]:
    """外資 20 日累計買賣超（平常日倍數）→ **描述性**標籤。不是買賣訊號。

    實證（`analyze_institutional_flow.py`，2016-08 ~ 2026-11，2477 天，基準 fwd20 +1.45%）：

        外資 20 日（倍數）    n     fwd5    fwd20    fwd60   勝率20
        < -30              60   +0.99    +7.47   +16.62    68%   ← 只有 5 段行情
        -30 ~ -22         113   -0.15    +0.32    +4.45    63%   ← 全表最差
        -22 ~ -10         473   +0.08    +1.56    +5.10    66%
        -10 ~ +6         1235   ≈ 基準
        > +6              596   +0.29    +1.52    +4.65    69%

    結論比直覺保守很多：

    1. **線性預測力是零**：所有口徑（當日 / 5 日 / 20 日 / 連賣天數 / 去趨勢 z-score、
       外資 / 投信 / 自營）對 fwd5~fwd60 的 |r| 全 < 0.14。
    2. **「外資大賣」是常態不是事件**：< -10 倍佔了 26% 的日子，後續報酬與基準無差別。
       外資在台股長期結構性賣超（被動資金比重上限、ETF 換股），水位本身沒資訊 ——
       跟 `futures_daily` 外資 net_oi 是同一種結構性偏移。
    3. **「賣壓收手」沒有鑑別度**：重賣期間當日幾乎停手 vs 續賣，fwd20 +1.66% vs +1.74%。
    4. **只有最極端的尾部有東西，但樣本其實只有 5 段**：< -30 倍的 60 天擠在
       2018-10 / 2020-03 / 2022-03 / 2024-08 / 2026 五段；2022 那段後 60 日 -7.46%，
       2020-03 那段觸發後 5 日平均仍 -0.74%（還在跌）。同樣分不出「崩盤中段」與「底部」。
    5. **打不贏對照組**：這 60 天的 dev60 中位數 -7.1%，跟「指數跌破季線 8%」
       （n=84，fwd20 +7.58%，勝率 85%）高度重疊且更弱。雙重分桶下，同樣乖離時
       外資流向沒有穩定的額外資訊。

    所以這個面板的價值是**描述**（現在是誰在賣、相對它自己的常態有多極端），
    定位同融資 / 期貨 basis：context，不進 scoring、不做方向判斷。
    """
    if x20 is None:
        return {"state": None, "label": None, "note": None, "color": None}
    if x20 < FOREIGN_EXTREME_SELL_X:
        return {
            "state": "extreme_sell",
            "label": "外資極端賣超",
            "color": "red",
            "note": "20 日賣超量落在歷史最低約 2% —— 2016 年以來只出現過 5 段（2018-10、2020-03、"
                    "2022-03、2024-08、2026）。這種位置後續 20 日平均 +7.5%，但 2022 那次後 60 日 −7.5%，"
                    "2020-03 觸發後一週仍在跌：它告訴你賣壓有多極端，分不出是底部還是崩盤中段。",
        }
    if x20 < FOREIGN_HEAVY_SELL_X:
        return {
            "state": "heavy_sell",
            "label": "外資重度賣超",
            "color": "yellow",
            "note": "聽起來嚴重，但外資長期結構性賣超 —— 這個程度的讀數佔了歷史 26% 的日子，"
                    "後續 20 日報酬與基準沒有差別。當背景知識，不是訊號。",
        }
    if x20 > FOREIGN_HEAVY_BUY_X:
        return {
            "state": "heavy_buy",
            "label": "外資重度買超",
            "color": "green",
            "note": "外資連續大買。這個程度佔歷史 24% 的日子，後續 20 日 +1.5%（基準 +1.45%）—— "
                    "實證上不是加碼理由。",
        }
    return {
        "state": "normal",
        "label": "外資無明顯方向",
        "color": "gray",
        "note": "外資 20 日累計在常態區間，這個維度目前沒有可解讀的資訊。",
    }


INST_SCALE_WINDOW = 250   # 去尺度用的回看天數（約一年）
INST_SCALE_MIN_DAYS = 120  # 少於這個天數不算倍數（尺度本身不穩）


def _signed_streak(values: list[float]) -> int:
    """從最新一日往回數連續同向天數：連買回正、連賣回負、最新一日為 0 回 0。"""
    if not values:
        return 0
    last = values[-1]
    if not last:
        return 0
    sign = 1 if last > 0 else -1
    n = 0
    for v in reversed(values):
        if v and (v > 0) == (sign > 0):
            n += 1
        else:
            break
    return sign * n


def market_institutional_series(lookback_days: int = 120) -> dict[str, Any] | None:
    """全市場三大法人現股買賣超（元）序列 + 累計 / 連買連賣 / 去尺度倍數。

    給總經頁的 `InstitutionalFlowPanel`。純顯示，不影響任何 scoring。

    **為什麼要「去尺度」**：買賣超金額會隨市場規模漂移 —— 外資 |單日買賣超| 的年均
    2015 年約 58 億、2026 年約 606 億（見 `analyze_institutional_flow.py` §0）。
    所以「賣超 1,000 億」本身不能跨年比較。`*_x` 欄位 = 累計金額 ÷ 該機構自己過去
    250 個交易日 |單日買賣超| 的均值（不含當日），意思是「相當於幾個平常日的量」；
    百分位也是用這個倍數對全歷史算的。

    回傳：
      days: [{date, foreign_net, trust_net, dealer_net, total_net,   (元)
              foreign_5d, foreign_20d, trust_20d, dealer_20d,        (元，滾動累計)
              foreign_cum,                                           (元，視窗起點起累計)
              twii}]                                                 (加權指數收盤)
      summary.{foreign,trust,dealer}: {latest, sum_5d, sum_20d, streak, streak_amount,
                                       x_5d, x_20d, pct_20d}
      summary.{state,label,note,color}: 外資判讀（見 _classify_foreign_flow）
    """
    conn = connect()
    try:
        # 全表都撈：倍數的尺度要 250 天暖機、百分位要對全歷史算。一天一列，
        # 回補到 2015 也才 ~2,800 列。
        rows = conn.execute(
            """SELECT date, foreign_net, trust_net, dealer_net, total_net
               FROM market_institutional_daily ORDER BY date ASC"""
        ).fetchall()
        if not rows:
            return None
        twii = dict(conn.execute(
            "SELECT date, value FROM macro_daily WHERE series = 'TWII'"
        ).fetchall())
    finally:
        conn.close()

    dates = [r[0] for r in rows]
    series = {
        "foreign": [r[1] or 0 for r in rows],
        "trust": [r[2] or 0 for r in rows],
        "dealer": [r[3] or 0 for r in rows],
    }
    n = len(rows)

    def rolling_sum(vals: list[float], w: int) -> list[float | None]:
        out: list[float | None] = [None] * len(vals)
        acc = 0.0
        for i, v in enumerate(vals):
            acc += v
            if i >= w:
                acc -= vals[i - w]
            if i >= w - 1:
                out[i] = acc
        return out

    def scales(vals: list[float]) -> list[float | None]:
        """每日的尺度 = 過去 INST_SCALE_WINDOW 日 |單日| 均值（不含當日）。"""
        out: list[float | None] = [None] * len(vals)
        acc = 0.0
        for i in range(len(vals)):
            cnt = min(i, INST_SCALE_WINDOW)
            if cnt >= INST_SCALE_MIN_DAYS and acc > 0:
                out[i] = acc / cnt
            acc += abs(vals[i])
            if i >= INST_SCALE_WINDOW:
                acc -= abs(vals[i - INST_SCALE_WINDOW])
        return out

    roll5 = {k: rolling_sum(v, 5) for k, v in series.items()}
    roll20 = {k: rolling_sum(v, 20) for k, v in series.items()}
    scale = {k: scales(v) for k, v in series.items()}

    def mult(k: str, roll: dict[str, list[float | None]], i: int) -> float | None:
        s, sc = roll[k][i], scale[k][i]
        return round(s / sc, 2) if s is not None and sc else None

    since = (_today() - timedelta(days=lookback_days)).isoformat()
    start = next((i for i, d in enumerate(dates) if d >= since), max(0, n - 1))

    days: list[dict[str, Any]] = []
    cum = 0.0
    for i in range(start, n):
        cum += series["foreign"][i]
        days.append({
            "date": dates[i],
            "foreign_net": rows[i][1],
            "trust_net": rows[i][2],
            "dealer_net": rows[i][3],
            "total_net": rows[i][4],
            "foreign_5d": roll5["foreign"][i],
            "foreign_20d": roll20["foreign"][i],
            "trust_20d": roll20["trust"][i],
            "dealer_20d": roll20["dealer"][i],
            "foreign_cum": cum,
            "twii": twii.get(dates[i]),
        })

    last = n - 1

    def who(k: str) -> dict[str, Any]:
        vals = series[k]
        streak = _signed_streak(vals)
        x20 = mult(k, roll20, last)
        pct20 = None
        if x20 is not None:
            hist = [m for m in (mult(k, roll20, i) for i in range(n)) if m is not None]
            if hist:
                pct20 = round(sum(1 for m in hist if m < x20) / len(hist) * 100, 1)
        return {
            "latest": vals[last],
            "sum_5d": roll5[k][last],
            "sum_20d": roll20[k][last],
            "streak": streak,
            "streak_amount": sum(vals[last - abs(streak) + 1:]) if streak else 0,
            "x_1d": round(vals[last] / scale[k][last], 2) if scale[k][last] else None,
            "x_5d": mult(k, roll5, last),
            "x_20d": x20,
            "pct_20d": pct20,
            "typical_day": scale[k][last],
        }

    foreign = who("foreign")
    return {
        "lookback_days": lookback_days,
        "days": days,
        "latest_date": dates[last],
        "history_start": dates[0],
        "summary": {
            "foreign": foreign,
            "trust": who("trust"),
            "dealer": who("dealer"),
            **_classify_foreign_flow(foreign["x_20d"]),
        },
        "thresholds": {
            "extreme_sell": FOREIGN_EXTREME_SELL_X,
            "heavy_sell": FOREIGN_HEAVY_SELL_X,
            "heavy_buy": FOREIGN_HEAVY_BUY_X,
        },
    }


def macro_series(series: str, lookback_months: int) -> dict[str, Any] | None:
    """Return macro indicator series + summary stats over the lookback window."""
    conn = connect()
    try:
        since = _today() - timedelta(days=lookback_months * 31)
        rows = conn.execute(
            "SELECT date, value FROM macro_daily WHERE series = ? AND date >= ? ORDER BY date ASC",
            (series, since.isoformat()),
        ).fetchall()
        if not rows:
            return None
        days = [{"date": d, "value": v} for d, v in rows]
        values = [v for _, v in rows if v is not None]
        latest = rows[-1]
        prior = rows[-2] if len(rows) >= 2 else None
        change = (latest[1] - prior[1]) if prior else None
        return {
            "series": series,
            "days": days,
            "latest": {"date": latest[0], "value": latest[1]},
            "previous": {"date": prior[0], "value": prior[1]} if prior else None,
            "change": change,
            "min": min(values) if values else None,
            "max": max(values) if values else None,
            "mean": sum(values) / len(values) if values else None,
        }
    finally:
        conn.close()


def stock_dashboard(code: str, months: int = 36) -> dict[str, Any]:
    """戰情看板 unified array：每 row = 一個月份，含「股價/MA / 月營收/YoY/MoM / 季三率+EPS / LOCF」。

    設計動機：3 個 sub-plot 共用 syncId index 對齊，需要單一統合 array。
    backend 預組好讓前端 dumb render，不必跑 lookup 邏輯。

    Quarterly 數字只在季末月 (3/6/9/12) 該 row 有值，其他 row 為 null（前端線段斷）；
    但每 row 都有 latest_quarter_* LOCF 給 tooltip render「最近一季」用。

    Returns:
      {
        "code", "name", "industry", "as_of", "months", "is_financial",
        "rows": [{
          "date": "YYYY-MM",
          "month_end_close": float | None,
          "ma3": float | None,            # 3-month rolling
          "ma12": float | None,           # 12-month rolling
          "monthly_revenue_b": float | None,  # 億
          "yoy_3m_pct": float | None,
          "mom_pct": float | None,
          "quarterly_gm": float | None,   # % (Q 末月才有)
          "quarterly_om": float | None,   # %
          "quarterly_npm": float | None,  # %
          "quarterly_eps": float | None,
          # LOCF — 每 row 都有最近一季資訊 (給 tooltip)
          "latest_quarter_label": "2026 Q1" | None,
          "latest_quarter_gm": float | None,
          "latest_quarter_om": float | None,
          "latest_quarter_npm": float | None,
          "latest_quarter_nonop_pct": float | None,  # 業外佔稅前 %
          "latest_quarter_eps": float | None,
        }, ...]
      }
    """
    conn = connect()
    try:
        # 1. meta
        info_row = conn.execute(
            "SELECT name, industry FROM stock_info WHERE code = ?", (code,),
        ).fetchone()
        name = info_row[0] if info_row else None
        industry = info_row[1] if info_row else None
        is_financial = _is_financial(industry)

        # 2. 算 month buckets (YYYY-MM, 由舊到新)
        today = _today()
        buckets: list[str] = []
        y, m = today.year, today.month
        for _ in range(months):
            buckets.append(f"{y:04d}-{m:02d}")
            m -= 1
            if m == 0:
                m = 12
                y -= 1
        buckets.reverse()  # 舊 → 新

        # 3. month-end close + PER + PBR (price_daily / per_pbr_daily 每月最後 trading day)
        earliest = buckets[0] + "-01"
        ym_dates = conn.execute(
            """SELECT substr(date, 1, 7) AS ym, MAX(date) AS d
               FROM price_daily
               WHERE code = ? AND date >= ?
               GROUP BY ym""",
            (code, earliest),
        ).fetchall()
        ym_to_close: dict[str, float | None] = {}
        ym_to_per: dict[str, float | None] = {}
        ym_to_pbr: dict[str, float | None] = {}
        for ym, d in ym_dates:
            row = conn.execute(
                "SELECT close FROM price_daily WHERE code = ? AND date = ?",
                (code, d),
            ).fetchone()
            if row:
                ym_to_close[ym] = row[0]
            # 拿同一個月末日的 per/pbr（per_pbr_daily 不一定跟 price_daily 完全對齊，
            # 但月末日 99% case 都會有 — 仍 fallback 找 ≤ 該 d 最近的）
            pp = conn.execute(
                """SELECT per, pbr FROM per_pbr_daily
                   WHERE code = ? AND date <= ? ORDER BY date DESC LIMIT 1""",
                (code, d),
            ).fetchone()
            if pp:
                # PE/PBR ≤ 0 視為 None（虧損股 FinMind 存 0）
                ym_to_per[ym] = pp[0] if (pp[0] is not None and pp[0] > 0) else None
                ym_to_pbr[ym] = pp[1] if (pp[1] is not None and pp[1] > 0) else None

        # 4. monthly revenue (rev table)
        rev_rows = conn.execute(
            """SELECT year, month, revenue FROM revenue_monthly
               WHERE code = ? ORDER BY year ASC, month ASC""",
            (code,),
        ).fetchall()
        # 建 (year, month) -> revenue 全表（給 YoY/MoM 算）
        rev_map: dict[tuple[int, int], float | None] = {
            (yr, mo): rev for yr, mo, rev in rev_rows
        }
        ym_to_revenue: dict[str, dict[str, float | None]] = {}
        for ym in buckets:
            yr, mo = int(ym[:4]), int(ym[5:7])
            cur = rev_map.get((yr, mo))
            # YoY = (cur - prev_year_same_month) / prev_year_same_month
            prev_yr = rev_map.get((yr - 1, mo))
            yoy = None
            if cur is not None and prev_yr and prev_yr != 0:
                yoy = round((cur / prev_yr - 1) * 100, 1)
            # MoM = (cur - prev_month) / prev_month
            prev_mo_yr, prev_mo_mo = (yr, mo - 1) if mo > 1 else (yr - 1, 12)
            prev_mo = rev_map.get((prev_mo_yr, prev_mo_mo))
            mom = None
            if cur is not None and prev_mo and prev_mo != 0:
                mom = round((cur / prev_mo - 1) * 100, 1)
            ym_to_revenue[ym] = {
                "rev_b": round(cur / 1e8, 1) if cur is not None else None,
                "yoy": yoy,
                "mom": mom,
            }

        # 5. quarterly financials
        # 拿 Revenue / GrossProfit / OperatingIncome / IncomeAfterTaxes / EPS
        # 對應的 quarter_end YYYY-MM-DD → 月份 (3/6/9/12)
        q_rows = conn.execute(
            """SELECT quarter_end, metric, value FROM financials_effective
               WHERE code = ? AND metric IN ('Revenue','GrossProfit','OperatingIncome','PreTaxIncome','IncomeAfterTaxes','IncomeAfterTax','EPS')""",
            (code,),
        ).fetchall()
        # quarter_end → metric → value
        q_data: dict[str, dict[str, float]] = {}
        for qe, metric, val in q_rows:
            ym = qe[:7]  # YYYY-MM
            # 金融股 IncomeAfterTax / 工業股 IncomeAfterTaxes 都 normalize 到 net_income
            if metric == "IncomeAfterTax":
                metric = "IncomeAfterTaxes"
            q_data.setdefault(ym, {})[metric] = val

        # 對每個 quarter-end 月份算 3 率 + EPS
        # 金融股 FinMind 的 Revenue metric 不是工業意義的營業收入（是淨利息收益等），
        # 算 GM/OM/NPM 都不可比；改成全部 None，第 3 層只顯示 EPS。
        ym_to_quarterly: dict[str, dict[str, float | None]] = {}
        for ym, metrics in q_data.items():
            rev = metrics.get("Revenue")
            gp = metrics.get("GrossProfit")
            oi = metrics.get("OperatingIncome")
            ni = metrics.get("IncomeAfterTaxes")
            eps = metrics.get("EPS")
            if is_financial:
                ym_to_quarterly[ym] = {
                    "gm": None, "om": None, "npm": None, "nonop": None, "eps": eps,
                }
            else:
                _, nonop_share = _nonop_split(oi, metrics.get("PreTaxIncome"))
                ym_to_quarterly[ym] = {
                    "gm": round(gp / rev * 100, 1) if (gp is not None and rev) else None,
                    "om": round(oi / rev * 100, 1) if (oi is not None and rev) else None,
                    "npm": round(ni / rev * 100, 1) if (ni is not None and rev) else None,
                    # 業外佔稅前 %（不是佔營收）—— NPM 高於 OM 時，差額從哪來
                    "nonop": round(nonop_share * 100, 1) if nonop_share is not None else None,
                    "eps": eps,
                }

        # 6. assemble rows + 算 MA3 / MA12 rolling + LOCF
        rows: list[dict[str, Any]] = []
        close_history: list[float | None] = []   # 滾動視窗用（含 null 不算入分母）
        latest_q: dict[str, Any] = {
            "label": None, "gm": None, "om": None, "npm": None, "nonop": None, "eps": None,
        }
        for ym in buckets:
            close = ym_to_close.get(ym)
            close_history.append(close)
            # MA3 / MA12 rolling — 跳過 None
            def _rolling_avg(n: int) -> float | None:
                window = close_history[-n:]
                valid = [v for v in window if v is not None]
                if len(valid) < n // 2:  # 過半才算（避免初期 N=1 的偽 MA）
                    return None
                return round(sum(valid) / len(valid), 2)

            ma3 = _rolling_avg(3)
            ma12 = _rolling_avg(12)

            rev_info = ym_to_revenue.get(ym, {})
            q_info = ym_to_quarterly.get(ym)
            # LOCF 更新（如果這個 row 是季末月有資料）
            if q_info:
                yr, mo = int(ym[:4]), int(ym[5:7])
                q_num = {3: 1, 6: 2, 9: 3, 12: 4}.get(mo)
                if q_num:
                    latest_q = {
                        "label": f"{yr} Q{q_num}",
                        "gm": q_info["gm"],
                        "om": q_info["om"],
                        "npm": q_info["npm"],
                        "nonop": q_info["nonop"],
                        "eps": q_info["eps"],
                    }

            rows.append({
                "date": ym,
                "month_end_close": close,
                "ma3": ma3,
                "ma12": ma12,
                "monthly_revenue_b": rev_info.get("rev_b"),
                "yoy_3m_pct": rev_info.get("yoy"),
                "mom_pct": rev_info.get("mom"),
                "quarterly_gm": q_info["gm"] if q_info else None,
                "quarterly_om": q_info["om"] if q_info else None,
                "quarterly_npm": q_info["npm"] if q_info else None,
                "quarterly_eps": q_info["eps"] if q_info else None,
                "latest_quarter_label": latest_q["label"],
                "latest_quarter_gm": latest_q["gm"],
                "latest_quarter_om": latest_q["om"],
                "latest_quarter_npm": latest_q["npm"],
                "latest_quarter_nonop_pct": latest_q["nonop"],
                "latest_quarter_eps": latest_q["eps"],
                "month_end_per": ym_to_per.get(ym),
                "month_end_pbr": ym_to_pbr.get(ym),
            })

        # 7. PER percentile bands (簡化版 PE River — 視窗內固定 5 條水平線)
        per_vals = sorted(v for v in (r["month_end_per"] for r in rows) if v is not None)
        per_bands: dict[str, float | None] = {}
        if len(per_vals) >= 6:   # 至少 6 個樣本才算 percentile
            n = len(per_vals)
            for label, q in [("p10", 0.10), ("p25", 0.25), ("p50", 0.50), ("p75", 0.75), ("p90", 0.90)]:
                idx = max(0, min(n - 1, int(round(q * (n - 1)))))
                per_bands[label] = round(per_vals[idx], 2)
        else:
            for label in ["p10", "p25", "p50", "p75", "p90"]:
                per_bands[label] = None

        return {
            "code": code,
            "name": name,
            "industry": industry,
            "is_financial": is_financial,
            "as_of": today.isoformat(),
            "months": months,
            "rows": rows,
            "per_bands": per_bands,    # {"p10":..., "p25":..., ...}
        }
    finally:
        conn.close()


def picks_score_history(code: str, days: int = 60) -> dict[str, Any]:
    """個股近 N 天 4 模式評分歷史快照（給「歷史評分趨勢」panel）。

    資料來源：picks_score_history 表（etl/snapshot_picks.py 每天 daily ETL 後跑）。
    Returns:
      {
        "code": str,
        "as_of": "YYYY-MM-DD",
        "days": int,
        "series": {  # 4 個模式各 1 series
          "momentum": [{snapshot_date, total, fundamental, ..., tag, in_universe}, ...],
          "core_value": [...],
          "core_growth": [...],
          "breakout": [...],
        }
      }
    """
    conn = connect()
    try:
        since = (_today() - timedelta(days=days)).isoformat()
        rows = conn.execute(
            """SELECT snapshot_date, mode, total, fundamental, valuation, technical,
                      chips, peer_bonus, chips_bonus, tag, tag_base, in_universe
               FROM picks_score_history
               WHERE code = ? AND snapshot_date >= ?
               ORDER BY snapshot_date ASC, mode ASC""",
            (code, since),
        ).fetchall()
        series: dict[str, list[dict[str, Any]]] = {
            "momentum": [], "core_value": [], "core_growth": [], "breakout": []
        }
        for r in rows:
            mode = r[1]
            if mode not in series:
                continue
            series[mode].append({
                "snapshot_date": r[0],
                "total": r[2],
                "fundamental": r[3],
                "valuation": r[4],
                "technical": r[5],
                "chips": r[6],
                "peer_bonus": r[7],
                "chips_bonus": r[8],
                "tag": r[9],
                "tag_base": r[10],
                "in_universe": bool(r[11]),
            })
        return {
            "code": code,
            "as_of": _today().isoformat(),
            "days": days,
            "series": series,
        }
    finally:
        conn.close()


# ============================================================
# 同業擂台 (peer arena)：給定 tag 撈該族群所有股的 metrics + 算 PR
# 用途：
#   - /api/peer-arena?tag=... 新獨立頁「同業擂台」list view
#   - /api/stocks/{code}/peer-arena-detail 個股頁「同業擂台」mini-panel
# 共用底層 _gather_peer_arena_data，避免重複算 percentile。
# ============================================================

# 用來標 ★ icon 的 peer_bonus 門檻 (跟 _score_*_peer_bonus 對齊)
PEER_ARENA_BONUS_FLAGS = [
    ("momentum_king",   "族群動能王",  "rev_yoy_3m_pr", 0.90),
    ("margin_leader",   "毛利率領先",  "gm_pr",         0.83),
    ("roe_leader",      "ROE 領先",   "roe_pr",        0.83),
    ("value_anomaly",   "估值錯置",   "per_pr",        0.40),  # PER PR 越低越便宜 — 反向
]


def _gather_peer_arena_data(conn, tag: str) -> dict[str, Any]:
    """為某個 tag (Level 2 primary) 內所有股票收集 metrics + 算 percentile。

    底層共用 — 給 peer_arena() list view 跟 stock_peer_arena_detail() 個股頁用。
    Returns:
      {
        "tag": str,
        "as_of": "YYYY-MM-DD",
        "n_stocks": int,
        "rows": [{
          code, name, industry, market_cap_yi, close,
          per, pbr, dy, gm_pct, roe_pct,
          rev_yoy_3m, rev_yoy_1m, momentum_4w_pct,
          foreign_4w, trust_4w,
          # percentile rank 0..1 within tag (higher better unless noted)
          per_pr, pbr_pr,   # 反向：越低越便宜
          dy_pr, gm_pr, roe_pr, rev_yoy_3m_pr, momentum_4w_pr,
          foreign_4w_pr,
          # ★ icon flags (string list)
          bonus_flags: [...],
          bonus_count: int,
        }, ...]
      }
    """
    # 1. 取 tag 內 stocks (is_primary=1) + meta
    code_rows = conn.execute(
        """SELECT t.code, u.stock_name, u.industry, u.market
           FROM stock_tags t
           JOIN stock_universe u ON u.stock_id = t.code
           WHERE t.tag = ? AND t.is_primary = 1 AND u.category = 'common'""",
        (tag,),
    ).fetchall()
    if not code_rows:
        return {"tag": tag, "as_of": _today().isoformat(), "n_stocks": 0, "rows": []}

    codes = [r[0] for r in code_rows]
    code_meta = {r[0]: {"name": r[1], "industry": r[2], "market": r[3]} for r in code_rows}

    snap = conn.execute("SELECT MAX(snapshot_date) FROM market_cap_snapshot").fetchone()[0]
    cap_rows = conn.execute(
        f"""SELECT stock_id, market_cap, close FROM market_cap_snapshot
            WHERE snapshot_date = ? AND stock_id IN ({','.join('?' * len(codes))})""",
        (snap, *codes),
    ).fetchall() if snap else []
    cap_map = {r[0]: (r[1], r[2]) for r in cap_rows}

    # 2. PER/PBR/DY 最新（單 SQL with subquery for latest date per code）
    val_map: dict[str, tuple] = {}
    for code in codes:
        r = conn.execute(
            "SELECT per, pbr, dividend_yield FROM per_pbr_daily WHERE code = ? "
            "ORDER BY date DESC LIMIT 1",
            (code,),
        ).fetchone()
        if r:
            val_map[code] = r

    # 3. 4w momentum + close (price_daily)
    mom_map: dict[str, float | None] = {}
    last_close_map: dict[str, float | None] = {}
    for code in codes:
        prices = conn.execute(
            "SELECT date, close FROM price_daily WHERE code = ? "
            "ORDER BY date DESC LIMIT 21",
            (code,),
        ).fetchall()
        if len(prices) >= 21:
            latest = prices[0][1]
            past = prices[20][1]
            if latest and past:
                mom_map[code] = round((latest / past - 1) * 100, 2)
        if prices:
            last_close_map[code] = prices[0][1]

    # 4. chips 4w (institutional_daily)
    chips_map: dict[str, dict[str, int]] = {}
    for code in codes:
        rows = conn.execute(
            "SELECT foreign_net, trust_net FROM institutional_daily WHERE code = ? "
            "ORDER BY date DESC LIMIT 20",
            (code,),
        ).fetchall()
        if rows:
            chips_map[code] = {
                "foreign_4w": sum((r[0] or 0) for r in rows),
                "trust_4w": sum((r[1] or 0) for r in rows),
            }

    # 5. revenue YoY 3M / 1M
    rev_map: dict[str, dict[str, float | None]] = {}
    for code in codes:
        rev_map[code] = {
            "rev_yoy_3m": _avg_revenue_yoy(conn, code, 3),
            "rev_yoy_1m": _avg_revenue_yoy(conn, code, 1),
        }

    # 6. health (ROE / GM derived from financials_effective TTM)
    # 簡化版：直接取最近 4 季 IncomeAfterTaxes 和 Revenue / GrossProfit，算 TTM ROE + Q1 GM
    health_map: dict[str, dict[str, float | None]] = {}
    for code in codes:
        meta = code_meta[code]
        h = _financial_health(conn, code, meta["industry"])
        # GM 拿「毛利與營收都有值」的最新單季 —— 兩者分開各取最新會在某季只到一半
        # 時（例如重訊推算有營收、沒毛利）拿到不同季的分子分母。
        gm_row = conn.execute(
            """SELECT g.value, r.value
               FROM financials_effective g
               JOIN financials_effective r
                 ON r.code = g.code AND r.quarter_end = g.quarter_end AND r.metric = 'Revenue'
               WHERE g.code = ? AND g.metric = 'GrossProfit'
               ORDER BY g.quarter_end DESC LIMIT 1""",
            (code,),
        ).fetchone()
        gm_pct: float | None = None
        if gm_row and gm_row[0] is not None and gm_row[1]:
            gm_pct = round(gm_row[0] / gm_row[1] * 100, 2)
        health_map[code] = {
            "roe_pct": (h.get("roe") if h else None),
            "gm_pct": gm_pct,
        }

    # 7. assemble raw rows
    rows: list[dict[str, Any]] = []
    for code in codes:
        cap = cap_map.get(code, (None, None))
        cap_twd = cap[0]
        cap_yi = round(cap_twd / 1e8, 1) if cap_twd else None
        per_pbr = val_map.get(code, (None, None, None))
        chips = chips_map.get(code, {})
        rev = rev_map.get(code, {})
        health = health_map.get(code, {})
        rows.append({
            "code": code,
            "name": code_meta[code]["name"],
            "industry": code_meta[code]["industry"],
            "market_cap_yi": cap_yi,
            "close": last_close_map.get(code),
            "per": per_pbr[0],
            "pbr": per_pbr[1],
            "dy": per_pbr[2],
            "gm_pct": health.get("gm_pct"),
            "roe_pct": health.get("roe_pct"),
            "rev_yoy_3m": rev.get("rev_yoy_3m"),
            "rev_yoy_1m": rev.get("rev_yoy_1m"),
            "momentum_4w_pct": mom_map.get(code),
            "foreign_4w": chips.get("foreign_4w"),
            "trust_4w": chips.get("trust_4w"),
        })

    # 8. 算 percentile per metric within this tag (skip None)
    def _pr(metric_key: str, *, higher_better: bool = True, positive_only: bool = False) -> dict[str, float]:
        """positive_only=True → 過濾 ≤ 0（PE/PBR 等虧損股 FinMind 存 0 / 負數會誤判為「便宜」）"""
        def _ok(v):
            if v is None:
                return False
            if positive_only and v <= 0:
                return False
            return True
        vals = sorted(r[metric_key] for r in rows if _ok(r[metric_key]))
        result: dict[str, float] = {}
        if len(vals) < PEER_MIN_N:
            return result
        for r in rows:
            v = r[metric_key]
            if not _ok(v):
                continue
            pr = _percentile(v, vals)
            # higher_better: PR 高 = 排前面好；反向則 1-PR (e.g., PER 低 = 便宜)
            result[r["code"]] = pr if higher_better else (1.0 - pr)
        return result

    # PER / PBR 必須過 > 0 filter — 虧損股 FinMind 存 0，否則會誤判為最便宜
    per_pr = _pr("per", higher_better=False, positive_only=True)
    pbr_pr = _pr("pbr", higher_better=False, positive_only=True)
    dy_pr = _pr("dy", higher_better=True)
    gm_pr = _pr("gm_pct", higher_better=True)
    roe_pr = _pr("roe_pct", higher_better=True)
    yoy_pr = _pr("rev_yoy_3m", higher_better=True)
    mom_pr = _pr("momentum_4w_pct", higher_better=True)
    foreign_pr = _pr("foreign_4w", higher_better=True)

    # 9. 把 PR + bonus flags 塞回 rows
    for r in rows:
        code = r["code"]
        r["per_pr"] = per_pr.get(code)
        r["pbr_pr"] = pbr_pr.get(code)
        r["dy_pr"] = dy_pr.get(code)
        r["gm_pr"] = gm_pr.get(code)
        r["roe_pr"] = roe_pr.get(code)
        r["rev_yoy_3m_pr"] = yoy_pr.get(code)
        r["momentum_4w_pr"] = mom_pr.get(code)
        r["foreign_4w_pr"] = foreign_pr.get(code)

        # bonus flags (PER 是反向 PR：值越低越便宜 → per_pr 越高越好)
        flags: list[str] = []
        for _key, label, pr_key, threshold in PEER_ARENA_BONUS_FLAGS:
            pr = r.get(pr_key)
            if pr is None:
                continue
            # PER 用「反向 PR」（已經在 _pr() 翻轉了）所以一律 PR >= threshold
            if pr_key == "per_pr":
                # PER 反向：value_anomaly 條件是「PR < 0.40」(同業最便宜 40% 內)
                # 但 _pr 已翻轉成「越高越好」，所以這裡用 PR > 0.60 (=原始 PR < 0.40)
                if pr > (1 - threshold):
                    flags.append(label)
            else:
                if pr >= threshold:
                    flags.append(label)
        r["bonus_flags"] = flags
        r["bonus_count"] = len(flags)

    return {
        "tag": tag,
        "as_of": _today().isoformat(),
        "n_stocks": len(rows),
        "rows": rows,
    }


# 簡單 module-level cache (5 min TTL) 避免重複算同 tag
_PEER_ARENA_CACHE: dict[str, tuple[float, dict]] = {}
_PEER_ARENA_TTL = 300.0


def _gather_peer_arena_cached(conn, tag: str) -> dict[str, Any]:
    import time
    now = time.time()
    hit = _PEER_ARENA_CACHE.get(tag)
    if hit and (now - hit[0]) < _PEER_ARENA_TTL:
        return hit[1]
    data = _gather_peer_arena_data(conn, tag)
    _PEER_ARENA_CACHE[tag] = (now, data)
    return data


PEER_ARENA_SORTABLE_KEYS = {
    "market_cap_yi", "per", "pbr", "dy", "gm_pct", "roe_pct",
    "rev_yoy_3m", "rev_yoy_1m", "momentum_4w_pct", "foreign_4w", "trust_4w",
    "bonus_count",
}


def peer_arena(
    tag: str,
    sort_by: str = "bonus_count",
    sort_dir: str = "desc",
    limit: int = 50,
) -> dict[str, Any]:
    """同業擂台 list view：給定 tag → 該族群所有股票 + percentile + bonus flags。"""
    if sort_by not in PEER_ARENA_SORTABLE_KEYS:
        sort_by = "bonus_count"
    conn = connect()
    try:
        data = _gather_peer_arena_data(conn, tag)
        # nulls 排最後
        rev = (sort_dir == "desc")
        data["rows"].sort(
            key=lambda r: (r.get(sort_by) is None, -(r.get(sort_by) or 0) if rev else (r.get(sort_by) or 0)),
        )
        if limit:
            data["rows"] = data["rows"][:limit]
        data["sort_by"] = sort_by
        data["sort_dir"] = sort_dir
        return data
    finally:
        conn.close()


def stock_peer_arena_detail(code: str) -> dict[str, Any] | None:
    """個股頁「同業擂台」mini-panel：本檔在自己 tag 內的詳細排名。

    回傳含 own row + tag median (per metric) + n_in_tag。
    """
    conn = connect()
    try:
        tag_row = conn.execute(
            "SELECT tag FROM stock_tags WHERE code = ? AND is_primary = 1", (code,),
        ).fetchone()
        if not tag_row:
            return None
        tag = tag_row[0]
        data = _gather_peer_arena_cached(conn, tag)
        own = next((r for r in data["rows"] if r["code"] == code), None)
        if not own:
            return None

        # median per metric
        def _median(key: str) -> float | None:
            vals = sorted(r[key] for r in data["rows"] if r[key] is not None)
            n = len(vals)
            if n == 0:
                return None
            return vals[n // 2] if n % 2 == 1 else (vals[n // 2 - 1] + vals[n // 2]) / 2

        metrics_keys = [
            "per", "pbr", "dy", "gm_pct", "roe_pct",
            "rev_yoy_3m", "momentum_4w_pct", "foreign_4w",
        ]
        medians = {k: _median(k) for k in metrics_keys}

        # 該檔在每 metric 的「rank」(1=最好) 與 n
        def _rank(key: str, value: float | None, *, higher_better: bool = True) -> int | None:
            if value is None:
                return None
            vals = [r[key] for r in data["rows"] if r[key] is not None]
            if not vals:
                return None
            if higher_better:
                better = sum(1 for v in vals if v > value)
            else:
                better = sum(1 for v in vals if v < value)
            return better + 1

        ranks = {
            "per":              _rank("per", own["per"], higher_better=False),
            "pbr":              _rank("pbr", own["pbr"], higher_better=False),
            "dy":               _rank("dy", own["dy"]),
            "gm_pct":           _rank("gm_pct", own["gm_pct"]),
            "roe_pct":          _rank("roe_pct", own["roe_pct"]),
            "rev_yoy_3m":       _rank("rev_yoy_3m", own["rev_yoy_3m"]),
            "momentum_4w_pct":  _rank("momentum_4w_pct", own["momentum_4w_pct"]),
            "foreign_4w":       _rank("foreign_4w", own["foreign_4w"]),
        }

        return {
            "code": code,
            "tag": tag,
            "as_of": data["as_of"],
            "n_in_tag": data["n_stocks"],
            "row": own,
            "medians": medians,
            "ranks": ranks,
        }
    finally:
        conn.close()


def _latest_preliminary_financials(conn, code: str) -> dict[str, Any] | None:
    """從 announcements 拿最新 Q 報快照（regex 抽出）；FinMind 已 catch up 就回 None。

    公告快照單位：營收/毛利/營業利益/淨利皆「累計到本期止」(YTD)、千元；EPS 元。
    Q1 case YTD == single quarter，直接可比；Q2/Q3/Q4 YTD = 累計多季和。
    輸出已換算成「億」(×1000/1e8) 並算好 margin %，前端直接 render。
    """
    ann = conn.execute(
        """SELECT announce_date, prelim_period_end, prelim_revenue,
                  prelim_gross_profit, prelim_op_income, prelim_net_income,
                  prelim_eps
           FROM announcements
           WHERE stock_id = ? AND prelim_period_end IS NOT NULL
           ORDER BY prelim_period_end DESC, announce_date DESC LIMIT 1""",
        (code,),
    ).fetchone()
    if not ann:
        return None
    ann_date, period_end, rev, gp, oi, ni, eps = ann

    # 比對 FinMind 是否已 catch up
    # 用損益表錨點判斷：FinMind 先上部分欄位（只有 EPS）時，快照仍該顯示
    latest_finmind = conn.execute(
        f"SELECT MAX(quarter_end) FROM financials_quarterly "
        f"WHERE code = ? AND metric IN {INCOME_ANCHOR_SQL}", (code,),
    ).fetchone()[0]
    if latest_finmind and latest_finmind >= period_end:
        return None  # FinMind 已涵蓋此季 → 不必 surface preview

    # 千元 → 億 helper
    yi = lambda v: round(v * 1000 / 1e8, 1) if v is not None else None
    pct = lambda num, den: round(num / den * 100, 2) if num is not None and den else None
    # period_end YYYY-MM-DD → 推算季別 (用 month 判：03=Q1, 06=Q2, 09=Q3, 12=Q4/Annual)
    month = int(period_end.split("-")[1])
    q_label = {3: "Q1", 6: "H1 累計", 9: "Q1~Q3 累計", 12: "全年"}.get(month, period_end)

    return {
        "announce_date": ann_date,
        "period_end": period_end,
        "q_label": q_label,           # UI 顯示「Q1 2026」/「H1 2026 累計」等
        "is_single_q": month == 3,    # Q1 才能直接跟 FinMind single-Q 比
        "revenue_yi": yi(rev),
        "gross_profit_yi": yi(gp),
        "op_income_yi": yi(oi),
        "net_income_yi": yi(ni),
        "eps": eps,
        "gm_pct": pct(gp, rev),
        "om_pct": pct(oi, rev),
        "npm_pct": pct(ni, rev),
    }


def _foreign_holding(conn, code: str, months: int = 12) -> dict[str, Any] | None:
    """外資持股比率（foreign_shareholding）：最新比率 + 上限 + 近 20 交易日變化 + 趨勢序列。
    無資料（非 ≥100億 universe / ETL 還沒抓到）回 None — 前端不顯示 panel。"""
    since = (_today() - timedelta(days=months * 31)).isoformat()
    rows = conn.execute(
        "SELECT date, foreign_ratio, upper_limit_ratio FROM foreign_shareholding "
        "WHERE code = ? AND date >= ? AND foreign_ratio IS NOT NULL ORDER BY date ASC",
        (code, since),
    ).fetchall()
    if not rows:
        return None
    days = [{"date": d, "ratio": r} for d, r, _ in rows]
    latest_ratio = rows[-1][1]
    upper = rows[-1][2]
    # 近 ~20 交易日變化（pp）
    change_20d = None
    if len(rows) > 20:
        prev = rows[-21][1]
        if prev is not None and latest_ratio is not None:
            change_20d = round(latest_ratio - prev, 2)
    return {
        "latest_ratio": round(latest_ratio, 2) if latest_ratio is not None else None,
        "latest_date": rows[-1][0],
        "upper_limit_ratio": round(upper, 1) if upper is not None else None,
        "change_20d": change_20d,
        "days": days,
    }


def stock_detail(code: str, lookback_months: int, trend_window: int) -> dict[str, Any] | None:
    conn = connect()
    try:
        info_row = conn.execute(
            "SELECT name, industry, market, updated_at FROM stock_info WHERE code = ?",
            (code,),
        ).fetchone()
        info: dict[str, Any] | None = None
        if info_row:
            info = {
                "name": info_row[0],
                "industry": info_row[1],
                "market": info_row[2],
                "updated_at": info_row[3],
            }
        else:
            # Stocks outside the watchlist won't have stock_info. Fall back to
            # stock_universe so the detail page still shows name/industry/market.
            uni_row = conn.execute(
                "SELECT stock_name, industry, market FROM stock_universe WHERE stock_id = ?",
                (code,),
            ).fetchone()
            if uni_row:
                info = {
                    "name": uni_row[0],
                    "industry": uni_row[1],
                    "market": uni_row[2],
                    "updated_at": None,
                }

        industry = info["industry"] if info else None

        # category（common / etf / reit / preferred）給前端決定要不要掛 ETF 專屬面板
        # （持股明細 PCF）。stock_info 沒有這欄，一律從 stock_universe 取。
        if info is not None:
            cat_row = conn.execute(
                "SELECT category FROM stock_universe WHERE stock_id = ?", (code,)
            ).fetchone()
            info["category"] = cat_row[0] if cat_row else None

        cap_row = conn.execute(
            """
            SELECT market_cap, snapshot_date FROM market_cap_snapshot
            WHERE stock_id = ? ORDER BY snapshot_date DESC LIMIT 1
            """,
            (code,),
        ).fetchone()
        if cap_row and info is not None:
            info["market_cap"] = cap_row[0]
            info["market_cap_date"] = cap_row[1]
        elif info is not None:
            info["market_cap"] = None
            info["market_cap_date"] = None

        since = _today() - timedelta(days=lookback_months * 31)
        bar_rows = conn.execute(
            """
            SELECT date, open, high, low, close, volume FROM price_daily
            WHERE code = ? AND date >= ? ORDER BY date ASC
            """,
            (code, since.isoformat()),
        ).fetchall()

        price_summary = None
        if bar_rows:
            closes = [r[4] for r in bar_rows]
            lows = [r[3] for r in bar_rows]
            highs = [r[2] for r in bar_rows]
            support = min(lows)
            high_6m = max(highs)
            last_close = closes[-1]
            price_summary = {
                "last_close": last_close,
                "last_date": bar_rows[-1][0],
                "support": support,
                "support_distance_pct": (last_close - support) / support * 100,
                "high_6m": high_6m,
                "high_distance_pct": (last_close - high_6m) / high_6m * 100,
                "bar_count": len(bar_rows),
            }

        revenue_rows = conn.execute(
            "SELECT year, month, revenue FROM revenue_monthly WHERE code = ? ORDER BY year, month",
            (code,),
        ).fetchall()
        revenue_map = {(y, m): r for y, m, r in revenue_rows}
        revenue = []
        for y, m, r in revenue_rows[-12:]:
            py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
            prev_y = revenue_map.get((y - 1, m))
            prev_m = revenue_map.get((py, pm))
            revenue.append(
                {
                    "year": y,
                    "month": m,
                    "revenue": r,
                    "yoy": (r / prev_y - 1) * 100 if prev_y else None,
                    "mom": (r / prev_m - 1) * 100 if prev_m else None,
                }
            )

        quarters = [
            row[0]
            for row in conn.execute(
                """
                SELECT DISTINCT quarter_end FROM financials_quarterly
                WHERE code = ? ORDER BY quarter_end DESC LIMIT 6
                """,
                (code,),
            ).fetchall()
        ]
        quarters.reverse()
        is_financial = _is_financial(industry)
        # 個股頁季財報表：營業利益與稅後淨利之間補「業外 / 稅前」兩列 —— 不然從營益率
        # 跳到淨利率中間的落差（業外貢獻）完全看不到。工業股才有意義，金融股照舊。
        detail_metrics = list(KEY_METRICS)
        if not is_financial:
            op_idx = [k for k, _ in detail_metrics].index("OperatingIncome") + 1
            detail_metrics[op_idx:op_idx] = [("NonOperating", "業外損益"), ("PreTaxIncome", "稅前淨利")]
        metrics: dict[str, dict[str, float | None]] = {
            m: {q: None for q in quarters} for m, _ in detail_metrics
        }
        if quarters:
            # 金融股 FinMind 給 IncomeAfterTax (singular)，工業股給 IncomeAfterTaxes (plural)。
            # 一起撈回來，singular 當 plural 的 fallback。
            metric_list = [m for m, _ in detail_metrics if m != "NonOperating"] + ["IncomeAfterTax"]
            for q, metric, value in conn.execute(
                f"""
                SELECT quarter_end, metric, value FROM financials_quarterly
                WHERE code = ? AND quarter_end IN ({','.join('?' * len(quarters))})
                  AND metric IN ({','.join('?' * len(metric_list))})
                """,
                (code, *quarters, *metric_list),
            ):
                if metric == "IncomeAfterTax":
                    if metrics["IncomeAfterTaxes"].get(q) is None:
                        metrics["IncomeAfterTaxes"][q] = value
                elif metric in metrics:
                    metrics[metric][q] = value
            if "NonOperating" in metrics:
                for q in quarters:
                    metrics["NonOperating"][q], _ = _nonop_split(
                        metrics["OperatingIncome"][q], metrics["PreTaxIncome"][q]
                    )

        financials = {
            "is_financial": is_financial,
            "quarters": quarters,
            "metrics": [
                {
                    "key": key,
                    "label": label,
                    "values": [metrics[key][q] for q in quarters],
                }
                for key, label in detail_metrics
            ],
            "margins": [
                {
                    "key": key,
                    "label": label,
                    "values": [
                        (metrics[key][q] / metrics["Revenue"][q] * 100)
                        if metrics[key][q] is not None and metrics["Revenue"][q]
                        else None
                        for q in quarters
                    ],
                }
                for key, label in [
                    ("GrossProfit", "毛利率"),
                    ("OperatingIncome", "營益率"),
                    ("IncomeAfterTaxes", "淨利率"),
                ]
            ] + ([] if is_financial else [{
                # 分母是稅前淨利不是營收 —— 問的是「獲利有多少不是本業賺的」
                "key": "NonOperatingShare",
                "label": "業外佔稅前",
                "values": [
                    (lambda sh: sh * 100 if sh is not None else None)(
                        _nonop_split(metrics["OperatingIncome"][q], metrics["PreTaxIncome"][q])[1]
                    )
                    for q in quarters
                ],
            }]),
        }

        valuation_rows = conn.execute(
            """
            SELECT date, per, pbr, dividend_yield FROM per_pbr_daily
            WHERE code = ? AND date >= ? ORDER BY date ASC
            """,
            (code, since.isoformat()),
        ).fetchall()
        valuation = None
        if valuation_rows:
            pers = [r[1] for r in valuation_rows if r[1] is not None]
            pbrs = [r[2] for r in valuation_rows if r[2] is not None]
            yields = [r[3] for r in valuation_rows if r[3] is not None]
            latest = valuation_rows[-1]
            valuation = {
                "days": [
                    {"date": r[0], "per": r[1], "pbr": r[2], "dividend_yield": r[3]}
                    for r in valuation_rows
                ],
                "latest": {
                    "date": latest[0],
                    "per": latest[1],
                    "pbr": latest[2],
                    "dividend_yield": latest[3],
                },
                "range": {
                    "per_min": min(pers) if pers else None,
                    "per_max": max(pers) if pers else None,
                    "pbr_min": min(pbrs) if pbrs else None,
                    "pbr_max": max(pbrs) if pbrs else None,
                    "yield_min": min(yields) if yields else None,
                    "yield_max": max(yields) if yields else None,
                },
                "peer": _peer_valuation_stats(
                    conn, code, industry, latest[1], latest[2], latest[3]
                ),
                "annualized": _annualized_per(conn, code, industry),
            }

        health = _financial_health(conn, code, industry)

        revenue_price_chart = _revenue_price_chart(conn, code)

        chip_rows = conn.execute(
            """
            SELECT i.date, i.foreign_net, i.trust_net, i.dealer_net, i.total_net,
                   p.close
            FROM institutional_daily i
            LEFT JOIN price_daily p ON p.code = i.code AND p.date = i.date
            WHERE i.code = ? AND i.date >= ?
            ORDER BY i.date ASC
            """,
            (code, since.isoformat()),
        ).fetchall()
        institutional = None
        if chip_rows:
            days = [
                {
                    "date": r[0],
                    "foreign": r[1] or 0,
                    "trust": r[2] or 0,
                    "dealer": r[3] or 0,
                    "total": r[4] or 0,
                    "close": r[5],  # 該日收盤；無對應 price_daily row 則 None
                }
                for r in chip_rows
            ]
            recent5 = chip_rows[-5:]
            institutional = {
                "days": days,
                "summary_5d": {
                    "foreign": sum((r[1] or 0) for r in recent5),
                    "trust": sum((r[2] or 0) for r in recent5),
                    "dealer": sum((r[3] or 0) for r in recent5),
                    "total": sum((r[4] or 0) for r in recent5),
                    "window": len(recent5),
                },
                "last_date": chip_rows[-1][0],
            }

        if not info and not bar_rows and not revenue_rows and not quarters:
            return None

        tags = load_tags_for_codes(conn, [code]).get(code, {})

        return {
            "code": code,
            "info": info,
            "tags": tags,
            "price": price_summary,
            "revenue": revenue,
            "financials": financials,
            "institutional": institutional,
            "foreign_holding": _foreign_holding(conn, code),
            "valuation": valuation,
            "health": health,
            "revenue_price_chart": revenue_price_chart,
            "q_report_preview": _latest_preliminary_financials(conn, code),
            "cyclical": _cyclical_position(conn, code),
            "nonop": _nonop_earnings(conn, code),
            "ocf": _ocf_quality(conn, code),
        }
    finally:
        conn.close()


def pe_river(
    code: str,
    mode: str = "net",
    display_months: int = 60,
    history_years: int = 5,
    min_sample_days: int = 250,
) -> dict[str, Any] | None:
    """本益比 / 股價淨值比 河流圖資料。

    mode='net'        — TTM 淨利 PER（FinMind 預設）；快捷 ttm_eps = close / per。
    mode='operating'  — 本業 PE：用季度 TTM_op / TTM_net 比例調整，剝掉一次性業外。
                        公告日對齊用 ttm_net 跳動點偵測，找不到 fallback quarter_end+50 天。
    mode='pbr'        — 股價淨值比河流：BPS = close / pbr，bands = BPS × P/B 分位乘數。
                        景氣循環 / 重資產 / 虧損股的 textbook 估值工具（EPS 趨近 0 時 PE 失準）。

    通道乘數 = 近 `history_years` 年「close ÷ denom (依 mode)」P10/P25/P50/P75/P90 分位。
    為避免虧損期離群點污染分布，net/operating 過濾 PE > 80x、pbr 過濾 PB > 10x。
    當前估值超過上限時回傳 warning + suggested_mode。

    回傳 None 表示完全沒 per_pbr_daily；
    {"available": False, ...} 表示樣本不足（ETF / 長期虧損 / OperatingIncome 資料缺 / PBR 缺）。
    """
    if mode not in ("net", "operating", "pbr"):
        mode = "net"

    # 分布過濾門檻（依 mode 預設）
    max_multiplier = 10.0 if mode == "pbr" else 80.0
    valuation_label = "P/B" if mode == "pbr" else "PE"

    conn = connect()
    try:
        today = _today()
        hist_since = today - timedelta(days=history_years * 366)
        col = "v.pbr" if mode == "pbr" else "v.per"
        rows = conn.execute(
            f"""
            SELECT v.date, {col}, p.close
            FROM per_pbr_daily v
            LEFT JOIN price_daily p ON p.code = v.code AND p.date = v.date
            WHERE v.code = ? AND v.date >= ?
            ORDER BY v.date ASC
            """,
            (code, hist_since.isoformat()),
        ).fetchall()
        if not rows:
            return None

        # Operating mode：建 quarter_end → (TTM_op / TTM_net) ratio
        op_ratio_by_q: dict[str, float] = {}
        sorted_ratio_q: list[str] = []
        sorted_ratio_announce: list[str] = []
        if mode == "operating":
            q_data: dict[str, dict[str, float]] = {}
            for q, metric, val in conn.execute(
                """
                SELECT quarter_end, metric, value FROM financials_effective
                WHERE code = ? AND metric IN ('OperatingIncome','IncomeAfterTaxes','IncomeAfterTax')
                ORDER BY quarter_end
                """,
                (code,),
            ):
                q_data.setdefault(q, {})[metric] = val

            sorted_q = sorted(q_data.keys())
            for i, q in enumerate(sorted_q):
                if i < 3:
                    continue
                window = sorted_q[i - 3 : i + 1]
                ttm_op = 0.0
                ttm_net = 0.0
                ok = True
                for wq in window:
                    op_v = q_data.get(wq, {}).get("OperatingIncome")
                    net_v = q_data.get(wq, {}).get("IncomeAfterTaxes")
                    if net_v is None:
                        net_v = q_data.get(wq, {}).get("IncomeAfterTax")  # 金融股單數
                    if op_v is None or net_v is None:
                        ok = False
                        break
                    ttm_op += op_v
                    ttm_net += net_v
                # 任一缺資料 / TTM net ≤ 0 / TTM op ≤ 0 → skip（虧損 ratio 翻號沒意義）
                if ok and ttm_op > 0 and ttm_net > 0:
                    op_ratio_by_q[q] = ttm_op / ttm_net

            if not op_ratio_by_q:
                return {
                    "available": False,
                    "mode": mode,
                    "reason": "缺 OperatingIncome 或 IncomeAfterTaxes 季資料，本業 PE 河流無法計算（常見於 ETF / 金融股 / 剛上市）。",
                    "sample_count": 0,
                }

            # 公告日對齊：用 FinMind PER 的 ttm_net 實際跳動日當切換點，避免 ratio 跟 ttm_net 錯位
            # 對每個 quarter Q，在 [Q+30, Q+95] 窗找 ttm_net 最大 |jump|；找不到 fallback Q+50
            ttm_net_by_date: dict[str, float] = {}
            for d, per, close in rows:
                if per is not None and per > 0 and close is not None:
                    ttm_net_by_date[d] = close / per
            sorted_dates = sorted(ttm_net_by_date.keys())

            def _detect_announce(q_end: str) -> str:
                q_d = date.fromisoformat(q_end)
                win_lo = (q_d + timedelta(days=30)).isoformat()
                win_hi = (q_d + timedelta(days=95)).isoformat()
                best_date: str | None = None
                best_jump = 0.0
                prev: float | None = None
                for d in sorted_dates:
                    if d < win_lo:
                        prev = ttm_net_by_date[d]
                        continue
                    if d > win_hi:
                        break
                    cur = ttm_net_by_date[d]
                    if prev is not None and prev > 0:
                        jp = abs(cur - prev) / prev
                        if jp > best_jump:
                            best_jump = jp
                            best_date = d
                    prev = cur
                if best_date and best_jump >= 0.005:
                    return best_date
                return (q_d + timedelta(days=50)).isoformat()  # fallback

            sorted_ratio_q = sorted(op_ratio_by_q.keys())
            sorted_ratio_announce = [_detect_announce(q) for q in sorted_ratio_q]

        def _ratio_at(date_str: str) -> float | None:
            # 線性掃描（季數 < 50）：找最大 announce <= date_str 的 quarter
            best: str | None = None
            for q, ann in zip(sorted_ratio_q, sorted_ratio_announce):
                if ann <= date_str:
                    best = q
                else:
                    break
            return op_ratio_by_q[best] if best else None

        # 算每日 denom（依 mode）
        # net      : denom = close / per         (TTM EPS)
        # operating: denom = (close / per) * ratio (TTM op EPS)
        # pbr      : denom = close / pbr         (BPS)
        per_day: list[tuple[str, float, float, float]] = []  # (date, close, valuation, denom)
        for d, val, close in rows:
            if val is None or val <= 0 or close is None:
                continue
            denom = close / val
            if mode == "operating":
                ratio = _ratio_at(d)
                if ratio is None or ratio <= 0:
                    continue
                denom = denom * ratio
            if denom <= 0:
                continue
            per_day.append((d, close, val, denom))

        if len(per_day) < min_sample_days:
            mode_hint = {
                "operating": "本業 PE 河流需 OperatingIncome 充足歷史。",
                "pbr": "PBR 河流需 pbr 充足歷史（金融股 / 剛上市可能缺）。",
            }.get(mode, "ETF / 長期虧損 / 剛上市的股票無法繪製本益比河流圖。")
            # 跟下面 80x 護欄分支保持一致：net/operating 失敗時建議切到 PBR
            # （長期虧損股 per 多半 NULL/負值，根本進不到 80x 濾網就先卡這關，
            #  少了 suggested_mode 前端無法自動切，2344 就是這個 case）
            suggest = "pbr" if mode != "pbr" else None
            tail = "建議切換至「淨值 PBR」模式（景氣循環 / 重資產股的 textbook 工具）。" if suggest else ""
            return {
                "available": False,
                "mode": mode,
                "reason": f"歷史樣本不足（{len(per_day)} 天 < {min_sample_days} 天）。{mode_hint}{tail}",
                "sample_count": len(per_day),
                "suggested_mode": suggest,
            }

        # 分布過濾：排除虧損期 / 接近虧損的離群點（PE > 80x 或 PB > 10x）
        # 否則 ttm_eps 趨近 0 時 close/ttm_eps 飆到上千，會把 P90 拉爆、河道失準
        multipliers_pop_full = [c / dn for (_d, c, _p, dn) in per_day]
        multipliers_pop = sorted(m for m in multipliers_pop_full if 0 < m <= max_multiplier)
        filtered_out_count = len(multipliers_pop_full) - len(multipliers_pop)

        if len(multipliers_pop) < min_sample_days:
            suggest = "pbr" if mode != "pbr" else None
            tail = "建議切換至「淨值 PBR」模式（景氣循環 / 重資產股的 textbook 工具）。" if suggest else ""
            return {
                "available": False,
                "mode": mode,
                "reason": (
                    f"{valuation_label} ≤ {max_multiplier:.0f}x 樣本不足（{len(multipliers_pop)} 天 < {min_sample_days} 天）。"
                    f"可能是長期虧損或循環股獲利低點期，{valuation_label} 河流圖此時失準。{tail}"
                ),
                "sample_count": len(multipliers_pop),
                "suggested_mode": suggest,
            }

        multipliers = {
            "p10": _quantile(multipliers_pop, 0.10),
            "p25": _quantile(multipliers_pop, 0.25),
            "p50": _quantile(multipliers_pop, 0.50),
            "p75": _quantile(multipliers_pop, 0.75),
            "p90": _quantile(multipliers_pop, 0.90),
        }

        display_since_iso = (today - timedelta(days=display_months * 31)).isoformat()
        denom_map: dict[str, float] = {d: dn for (d, _c, _v, dn) in per_day}
        days: list[dict[str, Any]] = []
        ttm_series: list[tuple[str, float]] = []  # for cliff detection (denom series)
        for d, val, close in rows:
            if d < display_since_iso:
                continue
            denom = denom_map.get(d)
            if denom is None or close is None:
                days.append({"date": d, "close": close, "per": val, "lines": None})
            else:
                ttm_series.append((d, denom))
                days.append({
                    "date": d,
                    "close": close,
                    "per": val,  # 對 pbr mode 來說這個欄位實為 pbr 值；前端依 mode 顯示
                    "lines": {k: denom * v for k, v in multipliers.items()},
                })

        # Cliff 偵測：ttm_eps 連兩日跳動 ≥ 3% → 視為公告（一般日波動 < 0.1%）
        def _season_from_month(month: int) -> str:
            if 4 <= month <= 6: return "Q1"
            if 7 <= month <= 9: return "Q2"
            if 10 <= month <= 12: return "Q3"
            if 1 <= month <= 3: return "Q4/年報"
            return "公告"

        cliffs: list[dict[str, Any]] = []
        for i in range(1, len(ttm_series)):
            d_prev, e_prev = ttm_series[i - 1]
            d_curr, e_curr = ttm_series[i]
            if e_prev <= 0:
                continue
            jump_pct = (e_curr - e_prev) / e_prev * 100
            if abs(jump_pct) >= 3.0:
                m = date.fromisoformat(d_curr).month
                cliffs.append({
                    "date": d_curr,
                    "ttm_eps_before": round(e_prev, 4),
                    "ttm_eps_after": round(e_curr, 4),
                    "jump_pct": round(jump_pct, 2),
                    "season": _season_from_month(m),
                })

        # 警示：當前估值超過分布上限 → mode 已不適用，建議切換
        warning: dict[str, Any] | None = None
        if per_day:
            _d, last_close, _v, last_denom = per_day[-1]
            current_multiplier = last_close / last_denom if last_denom > 0 else None
            if current_multiplier is not None and current_multiplier > max_multiplier:
                if mode == "pbr":
                    warning = {
                        "reason": f"當前 P/B = {current_multiplier:.1f}x 超過分布上限 {max_multiplier:.0f}x，淨值角度估值已極端高。",
                        "current_multiplier": round(current_multiplier, 1),
                        "max_in_distribution": max_multiplier,
                        "suggested_mode": None,
                    }
                else:
                    warning = {
                        "reason": (
                            f"當前 PE = {current_multiplier:.0f}x 遠超分布上限 {max_multiplier:.0f}x —— "
                            "公司目前處於獲利低點，PE 河流圖右半段會塌陷失準。建議切換至「淨值 PBR」模式看真實估值。"
                        ),
                        "current_multiplier": round(current_multiplier, 0),
                        "max_in_distribution": max_multiplier,
                        "suggested_mode": "pbr",
                    }

        return {
            "available": True,
            "mode": mode,
            "multipliers": multipliers,
            "days": days,
            "cliffs": cliffs,
            "sample_count": len(per_day),
            "filtered_out_count": filtered_out_count,
            "max_multiplier": max_multiplier,
            "warning": warning,
            "history_years": history_years,
            "display_months": display_months,
        }
    finally:
        conn.close()


def etl_runs(
    limit: int = 100,
    job: str | None = None,
    status: str | None = None,
    since: str | None = None,
) -> dict[str, Any]:
    """Query etl_runs table with optional filters."""
    import json as _json

    conn = connect()
    try:
        clauses = []
        params: list[Any] = []
        if job:
            clauses.append("job_name = ?")
            params.append(job)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if since:
            clauses.append("started_at >= ?")
            params.append(since)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT id, job_name, source, triggered_by, started_at, finished_at, "
            "duration_sec, status, returncode, args, rows_inserted, "
            "codes_attempted, codes_succeeded, codes_failed, codes_skipped, "
            "failed_codes, finmind_calls, finmind_waits, error_msg, llm_usage "
            f"FROM etl_runs{where} ORDER BY started_at DESC LIMIT ?"
        )
        rows = conn.execute(sql, (*params, limit)).fetchall()
        out = []
        for r in rows:
            failed = None
            if r[15]:
                try:
                    failed = _json.loads(r[15])
                except Exception:
                    failed = None
            out.append(
                {
                    "id": r[0],
                    "job_name": r[1],
                    "source": r[2],
                    "triggered_by": r[3],
                    "started_at": r[4],
                    "finished_at": r[5],
                    "duration_sec": r[6],
                    "status": r[7],
                    "returncode": r[8],
                    "args": r[9],
                    "rows_inserted": r[10],
                    "codes_attempted": r[11],
                    "codes_succeeded": r[12],
                    "codes_failed": r[13],
                    "codes_skipped": r[14],
                    "failed_codes": failed,
                    "finmind_calls": r[16],
                    "finmind_waits": r[17],
                    "error_msg": r[18],
                    # LLM provider 用量（2026-09）：{"primary": ..., "calls": {...}}。
                    # 鏈上所有 provider 都會列出（沒用到的是 0）—— 前端據此標出
                    # 「主用 provider 0 次、整批被備援接走」的靜默降級。
                    "llm_usage": _json.loads(r[19]) if r[19] else None,
                }
            )
        total = conn.execute("SELECT COUNT(*) FROM etl_runs").fetchone()[0]
        return {"rows": out, "total": total, "limit": limit}
    finally:
        conn.close()


def data_freshness() -> dict[str, Any]:
    """Latest date for each main data table + days ago.

    `cadence` 標示這個表預期的更新頻率，前端用來決定要不要把 days_ago
    當 alarm（quarterly 表的 latest 日期幾個月才會動一次，不該標紅）。
    """
    today = _today()
    # (table, date_col, code_col, cadence)
    specs = [
        ("price_daily", "date", "code", "daily"),
        ("institutional_daily", "date", "code", "daily"),
        ("per_pbr_daily", "date", "code", "daily"),
        ("macro_daily", "date", "series", "daily"),
        ("announcements", "announce_date", "stock_id", "daily"),
        ("market_cap_snapshot", "snapshot_date", "stock_id", "weekly"),
        ("revenue_monthly", None, "code", "monthly"),
        ("financials_quarterly", "quarter_end", "code", "quarterly"),
        ("stock_universe", "snapshot_date", "stock_id", "quarterly"),
        ("shares_outstanding", "updated_at", "stock_id", "quarterly"),
        ("stock_info", "updated_at", "code", "quarterly"),
    ]

    conn = connect()
    try:
        out = []
        for table, date_col, code_col, cadence in specs:
            try:
                if table == "revenue_monthly":
                    row = conn.execute(
                        "SELECT printf('%04d-%02d', MAX(year * 12 + month) / 12, "
                        "((MAX(year * 12 + month) - 1) % 12) + 1), "
                        "COUNT(DISTINCT code), COUNT(*) FROM revenue_monthly"
                    ).fetchone()
                    latest = row[0]
                    distinct_codes = row[1]
                    total_rows = row[2]
                else:
                    row = conn.execute(
                        f"SELECT MAX({date_col}) FROM {table}"
                    ).fetchone()
                    latest = row[0]
                    distinct_codes = conn.execute(
                        f"SELECT COUNT(DISTINCT {code_col}) FROM {table} "
                        f"WHERE {date_col} = (SELECT MAX({date_col}) FROM {table})"
                    ).fetchone()[0]
                    total_rows = conn.execute(
                        f"SELECT COUNT(*) FROM {table}"
                    ).fetchone()[0]
                days_ago = None
                if latest and len(latest) >= 10 and latest[4] == "-":
                    try:
                        d = date.fromisoformat(latest[:10])
                        days_ago = (today - d).days
                    except Exception:
                        pass
                out.append(
                    {
                        "table": table,
                        "cadence": cadence,
                        "latest": latest,
                        "days_ago": days_ago,
                        "codes_on_latest": distinct_codes,
                        "total_rows": total_rows,
                    }
                )
            except Exception as e:
                out.append({"table": table, "cadence": cadence, "error": str(e)})
        return {"tables": out, "computed_at": today.isoformat()}
    finally:
        conn.close()


def universe() -> dict[str, Any]:
    """Full stock_universe list, used by the frontend search box."""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT stock_id, stock_name, industry, market, category "
            "FROM stock_universe ORDER BY stock_id"
        ).fetchall()
        return {
            "rows": [
                {
                    "stock_id": r[0],
                    "stock_name": r[1],
                    "industry": r[2],
                    "market": r[3],
                    "category": r[4],
                }
                for r in rows
            ],
            "total": len(rows),
        }
    finally:
        conn.close()


def market_scan(
    min_cap_yi: float = 100,
    market: str | None = None,
    industry: str | None = None,
    tag: str | None = None,
    tag_group: str | None = None,
    tag_l3: str | None = None,
) -> dict[str, Any]:
    """List common-category stocks with latest market cap, augmented with the
    count of MOPS announcements on the latest announcement date.

    `min_cap_yi` is in 億 (1e8 TWD). Rows with NULL market_cap are excluded
    when `min_cap_yi > 0`.

    Tag 系統三層 filter（皆可單獨使用，多個一起用走 AND）：

    - `tag_group` (Level 1 大類, e.g. "半導體"): 篩 stock_tags primary 在
      該 group_name 下的全部子產業（半導體_IC設計 + 晶圓代工 + 封測...）
    - `tag` (Level 2 子產業, e.g. "散熱"): 篩 stock_tags primary 是此 tag
      的個股；當 `tag` 設定時 `tag_group` 會被忽略（tag 已蘊含 group）
    - `tag_l3` (Level 3 概念股, e.g. "AI伺服器"): 橫切篩 stock_tags Level 3
      帶此 tag 的個股，可跨子產業（散熱 + ABF載板 + 伺服器ODM 都會被納入）

    `industry` (FinMind 粗產業) 是 legacy filter，跟上面三個 AND 並用。
    """
    min_cap_twd = min_cap_yi * 1e8
    conn = connect()
    try:
        snap_row = conn.execute(
            "SELECT MAX(snapshot_date) FROM market_cap_snapshot"
        ).fetchone()
        snapshot_date = snap_row[0] if snap_row else None
        news_row = conn.execute(
            "SELECT MAX(announce_date) FROM announcements"
        ).fetchone()
        news_date = news_row[0] if news_row else None

        filters_echo = {
            "min_cap_yi": min_cap_yi, "market": market, "industry": industry,
            "tag": tag, "tag_group": tag_group, "tag_l3": tag_l3,
        }
        if snapshot_date is None:
            return {
                "snapshot_date": None,
                "news_date": news_date,
                "filters": filters_echo,
                "rows": [],
                "total": 0,
            }

        where = ["m.snapshot_date = ?", "u.category = 'common'", "m.market_cap >= ?"]
        params: list[Any] = [snapshot_date, min_cap_twd]
        if market:
            where.append("u.market = ?")
            params.append(market)
        if industry:
            where.append("u.industry = ?")
            params.append(industry)
        if tag:
            # Level 2 細到底，蘊含 group → 忽略 tag_group
            where.append(
                "u.stock_id IN (SELECT code FROM stock_tags "
                "WHERE is_primary = 1 AND tag = ?)"
            )
            params.append(tag)
        elif tag_group:
            # Level 1 大類：join tag_vocabulary 找所有 level=2 屬該 group 的 tag
            where.append(
                "u.stock_id IN (SELECT t.code FROM stock_tags t "
                "JOIN tag_vocabulary v ON v.tag = t.tag "
                "WHERE t.is_primary = 1 AND v.level = 2 AND v.group_name = ?)"
            )
            params.append(tag_group)
        if tag_l3:
            # Level 3 橫切：拿著該 concept tag 的個股（is_primary=0），跨子產業
            where.append(
                "u.stock_id IN (SELECT code FROM stock_tags "
                "WHERE is_primary = 0 AND tag = ?)"
            )
            params.append(tag_l3)

        sql = f"""
            SELECT u.stock_id, u.stock_name, u.industry, u.market,
                   m.close, m.market_cap
            FROM market_cap_snapshot m
            JOIN stock_universe u USING (stock_id)
            WHERE {' AND '.join(where)}
            ORDER BY m.market_cap DESC
        """
        rows = conn.execute(sql, params).fetchall()

        news_by_code: dict[str, dict[str, Any]] = {}
        if news_date:
            ann_rows = conn.execute(
                """
                SELECT stock_id, announce_time, subject, serial_number,
                       mops_seq_no, mops_spoke_time
                FROM announcements
                WHERE announce_date = ?
                ORDER BY announce_time DESC
                """,
                (news_date,),
            ).fetchall()
            for sid, t_, subj, serial, seq_no, spoke_time in ann_rows:
                slot = news_by_code.setdefault(
                    sid,
                    {
                        "count": 0, "latest_subject": None, "latest_time": None,
                        "latest_serial": None, "latest_mops_seq_no": None,
                        "latest_mops_spoke_time": None,
                    },
                )
                slot["count"] += 1
                if slot["latest_subject"] is None:
                    slot["latest_subject"] = subj
                    slot["latest_time"] = t_
                    slot["latest_serial"] = serial
                    slot["latest_mops_seq_no"] = seq_no
                    slot["latest_mops_spoke_time"] = spoke_time

        from etl.update_announcement_content import _market_to_typek as _typek_for_link
        out_rows = []
        for sid, name, ind, mkt, close_, cap in rows:
            slot = news_by_code.get(sid, {})
            mops_url = None
            seq_no = slot.get("latest_mops_seq_no")
            spoke_time = slot.get("latest_mops_spoke_time")
            if seq_no is not None and spoke_time:
                mops_url = _build_mops_url(
                    code=sid, typek=_typek_for_link(mkt), announce_date=news_date,
                    seq_no=seq_no, spoke_time=spoke_time,
                )
            out_rows.append({
                "stock_id": sid,
                "stock_name": name,
                "industry": ind,
                "market": mkt,
                "close": close_,
                "market_cap": cap,
                "market_cap_yi": round(cap / 1e8, 1) if cap else None,
                "news_count": slot.get("count", 0),
                "latest_subject": slot.get("latest_subject"),
                "latest_news_time": slot.get("latest_time"),
                "latest_serial": slot.get("latest_serial"),
                "latest_mops_url": mops_url,
            })

        _attach_tags(conn, out_rows, code_key="stock_id")

        return {
            "snapshot_date": snapshot_date,
            "news_date": news_date,
            "filters": filters_echo,
            "rows": out_rows,
            "total": len(out_rows),
        }
    finally:
        conn.close()


def list_tag_vocabulary() -> dict[str, Any]:
    """回傳 tag vocabulary，給前端 filter dropdown 用。

    回傳結構:
      {
        "level2": [
          {"tag": "...", "group_name": "...", "description": "...", "count": <int>},
          ...
        ],
        "level3": [ 同上 ],
        "groups": ["半導體", "電子零組件", ...]   # 用過的 group_names 排序
      }

    count 是該 tag 目前在 stock_tags 有多少 stock 採用（is_primary=1
    對 level2、is_primary=0 對 level3）。
    """
    conn = connect()
    try:
        # level 2: 取 vocabulary + 該 tag primary 用了幾次
        level2 = [
            {
                "tag": r[0],
                "group_name": r[1],
                "description": r[2],
                "count": r[3] or 0,
            }
            for r in conn.execute(
                """
                SELECT v.tag, v.group_name, v.description,
                       (SELECT COUNT(*) FROM stock_tags t
                        WHERE t.tag = v.tag AND t.is_primary = 1)
                FROM tag_vocabulary v
                WHERE v.level = 2
                ORDER BY v.group_name, v.tag
                """
            ).fetchall()
        ]
        level3 = [
            {
                "tag": r[0],
                "group_name": r[1],
                "description": r[2],
                "count": r[3] or 0,
            }
            for r in conn.execute(
                """
                SELECT v.tag, v.group_name, v.description,
                       (SELECT COUNT(*) FROM stock_tags t
                        WHERE t.tag = v.tag AND t.is_primary = 0)
                FROM tag_vocabulary v
                WHERE v.level = 3
                ORDER BY v.group_name, v.tag
                """
            ).fetchall()
        ]
        groups = sorted({r["group_name"] for r in level2 + level3 if r["group_name"]})
        return {"level2": level2, "level3": level3, "groups": groups}
    finally:
        conn.close()


def stock_news_with_guidance(
    code: str,
    days_back: int = 90,
    article_limit: int = 30,
) -> dict[str, Any]:
    """個股近期新聞 + LLM 抽取的 forward guidance + change detection。

    給 stock detail page「公司近期動向」panel 用。

    Returns:
      {
        "code": str,
        "as_of": "YYYY-MM-DD",
        "articles": [{id, title, url, source, published_at, summary,
                       category, sentiment}, ...],
        "guidance_groups": [   # 同 (period, metric) 的 forward_statements 群組
          {
            "period": "2026 Q3",
            "metric": "毛利率",
            "latest": {direction, value, confidence, extracted_at, article_id},
            "history": [...],  # 同 group 所有 statement，按 extracted_at desc
            "change_alert": "revised" | "reversed" | None,
          },
          ...
        ],
      }

    Change alert 判定:
      reversed — 最新 direction 跟前一筆相反（增加→減少 或 vice versa）
                 最強訊號：公司主動改口
      revised  — 同 direction 但 value 字串改變（"+20%" → "+10%"）
                 弱訊號：可能是 LLM 抽取細微差異，也可能是真的修正
    """
    conn = connect()
    try:
        since = (_today() - timedelta(days=days_back)).isoformat()

        # 1. Recent articles
        articles = [
            {
                "id": r[0],
                "title": r[1],
                "url": r[2],
                "source": r[3],
                "published_at": r[4],
                "summary": r[5],
                "category": r[6],
                "sentiment": r[7],
            }
            for r in conn.execute(
                """SELECT id, title, url, source, published_at, summary,
                          category, sentiment
                   FROM news_articles
                   WHERE stock_id = ? AND published_at >= ?
                     AND analyzed_at IS NOT NULL
                   ORDER BY published_at DESC LIMIT ?""",
                (code, since, article_limit),
            ).fetchall()
        ]

        # 2. Forward statements grouped by (period, metric)
        rows = conn.execute(
            """SELECT id, article_id, period, metric, direction, value,
                      confidence, extracted_at
               FROM news_forward_statements
               WHERE stock_id = ? AND extracted_at >= ?
               ORDER BY extracted_at DESC""",
            (code, since),
        ).fetchall()

        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in rows:
            key = (r[2], r[3])
            groups.setdefault(key, []).append({
                "id": r[0],
                "article_id": r[1],
                "direction": r[4],
                "value": r[5],
                "confidence": r[6],
                "extracted_at": r[7],
            })

        # 3. Change detection per group
        def _detect_change(history: list[dict]) -> str | None:
            if len(history) < 2:
                return None
            latest = history[0]
            # 找上一筆「非同一篇文章」的 statement 比對（避免同篇多 statement）
            prior = next(
                (h for h in history[1:] if h["article_id"] != latest["article_id"]),
                None,
            )
            if not prior:
                return None
            # direction 翻轉 = 強訊號
            if (
                latest["direction"] in ("增加", "減少")
                and prior["direction"] in ("增加", "減少")
                and latest["direction"] != prior["direction"]
            ):
                return "reversed"
            # 同 direction 但 value 字串改變 = 弱訊號（可能是 LLM 噪音）
            if latest["value"] != prior["value"]:
                return "revised"
            return None

        guidance_groups = []
        for (period, metric), history in groups.items():
            guidance_groups.append({
                "period": period,
                "metric": metric,
                "latest": history[0],
                "history": history,
                "change_alert": _detect_change(history),
            })
        # 排序：reversed > revised > 無 alert；同類別內按 latest extracted_at desc
        _alert_priority = {"reversed": 0, "revised": 1, None: 2}
        guidance_groups.sort(
            key=lambda g: (_alert_priority[g["change_alert"]], -len(g["history"]))
        )

        return {
            "code": code,
            "as_of": _today().isoformat(),
            "days_back": days_back,
            "articles": articles,
            "guidance_groups": guidance_groups,
        }
    finally:
        conn.close()


def _build_mops_url(*, code: str, typek: str, announce_date: str,
                    seq_no: int, spoke_time: str) -> str:
    """組 mopsov ajax_t05st01 step=2 直接 deep link 到該篇公告 detail。

    mopsov.twse.com.tw 的 step=2 也吃 GET（新版 mops.twse 有 WAF；測過 mopsov 通）。
    """
    from urllib.parse import urlencode
    d = date.fromisoformat(announce_date)
    spoke_date = f"{d.year:04d}{d.month:02d}{d.day:02d}"
    qs = urlencode({
        "step": "2",
        "firstin": "true",
        "TYPEK": typek,
        "year": str(d.year - 1911),
        "month": f"{d.month:02d}",
        "co_id": code,
        "spoke_date": spoke_date,
        "spoke_time": spoke_time,
        "seq_no": str(seq_no),
        "off": "1",
    })
    return f"https://mopsov.twse.com.tw/mops/web/ajax_t05st01?{qs}"


def mops_detail_url(announce_date: str, stock_id: str, serial_number: int) -> dict[str, Any] | None:
    """回傳該篇公告的 MOPS detail GET URL。

    DB 有 cache 直接組 URL；沒有就 on-the-fly fetch listing → 解析 → 更新 DB → 組 URL。
    第一次點延遲 ~1s（HTTP listing call），之後 instant。

    Returns:
      {url: str, cached: bool}  — 找到
      None  — 公告 row 不存在 / listing 抓不到對應 row（也找不到 fallback）
    """
    from etl.update_announcement_content import (
        _fetch_listing, _market_to_typek, _match_row, parse_listing_rows,
    )
    import requests as _requests

    conn = connect()
    try:
        row = conn.execute(
            """SELECT announce_time, subject, mops_seq_no, mops_spoke_time
               FROM announcements
               WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
            (announce_date, stock_id, serial_number),
        ).fetchone()
        if row is None:
            return None
        ann_time, subject, mops_seq_no, mops_spoke_time = row
        market_row = conn.execute(
            "SELECT market FROM stock_universe WHERE stock_id = ?", (stock_id,),
        ).fetchone()
        typek = _market_to_typek(market_row[0] if market_row else None)

        if mops_seq_no is not None and mops_spoke_time:
            return {
                "url": _build_mops_url(
                    code=stock_id, typek=typek, announce_date=announce_date,
                    seq_no=mops_seq_no, spoke_time=mops_spoke_time,
                ),
                "cached": True,
            }

        # on-the-fly listing fetch → parse → match
        d = date.fromisoformat(announce_date)
        try:
            html = _fetch_listing(
                _requests.Session(), stock_id, d.year - 1911, d.month, typek,
            )
        except Exception:
            return None
        listing_rows = parse_listing_rows(html)
        hit = _match_row(
            (announce_date, ann_time, serial_number, subject),
            listing_rows,
        )
        if hit is None:
            return None

        # 順手寫回 DB（下次點就 cached）
        try:
            conn.execute(
                """UPDATE announcements SET mops_seq_no = ?, mops_spoke_time = ?
                   WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                (int(hit["seq_no"]), hit["spoke_time"], announce_date, stock_id, serial_number),
            )
            conn.commit()
        except Exception:
            pass

        return {
            "url": _build_mops_url(
                code=stock_id, typek=typek, announce_date=announce_date,
                seq_no=int(hit["seq_no"]), spoke_time=hit["spoke_time"],
            ),
            "cached": False,
        }
    finally:
        conn.close()


# Cross-stock impacts 預設品質閥值（討論結果 2026-05-22）
# - direction='中性' 無 alpha（多為「子公司資產移轉」這類揭露性公告），UI 不顯示
# - confidence != '高' 多為論壇/承銷商等邊緣關係，雜訊高
# - 想看全部（debug）就傳 high_quality_only=False
CROSS_IMPACT_QUALITY_DIRECTIONS = ("利多", "利空")
CROSS_IMPACT_QUALITY_CONFIDENCES = ("高",)


def cross_stock_impacts_for_affected(
    code: str,
    days_back: int = 30,
    high_quality_only: bool = True,
) -> dict[str, Any]:
    """code 被其他公司公告影響的清單（給個股頁「相關公告影響」面板用）。

    high_quality_only=True (default): 只回 direction in 利多/利空 AND confidence='高'
    high_quality_only=False: 回全部（debug view）

    Returns:
      {
        "code": str, "as_of": YYYY-MM-DD, "days_back": int,
        "high_quality_only": bool,
        "impacts": [
          {src_announce_date, src_stock_id, src_serial_number,
           src_company_name, src_subject,
           relationship_type, direction, summary, confidence, analyzed_at}, ...
        ]
      }
    """
    conn = connect()
    try:
        since = (_today() - timedelta(days=days_back)).isoformat()
        where = ["ci.affected_stock_id = ?", "ci.src_announce_date >= ?"]
        params: list[Any] = [code, since]
        if high_quality_only:
            dirs_q = ",".join("?" * len(CROSS_IMPACT_QUALITY_DIRECTIONS))
            where.append(f"ci.direction IN ({dirs_q})")
            params.extend(CROSS_IMPACT_QUALITY_DIRECTIONS)
            confs_q = ",".join("?" * len(CROSS_IMPACT_QUALITY_CONFIDENCES))
            where.append(f"ci.confidence IN ({confs_q})")
            params.extend(CROSS_IMPACT_QUALITY_CONFIDENCES)
        rows = conn.execute(
            f"""SELECT ci.src_announce_date, ci.src_stock_id, ci.src_serial_number,
                       a.company_name, a.subject,
                       ci.relationship_type, ci.direction, ci.summary,
                       ci.confidence, ci.analyzed_at
                FROM cross_stock_impacts ci
                JOIN announcements a ON a.announce_date = ci.src_announce_date
                                     AND a.stock_id    = ci.src_stock_id
                                     AND a.serial_number = ci.src_serial_number
                WHERE {' AND '.join(where)}
                ORDER BY ci.src_announce_date DESC, ci.id DESC""",
            params,
        ).fetchall()
        impacts = [
            {
                "src_announce_date": r[0],
                "src_stock_id": r[1],
                "src_serial_number": r[2],
                "src_company_name": r[3],
                "src_subject": r[4],
                "relationship_type": r[5],
                "direction": r[6],
                "summary": r[7],
                "confidence": r[8],
                "analyzed_at": r[9],
            }
            for r in rows
        ]
        return {
            "code": code,
            "as_of": _today().isoformat(),
            "days_back": days_back,
            "high_quality_only": high_quality_only,
            "impacts": impacts,
        }
    finally:
        conn.close()


def stock_announcements_self(
    code: str,
    days_back: int = 30,
    limit: int = 20,
) -> dict[str, Any]:
    """個股自家近期 MOPS 公告 + LLM 自身 sentiment 判讀（給個股頁「本檔近期公告」panel）。

    跟 cross_stock_impacts_for_affected 區分：
    - 該 helper = 別檔公告提到本檔 (cross-stock)
    - 此 helper = 本檔自己的公告（含 LLM 對 source 自身的 sentiment 判讀）

    未 analyze 的 row 仍會列出（self_sentiment=None / self_summary=None）；
    前端顯示「分析中」placeholder + 連回 MOPS detail，user 仍可點 MOPS 看原文。
    """
    conn = connect()
    try:
        since = (_today() - timedelta(days=days_back)).isoformat()
        market_row = conn.execute(
            "SELECT market FROM stock_universe WHERE stock_id = ?", (code,),
        ).fetchone()
        from etl.update_announcement_content import _market_to_typek as _typek_self
        typek = _typek_self(market_row[0] if market_row else None)

        rows = conn.execute(
            """SELECT announce_date, announce_time, serial_number, subject,
                      self_sentiment, self_summary,
                      mops_seq_no, mops_spoke_time,
                      impacts_analyzed_at, content, content_error
               FROM announcements
               WHERE stock_id = ? AND announce_date >= ?
               ORDER BY announce_date DESC, announce_time DESC
               LIMIT ?""",
            (code, since, limit),
        ).fetchall()

        out_rows = []
        for r in rows:
            ad, at, serial, subject, sent, summ, seq_no, spoke_time, analyzed_at, content, content_error = r
            mops_url = None
            if seq_no is not None and spoke_time:
                mops_url = _build_mops_url(
                    code=code, typek=typek, announce_date=ad,
                    seq_no=seq_no, spoke_time=spoke_time,
                )
            out_rows.append({
                "announce_date": ad,
                "announce_time": at,
                "serial_number": serial,
                "subject": subject,
                "self_sentiment": sent,         # 利多 / 中性 / 利空 或 None
                "self_summary": summ,            # 一句話 或 None
                "mops_url": mops_url,
                "has_content": content is not None,
                "analyzed": analyzed_at is not None,
                # content 抓取失敗（content IS NULL 但有 error）。前端據此把「抓取失敗」
                # 跟真的「待抓（還沒輪到）」分開；新近列仍會被 routine 重試窗自動重抓。
                "fetch_failed": content is None and content_error is not None,
            })
        return {
            "code": code,
            "as_of": _today().isoformat(),
            "days_back": days_back,
            "rows": out_rows,
        }
    finally:
        conn.close()


def news_feed(
    date_str: str | None = None,
    min_cap_yi: float = 100,
    code: str | None = None,
    industry: str | None = None,
) -> dict[str, Any]:
    """Flat list of MOPS announcements for one date.

    When `code` is given, the cap filter is bypassed (per `show_news.py`
    convention — looking up a specific ticker should always succeed even
    if it's small or its cap is unknown).
    """
    conn = connect()
    try:
        if date_str is None:
            row = conn.execute(
                "SELECT MAX(announce_date) FROM announcements"
            ).fetchone()
            date_str = row[0] if row else None
        if date_str is None:
            return {
                "date": None,
                "snapshot_date": None,
                "filters": {"min_cap_yi": min_cap_yi, "code": code, "industry": industry},
                "rows": [],
                "total": 0,
            }

        snap_row = conn.execute(
            "SELECT MAX(snapshot_date) FROM market_cap_snapshot"
        ).fetchone()
        snap_date = snap_row[0] if snap_row else None

        where = ["a.announce_date = ?"]
        params: list[Any] = [date_str]
        if code:
            where.append("a.stock_id = ?")
            params.append(code)
        if industry:
            where.append("u.industry = ?")
            params.append(industry)
        if not code and min_cap_yi > 0:
            where.append("m.market_cap >= ?")
            params.append(min_cap_yi * 1e8)

        sql = f"""
            SELECT a.announce_date, a.announce_time, a.stock_id, a.company_name,
                   u.industry, m.market_cap, a.subject, a.serial_number,
                   a.mops_seq_no, a.mops_spoke_time, u.market
            FROM announcements a
            LEFT JOIN market_cap_snapshot m
              ON a.stock_id = m.stock_id AND m.snapshot_date = ?
            LEFT JOIN stock_universe u USING (stock_id)
            WHERE {' AND '.join(where)}
            ORDER BY a.announce_time DESC, a.stock_id
        """
        rows = conn.execute(sql, [snap_date, *params]).fetchall()

        out_rows = []
        for r in rows:
            mops_seq_no, mops_spoke_time, market = r[8], r[9], r[10]
            mops_url = None
            if mops_seq_no is not None and mops_spoke_time:
                from etl.update_announcement_content import _market_to_typek
                mops_url = _build_mops_url(
                    code=r[2], typek=_market_to_typek(market),
                    announce_date=r[0], seq_no=mops_seq_no, spoke_time=mops_spoke_time,
                )
            out_rows.append({
                "announce_date": r[0],
                "announce_time": r[1],
                "stock_id": r[2],
                "company_name": r[3],
                "industry": r[4],
                "market_cap": r[5],
                "market_cap_yi": round(r[5] / 1e8, 1) if r[5] else None,
                "subject": r[6],
                "serial_number": r[7],
                "mops_url": mops_url,  # null = 還沒 cache，前端要 fallback 走 /api/announcements/.../mops-url 即時取
            })

        return {
            "date": date_str,
            "snapshot_date": snap_date,
            "filters": {"min_cap_yi": min_cap_yi, "code": code, "industry": industry},
            "rows": out_rows,
            "total": len(out_rows),
        }
    finally:
        conn.close()
