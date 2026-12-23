#!/usr/bin/env python3
"""套用人工審核後的 primary tag 修正 → `stock_tags`（source='manual'）。

## 為什麼需要這支

2026-09-07 的 tag 全面健檢確認：**地端 LLM 沒有足夠的台股公司知識來做分類重估**
（`detect_tag_drift` 一輪 258 檔吐出 19 筆 confidence 0.95 的幻覺提案，形狀全是
「把公司搞混成另一家」—— 健策說成滾珠螺桿廠、慧洋說成陸運、中光電說成台光電）。
於是 `tag_stocks` / `detect_tag_drift` 移出 cron，改成**每週人工／Claude review**，
而這支就是 review 結論的落地介面。

搭配 `scripts/tag_review_packet.py`（產出待審清單）使用。

## 為什麼寫成 manual override

`stock_tags.source='manual'` 會讓該檔**永久跳過** `tag_stocks` 的重標
（見 `etl/tag_stocks.py` 的 `no_manual`），這正是我們要的 —— 人工判定優先於模型。
反面教訓在 開發筆記：2026-05-30 一次核准 42 筆 drift 提案，把 LLM 的猜測
變成 manual override，其中中華電／台灣大被「互換」成 網通設備／油電燃氣，
而正確的「電信服務」桶前一天才剛加進詞彙 —— 因為凍成 manual，重標永遠跳過它們，
那個修正三個多月沒生效。**所以 manual 這把鎖只該由看過公司實際業務的人來上。**

## 輸入格式（TSV，`#` 開頭為註解）

    code<TAB>tag<TAB>reason

`tag` 寫 `-` 代表**解除 manual override**（刪掉該檔所有 manual row，讓它回到
模型／未分類狀態）。

`tag` 寫 `-<tag>`（例 `-自駕車ADAS`）代表**移除該檔的單一 tag**（不分來源，
常用於 Level 3 概念標錯）。注意：只刪 gemini row 擋不住之後 `tag_stocks` 重標把它
加回來 —— 要鎖住，同一檔先寫一列 primary（成為 manual override，重標就會跳過）。

## 用法

    python scripts/apply_tag_corrections.py docs/tag_reviews/2026-09-07.tsv
    python scripts/apply_tag_corrections.py --apply docs/tag_reviews/2026-09-07.tsv

預設 dry-run，`--apply` 才真的寫入（比照 `scripts/purge_holiday_rows.py`）。
"""
from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from etl.db import connect  # noqa: E402

UNSET = "-"


def _parse(path: Path) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("\t") if p.strip() != ""]
        if len(parts) < 2:
            raise SystemExit(f"{path}:{lineno} 欄位不足（需要 code<TAB>tag[<TAB>reason]）: {raw!r}")
        code, tag = parts[0], parts[1]
        reason = parts[2] if len(parts) > 2 else ""
        rows.append((code, tag, reason))
    return rows


def main() -> int:
    args = [a for a in sys.argv[1:]]
    apply = "--apply" in args
    paths = [Path(a) for a in args if not a.startswith("--")]
    if len(paths) != 1:
        raise SystemExit(__doc__)
    corrections = _parse(paths[0])

    conn = connect()
    try:
        valid_l2 = {
            r[0] for r in conn.execute("SELECT tag FROM tag_vocabulary WHERE level = 2")
        }
        names = {
            r[0]: r[1] for r in conn.execute("SELECT stock_id, stock_name FROM stock_universe")
        }
        current = {
            r[0]: (r[1], r[2])
            for r in conn.execute(
                "SELECT code, tag, source FROM stock_tags WHERE is_primary = 1"
            )
        }

        now = datetime.now().isoformat(timespec="seconds")
        note = f"manual review {date.today().isoformat()}"
        changed = skipped = unset = 0
        problems: list[str] = []

        for code, tag, reason in corrections:
            name = names.get(code)
            if name is None:
                problems.append(f"  {code}: 不在 stock_universe，跳過")
                continue
            cur_tag, cur_src = current.get(code, (None, None))

            if tag == UNSET:
                if cur_src != "manual":
                    problems.append(f"  {code} {name}: 沒有 manual override 可解除，跳過")
                    continue
                print(f"  {code} {name}: 解除 manual override（原 {cur_tag}）")
                if apply:
                    conn.execute(
                        "DELETE FROM stock_tags WHERE code = ? AND source = 'manual'", (code,)
                    )
                unset += 1
                continue

            if tag.startswith(UNSET):
                drop = tag[len(UNSET):]
                has = conn.execute(
                    "SELECT source FROM stock_tags WHERE code = ? AND tag = ?", (code, drop)
                ).fetchone()
                if has is None:
                    problems.append(f"  {code} {name}: 沒有 '{drop}' 這個 tag 可移除，跳過")
                    continue
                if current.get(code, (None, None))[1] != "manual" and not any(
                    c == code and not t.startswith(UNSET) for c, t, _ in corrections
                ):
                    problems.append(f"  {code} {name}: 移除 '{drop}' 但沒有 manual primary，"
                                    "之後重標可能加回來（同檔加一列 primary 才鎖得住）")
                print(f"  {code} {name}: 移除 tag {drop} [{has[0]}]"
                      + (f"  # {reason}" if reason else ""))
                if apply:
                    conn.execute(
                        "DELETE FROM stock_tags WHERE code = ? AND tag = ?", (code, drop)
                    )
                changed += 1
                continue

            if tag not in valid_l2:
                problems.append(f"  {code} {name}: '{tag}' 不是合法的 Level 2 tag，跳過")
                continue
            if cur_tag == tag and cur_src == "manual":
                skipped += 1
                continue

            print(f"  {code} {name}: {cur_tag or '(無)'} [{cur_src or '-'}] → {tag}"
                  + (f"  # {reason}" if reason else ""))
            if apply:
                # 先清掉舊的 primary（partial unique index 只准一個 is_primary=1），
                # 再寫入 manual。舊 primary 若是 gemini 就整列刪掉 —— 留著會在
                # 個股頁多出一個看起來像有效分類的殘影。
                conn.execute(
                    "DELETE FROM stock_tags WHERE code = ? AND is_primary = 1", (code,)
                )
                conn.execute(
                    """INSERT OR REPLACE INTO stock_tags
                       (code, tag, is_primary, source, confidence, notes, updated_at, vocab_version)
                       VALUES (?, ?, 1, 'manual', 1.0, ?, ?,
                               (SELECT MAX(version) FROM tag_vocabulary))""",
                    (code, tag, f"{note}: {reason}" if reason else note, now),
                )
            changed += 1

        if apply:
            conn.commit()

        print()
        if problems:
            print("⚠️ 有問題的列：")
            print("\n".join(problems))
            print()
        print(f"{'已套用' if apply else 'DRY-RUN（加 --apply 才會寫入）'}："
              f" 變更 {changed}、解除 {unset}、已是目標值 {skipped}、問題 {len(problems)}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
