#!/usr/bin/env python3
"""產出每週 tag 人工審核包 —— 「這週有哪些分類需要看一眼」。

## 為什麼是人工

見 `scripts/apply_tag_corrections.py` 的 docstring 與 開發筆記：地端 LLM 對
台股公司業務的知識不足以做分類重估，而且錯得很有自信（confidence 0.95 的幻覺），
所以 `tag_stocks` / `detect_tag_drift` 已在 2026-09-07 移出 cron。

這支**只讀 DB、不呼叫任何 LLM**，把「值得看」的股票挑出來排好，
審核結論寫成 TSV 餵給 `apply_tag_corrections.py`。

## 六個 section（各自回答一個具體問題）

1. **未分類**            —— 新上市/剛解除 override 的，沒有 primary tag
2. **停牌或已下市**      —— 股價停更 > 15 天：轉投控/合併/面額變更，分類多半也過期
3. **低信心**            —— notes='manual_review_needed'（模型自己就沒把握）
4. **群組過小**          —— 成員 < PEER_MIN_N+1，同業比較會 fallback 回產業
5. **市值前 N 大一覽**   —— 依 tag 分組列出，給人工掃視。**刻意不做自動離群偵測**：
                            試過「市值 > 群組中位數 20 倍」，結果把台積電、聯發科、
                            大立光全報出來 —— 台股每個族群都是一個龍頭配一長串
                            微型股，那條規則只是在偵測「這檔是龍頭」。真正抓得出
                            中華電那種錯掛的只有「知道這家公司在做什麼」，
                            所以這裡的產出是一份**排好版、掃得動**的清單，不是警報
6. **近期新標**          —— `--since` 之後被寫入的 tag，複查用

用法：
    python scripts/tag_review_packet.py                # 全部 section
    python scripts/tag_review_packet.py --since 2026-09-01
    python scripts/tag_review_packet.py --min-cap 300  # 只看 ≥300 億（section 5/6）
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from etl.db import connect  # noqa: E402

PEER_MIN_N = 5  # 對齊 api/services.py：成員需 ≥ PEER_MIN_N+1 才做同業比較
DEFAULT_TOP = 150
STALE_PRICE_DAYS = 15


def _arg(name: str, default: str | None = None) -> str | None:
    argv = sys.argv[1:]
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return default


def _section(title: str) -> None:
    print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")


def main() -> int:
    since = _arg("--since")
    min_cap = float(_arg("--min-cap", "0") or 0)

    conn = connect()
    try:
        latest_day = conn.execute("SELECT MAX(date) FROM price_daily").fetchone()[0]
        cap_snap = conn.execute(
            "SELECT MAX(snapshot_date) FROM market_cap_snapshot"
        ).fetchone()[0]
        print(f"最近交易日 {latest_day}　市值快照 {cap_snap}")

        _section("1. 未分類（沒有 primary tag）")
        rows = conn.execute(
            """SELECT u.stock_id, u.stock_name, COALESCE(si.industry, '?')
                 FROM stock_universe u
                 LEFT JOIN stock_info si ON si.code = u.stock_id
                WHERE u.category = 'common'
                  AND NOT EXISTS (SELECT 1 FROM stock_tags t
                                   WHERE t.code = u.stock_id AND t.is_primary = 1)
                ORDER BY u.stock_id"""
        ).fetchall()
        print(f"({len(rows)} 檔；沒有 tag 不是錯誤 —— 同業比較會 fallback 回 FinMind 產業)")
        for sid, name, ind in rows:
            print(f"  {sid}\t{name}\t{ind}")

        _section(f"2. 股價停更 > {STALE_PRICE_DAYS} 天（轉投控 / 合併 / 停牌）")
        rows = conn.execute(
            f"""SELECT u.stock_id, u.stock_name, t.tag, MAX(p.date)
                  FROM stock_universe u
                  JOIN stock_tags t ON t.code = u.stock_id AND t.is_primary = 1
                  JOIN price_daily p ON p.code = u.stock_id
                 WHERE u.category = 'common'
                 GROUP BY u.stock_id
                HAVING MAX(p.date) < date(?, '-{STALE_PRICE_DAYS} day')
                 ORDER BY MAX(p.date) DESC""",
            (latest_day,),
        ).fetchall()
        for sid, name, tag, last in rows:
            print(f"  {sid}\t{name}\t{tag}\t最後價格 {last}")

        _section("3. 低信心（模型自己標記需人工複核）")
        rows = conn.execute(
            """SELECT t.code, u.stock_name, t.tag, t.confidence
                 FROM stock_tags t JOIN stock_universe u ON u.stock_id = t.code
                WHERE t.is_primary = 1 AND t.notes = 'manual_review_needed'
                ORDER BY t.confidence"""
        ).fetchall()
        for code, name, tag, conf in rows:
            print(f"  {code}\t{name}\t{tag}\tconf={conf}")

        _section(f"4. 群組過小（成員 < {PEER_MIN_N + 1}，同業比較 fallback 回產業）")
        rows = conn.execute(
            f"""SELECT v.tag, COUNT(t.code) n,
                       GROUP_CONCAT(u.stock_name, '、')
                  FROM tag_vocabulary v
                  LEFT JOIN stock_tags t ON t.tag = v.tag AND t.is_primary = 1
                  LEFT JOIN stock_universe u ON u.stock_id = t.code
                 WHERE v.level = 2
                 GROUP BY v.tag HAVING n < {PEER_MIN_N + 1}
                 ORDER BY n"""
        ).fetchall()
        for tag, n, members in rows:
            print(f"  {tag}\t{n} 檔\t{members or ''}")

        top_n = int(_arg("--top", str(DEFAULT_TOP)) or DEFAULT_TOP)
        _section(f"5. 市值前 {top_n} 大的分類一覽（依 tag 分組，人工掃視用）")
        rows = conn.execute(
            """SELECT u.stock_id, u.stock_name, m.market_cap,
                      COALESCE(t.tag, '(未分類)'), COALESCE(t.source, '-')
                 FROM market_cap_snapshot m
                 JOIN stock_universe u ON u.stock_id = m.stock_id
                 LEFT JOIN stock_tags t ON t.code = m.stock_id AND t.is_primary = 1
                WHERE m.snapshot_date = ? AND u.category = 'common'
                  AND m.market_cap IS NOT NULL AND m.market_cap / 1e8 >= ?
                ORDER BY m.market_cap DESC
                LIMIT ?""",
            (cap_snap, min_cap, top_n),
        ).fetchall()
        by_tag: dict[str, list[tuple[str, str, float, str]]] = {}
        for sid, name, cap, tag, src in rows:
            by_tag.setdefault(tag, []).append((sid, name, cap, src))
        for tag in sorted(by_tag, key=lambda k: -sum(m[2] for m in by_tag[k])):
            members = by_tag[tag]
            print(f"\n  ── {tag}（前 {top_n} 大裡有 {len(members)} 檔）")
            for sid, name, cap, src in members:
                print(f"     {sid}\t{name}\t{cap / 1e8:,.0f} 億\t{src}")

        if since:
            _section(f"6. {since} 之後新標/改標的 tag（複查）")
            rows = conn.execute(
                """SELECT t.code, u.stock_name, t.tag, t.source, t.confidence,
                          substr(t.updated_at, 1, 10)
                     FROM stock_tags t JOIN stock_universe u ON u.stock_id = t.code
                    WHERE t.is_primary = 1 AND t.updated_at >= ?
                    ORDER BY t.updated_at DESC, t.code""",
                (since,),
            ).fetchall()
            for code, name, tag, src, conf, when in rows:
                print(f"  {code}\t{name}\t{tag}\t{src}\tconf={conf}\t{when}")

        print("\n審核結論寫成 TSV（code<TAB>tag<TAB>reason），存進 docs/tag_reviews/，")
        print("再跑：python scripts/apply_tag_corrections.py --apply docs/tag_reviews/<日期>.tsv")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
