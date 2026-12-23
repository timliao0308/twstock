"""Tag drift 偵測（Stage C）：judge 取向找「高信心但標錯」的 tag。

為什麼不是「獨立重標再比對」：同模型同輸入重跑會有 temperature 噪音，分不清
「真的標錯」還是「模型隨機抖動」。改成 judge/critic——錨定現有 primary 直接問
LLM「這個分類對嗎？不對該是什麼？」，只在**高信心反對**時寫提案。這直接命中
confidence-gated 審核清單看不到的盲點（conf≥0.5 自動套用、從沒驗證過的標記）。

流程：
  1. scope = gemini-primary 股票（manual override 的不碰，人工已決定），預設只看
     市值 ≥ --min-cap（億）的（picks / peer-rank 真正在乎的）。
  2. 每檔組 brief + 現 primary → judge prompt → Gemini 回 {verdict, suggested, conf, reason}。
  3. verdict='disagree' 且 confidence ≥ --threshold 且 suggested ≠ current
     → upsert 一筆 tag_change_proposals（pending）。
  4. 尊重 dismissed：使用者駁回過的「同一個建議」不再復活（不同建議才重寫）。

提案不直接改 tag——等人在 /tag-review 頁核准（套成 manual override）或駁回。

CLI:
  --sample --code 2330,2317   judge 這幾檔、印出來、不寫 DB
  --min-cap 100               只 judge 市值 ≥ N 億（預設 100）
  --all                       忽略市值門檻，judge 全部 gemini-primary 股票
  --limit N                   只跑前 N 檔（驗證用）
  --threshold 0.6             disagree 信心 ≥ 此值才寫提案（預設 0.6）
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime

from api import llm
from etl import run_log
from etl.db import connect
from etl.tag_stocks import (
    BATCH_INTER_CALL_SLEEP_SEC,
    BATCH_PROGRESS_EVERY,
    build_stock_brief,
    call_gemini_json,
    load_vocabulary,
    render_vocabulary_section,
    _format_eta,
)

DEFAULT_MIN_CAP_YI = 100.0
DEFAULT_DISAGREE_THRESHOLD = 0.6


JUDGE_PROMPT_TEMPLATE = """你是台股產業分類的審核員。下面這檔股票目前被分到一個 Level 2 子產業，
請判斷這個分類是否正確（用於同業估值比較，所以要的是「最貼近主營收來源的子產業」）。

【股票資料】
代號：{code}
名稱：{name}
產業（FinMind 粗分類）：{finmind_industry}
市場：{market}
市值：{market_cap_str}
{conference_section}

【目前的主分類（待審）】
{current_primary}

【Level 2 子產業 vocabulary（suggested_primary 必須從這裡選一個）】
{level2_section}

【判斷規則】
1. 若目前分類已是最貼切的子產業 → verdict="agree"，suggested_primary 填回目前這個。
2. 若明顯錯誤、有更貼切的子產業 → verdict="disagree"，suggested_primary 選正確的那個
   （必須與目前不同、且來自上方清單）。
3. confidence = 你對此 verdict 的把握（0.0~1.0）。**只有你很確定目前分類錯了**才給
   disagree 高分；模稜兩可、或你不熟這家公司業務時，傾向 agree 或給低 confidence。
4. reason：一句話（30 字內）說明判斷依據。
5. 業務多元的龍頭按**最大營收佔比**子產業判斷。

回傳 JSON（schema 已 enforce enum）。"""


def build_judge_schema(level2_tags: list[str]) -> dict:
    return {
        "type": "OBJECT",
        "properties": {
            "verdict": {"type": "STRING", "enum": ["agree", "disagree"]},
            "suggested_primary": {
                "type": "STRING",
                "enum": level2_tags,
                "description": "agree 時填回目前分類；disagree 時填正確的子產業",
            },
            "confidence": {"type": "NUMBER", "description": "對 verdict 的把握 0~1"},
            "reason": {"type": "STRING", "description": "一句話理由（30 字內）"},
        },
        "required": ["verdict", "suggested_primary", "confidence", "reason"],
    }


def build_judge_prompt(brief, current_primary: str, level2_section: str) -> str:
    if brief.get("market_cap_yi"):
        market_cap_str = f"約 {brief['market_cap_yi']:.0f} 億 TWD"
    else:
        market_cap_str = "(無資料)"
    if brief.get("conference_summary"):
        conference_section = (
            f"\n最新法說會摘要（{brief['conference_date']}）：\n"
            f"\"\"\"\n{brief['conference_summary']}\n\"\"\""
        )
    else:
        conference_section = "(無法說會資料)"
    return JUDGE_PROMPT_TEMPLATE.format(
        code=brief["code"],
        name=brief["name"],
        finmind_industry=brief.get("finmind_industry") or "(無)",
        market=brief.get("market") or "(無)",
        market_cap_str=market_cap_str,
        conference_section=conference_section,
        current_primary=current_primary,
        level2_section=level2_section,
    )


def load_judge_universe(conn, min_cap_yi: float | None, limit: int | None) -> list[tuple]:
    """回 [(code, current_primary), ...]：gemini-primary 股票（manual 不碰）。
    min_cap_yi 非 None 時用最新 market_cap_snapshot 過濾。"""
    sql = """
        SELECT t.code, t.tag
        FROM stock_tags t
        WHERE t.source = 'gemini' AND t.is_primary = 1
    """
    params: list = []
    if min_cap_yi is not None:
        sql += """
          AND EXISTS (
              SELECT 1 FROM market_cap_snapshot mc
              WHERE mc.stock_id = t.code
                AND mc.market_cap >= ?
                AND mc.snapshot_date = (
                    SELECT MAX(snapshot_date) FROM market_cap_snapshot mc2
                    WHERE mc2.stock_id = t.code
                )
          )
        """
        params.append(min_cap_yi * 100_000_000)
    # 按市值排序（大的先），無 snapshot 的排後面
    sql += """
        ORDER BY (
            SELECT mc.market_cap FROM market_cap_snapshot mc
            WHERE mc.stock_id = t.code
              AND mc.snapshot_date = (
                  SELECT MAX(snapshot_date) FROM market_cap_snapshot mc2
                  WHERE mc2.stock_id = t.code
              )
        ) DESC NULLS LAST
    """
    if limit is not None:
        if limit < 0:
            raise ValueError(f"--limit must be >= 0, got {limit}")
        sql += f" LIMIT {int(limit)}"
    return [(r[0], r[1]) for r in conn.execute(sql, params).fetchall()]


def upsert_proposal(conn, code, current, suggested, conf, reason, now) -> str:
    """寫一筆 pending 提案。尊重 dismissed：同建議不復活。回傳動作字串。"""
    existing = conn.execute(
        "SELECT status, suggested_tag FROM tag_change_proposals WHERE code = ?", (code,)
    ).fetchone()
    if existing and existing[0] == "dismissed" and existing[1] == suggested:
        return "skipped_dismissed"
    conn.execute(
        """INSERT OR REPLACE INTO tag_change_proposals
           (code, current_tag, suggested_tag, confidence, reason, status, detected_at, resolved_at)
           VALUES (?, ?, ?, ?, ?, 'pending', ?, NULL)""",
        (code, current, suggested, conf, reason, now),
    )
    conn.commit()
    return "written"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--sample", action="store_true", help="judge --code 指定的、印出、不寫 DB")
    p.add_argument("--code", help="逗號分隔代號（--sample 用）")
    p.add_argument("--min-cap", type=float, default=DEFAULT_MIN_CAP_YI,
                   help=f"只 judge 市值 ≥ N 億（預設 {DEFAULT_MIN_CAP_YI:.0f}）")
    p.add_argument("--all", action="store_true", help="忽略市值門檻，judge 全部 gemini-primary")
    p.add_argument("--limit", type=int, help="只跑前 N 檔（驗證用）")
    p.add_argument("--threshold", type=float, default=DEFAULT_DISAGREE_THRESHOLD,
                   help=f"disagree 信心 ≥ 此值才寫提案（預設 {DEFAULT_DISAGREE_THRESHOLD}）")
    return p.parse_args()


def _judge_one(conn, code, current_primary, level2_section, schema, threshold):
    """回 (action, result_dict|None)。action: agree / low_conf / proposal / no_change / error。"""
    brief = build_stock_brief(conn, code)
    if brief is None:
        return "error", None
    prompt = build_judge_prompt(brief, current_primary, level2_section)
    result = call_gemini_json(
        prompt, schema, ("verdict", "suggested_primary", "confidence", "reason")
    )
    verdict = result["verdict"]
    suggested = result["suggested_primary"]
    conf = float(result["confidence"])
    if verdict == "agree":
        return "agree", result
    if suggested == current_primary:
        return "no_change", result  # disagree 但建議跟現況一樣 → 無意義
    if conf < threshold:
        return "low_conf", result
    return "proposal", result


def main() -> int:
    args = parse_args()
    conn = connect()
    try:
        level2_rows, _ = load_vocabulary(conn)
        if not level2_rows:
            print("ERROR: tag_vocabulary empty. Run seed_tags first.", file=sys.stderr)
            return 1
        level2_section = render_vocabulary_section(level2_rows)
        level2_tags = [r["tag"] for r in level2_rows]
        schema = build_judge_schema(level2_tags)

        # ---- sample 模式 ----
        if args.sample:
            if not args.code:
                print("ERROR: --sample 需要 --code", file=sys.stderr)
                return 2
            codes = [c.strip() for c in args.code.split(",") if c.strip()]
            for code in codes:
                cur = conn.execute(
                    "SELECT tag FROM stock_tags WHERE code = ? AND is_primary = 1", (code,)
                ).fetchone()
                if not cur:
                    print(f"[{code}] 無 primary tag — skip", file=sys.stderr)
                    continue
                action, res = _judge_one(conn, code, cur[0], level2_section, schema, args.threshold)
                print(f"\n[{code}] 現分類={cur[0]}")
                if res:
                    flag = "⚑ 提案" if action == "proposal" else action
                    print(f"  verdict={res['verdict']} suggested={res['suggested_primary']} "
                          f"conf={res['confidence']:.2f} → {flag}")
                    print(f"  理由：{res['reason']}")
                else:
                    print("  ERROR: build_stock_brief 失敗")
            return 0

        # ---- batch 模式 ----
        min_cap = None if args.all else args.min_cap
        universe = load_judge_universe(conn, min_cap, args.limit)
        if not universe:
            print("Judge universe 為空。", file=sys.stderr)
            return 0
        scope = "全部 gemini-primary" if args.all else f"市值 ≥ {args.min_cap:.0f} 億"
        print(f"Drift judge {len(universe)} 檔（{scope}）；"
              f"disagree 門檻 {args.threshold}")
        print(f"預估時間 ~{len(universe) * 7 // 60} 分鐘、成本 ~${len(universe) * 0.003:.2f} USD\n")

        run_id = run_log.start_run("detect_tag_drift", source=llm.run_source())
        t0 = time.time()
        n_proposal = n_agree = n_low = n_nochange = n_err = n_dismissed = 0
        failed: list[str] = []
        last_err = None
        done = 0  # 在迴圈外先綁定：Ctrl-C 打在第一檔時 except 區塊才不會 NameError
        try:
            for i, (code, current_primary) in enumerate(universe):
                try:
                    action, res = _judge_one(
                        conn, code, current_primary, level2_section, schema, args.threshold
                    )
                    if action == "proposal":
                        out = upsert_proposal(
                            conn, code, current_primary, res["suggested_primary"],
                            float(res["confidence"]), res["reason"],
                            datetime.now().isoformat(timespec="seconds"),
                        )
                        if out == "skipped_dismissed":
                            n_dismissed += 1
                        else:
                            n_proposal += 1
                            print(f"  ⚑ {code} {current_primary} → {res['suggested_primary']} "
                                  f"(conf {res['confidence']:.2f}) {res['reason']}")
                    elif action == "agree":
                        n_agree += 1
                    elif action == "low_conf":
                        n_low += 1
                    elif action == "no_change":
                        n_nochange += 1
                    else:
                        n_err += 1
                        failed.append(code)
                except Exception as e:
                    n_err += 1
                    failed.append(code)
                    last_err = str(e)
                    print(f"[{i+1}/{len(universe)}] {code} ERR: {e}", file=sys.stderr)

                done = i + 1
                if done % BATCH_PROGRESS_EVERY == 0 or done == len(universe):
                    eta = _format_eta(time.time() - t0, done, len(universe))
                    print(f"  [{done}/{len(universe)}] proposals={n_proposal} agree={n_agree} "
                          f"low={n_low} dismissed_skip={n_dismissed} err={n_err}  eta={eta}")
                time.sleep(BATCH_INTER_CALL_SLEEP_SEC)
        except KeyboardInterrupt:
            print("\n中斷。已寫入的提案保留。", file=sys.stderr)
            run_log.finish_run(run_id, status="cancelled", rows_inserted=n_proposal,
                               codes_attempted=len(universe), codes_succeeded=done - n_err,
                               failed_codes=failed or None, error_msg="KeyboardInterrupt")
            return 130

        # n_err==0 → success；超過半數失敗（如 Gemini 全面失效 / quota 用盡）→ error，
        # 不被「前幾檔剛好 agree」掩蓋；零星 transient 失敗仍算 success（codes_failed
        # 已記在 etl_runs 供監控）。
        status = "success" if n_err == 0 else (
            "error" if n_err >= len(universe) * 0.5 else "success"
        )
        run_log.finish_run(
            run_id, status=status, returncode=0 if n_err == 0 else 1,
            rows_inserted=n_proposal, codes_attempted=len(universe),
            codes_succeeded=len(universe) - n_err, failed_codes=failed or None,
            error_msg=last_err if n_err else None,
        )
        print("\n" + "=" * 70)
        print(f"DRIFT SUMMARY  judged={len(universe)}  ⚑proposals={n_proposal}  "
              f"agree={n_agree}  low_conf={n_low}  no_change={n_nochange}  "
              f"dismissed_skip={n_dismissed}  err={n_err}  "
              f"elapsed={(time.time()-t0)/60:.1f}min")
        print("=" * 70)
        if n_proposal:
            print(f"⚑ {n_proposal} 筆改分類提案待人工核准（/tag-review 頁）")
        return 0 if n_err == 0 else 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
