"""ETL: 對 announcements.content 跑 Gemini → 寫入 cross_stock_impacts。

Pipeline:
  1. 選 scope（**預設全市場**；--codes / --watchlist-only 可縮）+ 回溯 N 天
  2. SELECT announcements WHERE content NOT NULL AND impacts_analyzed_at IS NULL
  3. 對每筆呼叫 api.announcement_analyzer.analyze_announcement(...)
  4. LLM 回 impacts → 解析 affected name/code → INSERT OR REPLACE 到 cross_stock_impacts
  5. UPDATE announcements.impacts_analyzed_at（即使 impacts 為空也標，避免重跑）

Name 解析（2026-09 反轉優先序，見 _resolve_stock_id）:
  - **先**拿 LLM 給的 name 在 stock_universe.stock_name 做雙向 substring 比對
    （考量到 FinMind 名稱常為簡稱：世界(5347) vs LLM 回的「世界先進」）
  - 名稱解析不出時**才**退回 LLM 自己給的 stock_id，且要通過名稱相容性檢查
  - 仍解析不到 → 丟掉（境外子公司、未上市同名）

Run:
  python -m etl.analyze_announcements                 # 全市場 scope，回溯 30 天
  python -m etl.analyze_announcements --codes 2330,5347 --days 14
  python -m etl.analyze_announcements --all-recent    # 全市場（重）
  python -m etl.analyze_announcements --dry-run --limit 5
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from api import llm
from api.announcement_analyzer import analyze_announcement
from etl import run_log
from etl.db import connect, load_watchlist

# 同 update_news.MAX_ANALYZE_ATTEMPTS：跨 cron run 的放棄門檻。llm.py 內的 RETRY_MAX
# 擋瞬時抖動，這層擋「後端整段壞掉」，必須跨 run 才等得到修復。
MAX_ANALYZE_ATTEMPTS = 6

# Subject 預過濾（2026-05-22 加，省 LLM 成本 ~70%）
# 這些公告型態 LLM 永遠標中性 + 無 cross_stock_impacts，直接 rule-skip 不打 Gemini。
# (regex, category_label) — category_label 寫進 self_summary 給 UI 顯示是哪類例行
ROUTINE_PATTERNS: list[tuple[re.Pattern, str]] = [
    # 證券買賣（含子公司）— 「處分聯能」這類點到具體公司名不會 match (沒「有價證券」字)
    (re.compile(r"取得固定收益證券|處分固定收益證券|代子公司.*公告(取得|處分)有價證券|取得.*公司債(?!.*股權)"), "例行有價證券買賣"),
    # 股利
    # 2026-08 補漏：「除息基準日」「訂定除息基準日」原本只認「除息*交易*日」
    (re.compile(
        r"股利分派|除息(交易日|基準日)|除權.*(交易日|基準日)"
        r"|(訂定|公告).*除[息權].*基準日"
        r"|現金股利.*(發放|基準日|分派|配息)|股票股利|每股配發|分派盈餘"
    ), "例行股利政策"),
    # 員工股獎 / 庫藏股
    (re.compile(r"限制員工權利新股|員工酬勞.*股票|員工認股"), "員工股獎"),
    (re.compile(r"庫藏股.*(註銷|執行|轉讓|買回)"), "庫藏股操作"),
    # 財報 (通過 + 更正)；雙向 word order
    (re.compile(r"(財務報告|財務報表).*(董事會(決議|通過)|業經.*通過)|董事會(決議|通過).*財務報(告|表)|每股盈餘|單獨自結|更正.*財務報(告|表)|更正.*iXBRL|更正.*揭露"), "季報通過/更正"),
    # 發債
    (re.compile(r"無擔保(普通)?公司債|綠色債券|可轉換公司債|有擔保.*公司債|海外可轉換"), "例行發債"),
    # 法說 / 各種說明會（含 English Conference / Summit / Forum）
    # 2026-05-23: 加 Summit (大摩 Asia AI Summit case) + Forum 防漏
    (re.compile(r"(受邀參加|舉辦|召開).*(法說|論壇|說明會|科技日|法人說明|[Cc]onference|[Ss]ummit|[Ff]orum)|機構投資人說明會|投資人說明會"), "法說/說明會"),
    # 治理（董監改選 + 委員會 + 低階主管異動 + 代理發言人 + 變更會計師 + 解除競業）
    # 2026-08 補漏：原本 `董事.*改選` 只認「董事」在前的詞序，但實際標題多是
    # 「股東常會(全面)改選第十屆董事」「改選董事及監察人」——改選在前，全部漏接
    # （待辦積壓裡光這類就 176 則）。同時補：董事長「推舉/推選/異動」（原本只有
    # 「選任」）、「薪資報酬委員會」（原本只列薪酬/審計/永續發展）、當選名單。
    (re.compile(
        r"董事.*改選|監察人.*改選|董事.*補選"
        r"|改選.*(董事|監察人)|全面改選"
        r"|當選名單"
        r"|(選任|推舉|推選|解任).*董事長|董事長.*異動"
        r"|(薪酬|薪資報酬|審計|永續發展|提名|風險管理)委員會.*(委員|成員|名單|任期)"
        r"|代理發言人.*異動|資安長.*(辭職|異動)|內部稽核主管.*異動"
        r"|法人董事.*指派|代表人.*(更換|改派)|變更.*會計師|會計師.*變更"
        r"|解除.*競業禁止|通過解除.*競業"
    ), "公司治理例行"),
    # 股東會（含「相關事宜」「新增議案」）
    # 2026-08 補漏：原本 `股東(常|臨時|大)會` 硬性要求中間那個字，
    # 「股東會重要決議事項」這種寫法整批漏接。
    (re.compile(r"股東(常|臨時|大)?會.*(召開|決議|重要決議|相關事宜|新增議案|議案|當選)"), "股東會"),
    # 減資 / 現金增資（例行型；substantive 大規模增資仍會被 LLM 判斷）
    (re.compile(r"現金減資|減資.*變更登記|限制員工權利新股.*減資|現金增資.*基準日|現金增資.*發行(新股|價格)|延長.*募集|現金增資認股基準日"), "減資/現金增資例行"),
    # 月營收
    (re.compile(r"月營收(自結|公告)|每月營收"), "月營收公告"),
    # 衍生性商品 / 集團內部資金資產（補充交易資訊 / 集團 inter-co）
    (re.compile(r"衍生性商品.*(交易|資訊)|衍生性金融商品"), "衍生性商品例行"),
    (re.compile(r"資金貸與.*他人|貸與.*營運資金|代子公司.*貸與|背書保證.*(更新|變動)|取得.*使用權資產|終止.*使用權"), "集團內部資金/資產"),
    # 補充早先公告（通常後續澄清，本來首發公告已被獨立 analyze 過）
    (re.compile(r"^更正本公司|^補充本公司|^更正公告|^補充公告"), "補充/更正"),
]


def _classify_routine(subject: str) -> str | None:
    """若 subject 屬例行 pattern，回 category label；否則 None。

    回 label → caller 跳過 LLM、直接寫 self_sentiment='中性' + 此 label 進 self_summary。
    """
    if not subject:
        return None
    for pat, label in ROUTINE_PATTERNS:
        if pat.search(subject):
            return label
    return None

# 避免大量 retry 拖垮，每篇 max wait 已在 analyzer 內部處理
# 連續 LLM 中間 throttle 預設 0（Gemini 沒嚴格 QPS 限制）
DEFAULT_THROTTLE_SEC = 0.0
DEFAULT_DAYS = 30


# ====== CLI ======

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--codes", help="逗號分隔 source codes，取代預設全市場 scope")
    scope.add_argument(
        "--watchlist-only",
        action="store_true",
        help="只跑 watchlist scope（舊行為，2026-05 起預設改全市場）",
    )
    scope.add_argument(
        "--all-recent",
        action="store_true",
        help="（deprecated alias，預設已是全市場 scope）",
    )
    p.add_argument("--days", type=int, default=DEFAULT_DAYS, help=f"回溯天數，預設 {DEFAULT_DAYS}")
    p.add_argument("--limit", type=int, help="最多分析 N 篇（cost control）")
    p.add_argument("--throttle", type=float, default=DEFAULT_THROTTLE_SEC)
    p.add_argument(
        "--workers", type=int, default=1,
        help="LLM 併發數（預設 1 = 循序，每日 cron 用）。回補積壓時調高；"
             "總速率仍受 llm-gateway 的兩層 rpm 管控（key 240 / NIM 後端 38）。",
    )
    p.add_argument("--dry-run", action="store_true", help="只估算會分析多少篇")
    return p.parse_args()


def _get_targets(conn, args) -> list[tuple[str, str, int, str, str, str]]:
    """回傳 [(announce_date, stock_id, serial_number, company_name, subject, content), ...]"""
    cutoff = (date.today() - timedelta(days=args.days)).isoformat()
    base = (
        "SELECT announce_date, stock_id, serial_number, company_name, subject, content "
        "FROM announcements "
        "WHERE content IS NOT NULL AND impacts_analyzed_at IS NULL "
        f"AND impacts_analyze_attempts < {MAX_ANALYZE_ATTEMPTS} "
        "AND announce_date >= ? "
    )
    params: list = [cutoff]
    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        qm = ",".join("?" * len(codes))
        base += f"AND stock_id IN ({qm}) "
        params.extend(codes)
    elif args.watchlist_only:
        codes = load_watchlist(conn)
        if not codes:
            return []
        qm = ",".join("?" * len(codes))
        base += f"AND stock_id IN ({qm}) "
        params.extend(codes)
    # else: 預設全市場 scope（含 --all-recent 的舊 alias 行為）
    base += "ORDER BY announce_date DESC, announce_time DESC"
    if args.limit:
        base += f" LIMIT {int(args.limit)}"
    return conn.execute(base, params).fetchall()


# ====== Name → code resolver ======

def _build_name_index(conn) -> dict[str, str]:
    """stock_name (短名) → stock_id。FinMind 簡稱型，e.g. '世界'→'5347'。"""
    rows = conn.execute(
        "SELECT stock_id, stock_name FROM stock_universe WHERE category='common'"
    ).fetchall()
    return {r[1]: r[0] for r in rows if r[1]}


# LLM 代號可信度門檻：universe 簡稱有幾成的字出現在 LLM 給的公司全名裡。
# 0.5 是實證挑的 —— 「中信金」vs「中國信託商業銀行」= 0.67 過關（子公司→母控股，
# 合法對應），「欣興」vs「華東科技」= 0.0 擋掉（純幻覺代號）。
_LLM_CODE_NAME_MATCH_MIN = 0.5
# universe 簡稱的市場後綴，做字元比對前要剝掉（「東明-KY」vs「開曼東明控股」
# 若把 -KY 算進分母會被誤殺）
_UNAME_SUFFIX_RE = re.compile(r"(-KY|-DR|\*)+$")


def _uname_core(uname: str) -> str:
    return _UNAME_SUFFIX_RE.sub("", uname)


def _name_supports_code(code: str, llm_name: str, code_to_name: dict[str, str]) -> bool:
    """LLM 給的代號與它自己給的公司名是否相容（防幻覺代號）。"""
    core = _uname_core(code_to_name.get(code, ""))
    if not core or not llm_name:
        return False
    hit = sum(1 for ch in core if ch in llm_name)
    return hit / len(core) >= _LLM_CODE_NAME_MATCH_MIN


def _resolve_stock_id(
    *,
    llm_stock_id: str | None,
    llm_name: str,
    valid_codes: set[str],
    name_to_code: dict[str, str],
    code_to_name: dict[str, str] | None = None,
) -> str | None:
    """LLM 給的 (stock_id, name) → 真正的 stock_id；無解析回 None。

    **優先序：名稱 > LLM 代號**（2026-09 反轉）。原本是「代號只要存在於 universe
    就直接採用」，但 LLM 會生出語法合法、語意錯誤的代號（實證：華新 2026-08-13
    處分「華東科技」的公告，LLM 填 stock_id='3037'（欣興），該碼確實存在於
    universe → 短路成立，正確的名稱解析（華東=8110）根本沒機會跑，於是欣興的
    個股頁長出一則華新的公告。全表 2,874 筆裡有 433 筆是這樣錯掛的）。

    名稱解析不出時才退回 LLM 代號（「台灣積體電路製造股份有限公司」這種全名
    substring 比對不到 universe 的「台積電」，只有 LLM 代號救得回來），但要先
    通過 `_name_supports_code` 的字元相容性檢查。
    """
    code_to_name = code_to_name or {c: n for n, c in name_to_code.items()}

    # 1) 名稱優先 —— 精確匹配（universe 名稱多為簡稱）
    if llm_name:
        if llm_name in name_to_code:
            return name_to_code[llm_name]
        # 雙向 substring：「世界」在 「世界先進」裡，或反向
        # 防呆: universe name 至少 2 字，避免「光」誤命中
        hits = [
            code for uname, code in name_to_code.items()
            if len(uname) >= 2 and (uname in llm_name or llm_name in uname)
        ]
        if len(hits) == 1:
            return hits[0]

    # 2) 名稱解析不出 → 才信 LLM 代號，且代號要跟它給的名字對得起來
    if (
        llm_stock_id
        and llm_stock_id in valid_codes
        and _name_supports_code(llm_stock_id, llm_name, code_to_name)
    ):
        return llm_stock_id
    return None  # 多檔 / 無 / 代號與名稱矛盾 → 放棄


# ====== Main ======

def main() -> int:
    args = parse_args()
    run_id = run_log.start_run("analyze_announcements", source=llm.run_source())
    rows_written = 0
    analyzed_n = 0
    error_n = 0
    try:
        conn = connect()
        try:
            targets = _get_targets(conn, args)
            print(f"Target announcements: {len(targets)} 篇 / 回溯 {args.days} 天")
            if args.dry_run:
                run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0)
                return 0
            if not targets:
                run_log.finish_run(run_id, "success", returncode=0, rows_inserted=0)
                return 0

            valid_codes = {
                r[0] for r in conn.execute(
                    "SELECT stock_id FROM stock_universe WHERE category='common'"
                ).fetchall()
            }
            name_to_code = _build_name_index(conn)
            code_to_name = {c: n for n, c in name_to_code.items()}

            skipped_routine = 0
            workers = max(1, getattr(args, "workers", 1))

            def _call(t):
                """只做 LLM 呼叫，不碰 DB —— 併發時跑在 worker thread 上。
                例行公告（rule-skip）不會走到這裡，見下方主迴圈。"""
                ad, sid, serial, cname, subj, content = t
                try:
                    return t, analyze_announcement(
                        src_stock_id=sid,
                        src_company_name=cname or "",
                        subject=subj or "",
                        content=content,
                    ), None
                except Exception as e:  # noqa: BLE001
                    return t, None, e

            # 併發只提高 in-flight 數，總速率仍受 gateway 的 RPM 節流管；DB 寫入
            # 全留主執行緒（sqlite 連線不跨 thread），逐筆 commit 保住中斷前的進度。
            llm_targets = [t for t in targets if _classify_routine(t[4] or "") is None]
            pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
            pending = (
                pool.map(_call, llm_targets) if pool
                else (_call(t) for t in llm_targets)
            )
            pending_iter = iter(pending)

            for i, (ad, sid, serial, cname, subj, content) in enumerate(targets, 1):
                # Subject 預過濾：例行公告永遠中性 → rule-skip 不打 LLM
                routine_label = _classify_routine(subj or "")
                if routine_label is not None:
                    conn.execute(
                        """UPDATE announcements
                           SET impacts_analyzed_at = ?, impacts_analyze_error = NULL,
                               impacts_analyze_attempts = impacts_analyze_attempts + 1,
                               self_sentiment = '中性',
                               self_summary = ?
                           WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                        (
                            datetime.now().isoformat(timespec="seconds"),
                            f"例行公告（{routine_label}），規則跳過 LLM",
                            ad, sid, serial,
                        ),
                    )
                    conn.commit()
                    skipped_routine += 1
                    analyzed_n += 1
                    print(f"  [{i}/{len(targets)}] {ad} {sid}#{serial} routine={routine_label} (LLM skipped)")
                    continue

                _t, result, exc = next(pending_iter)
                if exc is not None:
                    e = exc
                    err = f"analyze_failed: {e}"[:300]
                    if isinstance(e, llm.ProviderUnavailable):
                        # provider 打不通 = 沒被評估過，不計次（同 update_news）
                        conn.execute(
                            """UPDATE announcements SET impacts_analyze_error = ?
                               WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                            (err, ad, sid, serial),
                        )
                        conn.commit()
                        error_n += 1
                        print(f"  [{i}/{len(targets)}] {ad} {sid}#{serial} 限流跳過（不計次）", file=sys.stderr)
                        continue
                    # 一律只累加 attempts、**不** mark impacts_analyzed_at。
                    #
                    # 舊版把「非 503/429/timeout」一律當 permanent 直接封存，但
                    # 2026-08 事故證明那個二分法是錯的：模型 EOL 回 410、
                    # response_format 不相容回 400，兩者都不在 transient 名單裡，
                    # 卻都是「修好設定就會成功」——結果 6,819 則公告被永久封存。
                    # 改用次數上限：故障期間最多白打 MAX_ANALYZE_ATTEMPTS 次
                    # （額度可控），修好後積壓自動重跑。
                    conn.execute(
                        """UPDATE announcements
                           SET impacts_analyze_error = ?,
                               impacts_analyze_attempts = impacts_analyze_attempts + 1
                           WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                        (err, ad, sid, serial),
                    )
                    conn.commit()
                    error_n += 1
                    print(f"  [{i}/{len(targets)}] {ad} {sid}#{serial} ERROR (will retry): {err}", file=sys.stderr)
                    continue

                impacts = result.get("impacts", [])
                resolved_rows = []
                dropped = []
                for imp in impacts:
                    aff_code = _resolve_stock_id(
                        llm_stock_id=imp.get("stock_id"),
                        llm_name=imp.get("name") or "",
                        valid_codes=valid_codes,
                        name_to_code=name_to_code,
                        code_to_name=code_to_name,
                    )
                    # source 不能列為自己的 affected
                    if aff_code is None or aff_code == sid:
                        dropped.append(imp.get("name"))
                        continue
                    resolved_rows.append((
                        ad, sid, serial, aff_code, imp.get("name"),
                        imp["relationship_type"], imp["direction"],
                        imp.get("summary"), imp.get("confidence"),
                        result.get("analyzer_model") or llm.current_model(),
                        datetime.now().isoformat(timespec="seconds"),
                    ))

                if resolved_rows:
                    conn.executemany(
                        """INSERT OR REPLACE INTO cross_stock_impacts
                           (src_announce_date, src_stock_id, src_serial_number,
                            affected_stock_id, affected_name, relationship_type,
                            direction, summary, confidence, analyzer_model, analyzed_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        resolved_rows,
                    )
                    rows_written += len(resolved_rows)

                self_sentiment = result.get("self_sentiment")
                self_summary = result.get("self_summary")
                conn.execute(
                    """UPDATE announcements
                       SET impacts_analyzed_at = ?, impacts_analyze_error = NULL,
                           impacts_analyze_attempts = impacts_analyze_attempts + 1,
                           self_sentiment = ?, self_summary = ?
                       WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                    (
                        datetime.now().isoformat(timespec="seconds"),
                        self_sentiment, self_summary,
                        ad, sid, serial,
                    ),
                )
                conn.commit()
                analyzed_n += 1
                msg = (
                    f"  [{i}/{len(targets)}] {ad} {sid}#{serial} → "
                    f"impacts={len(impacts)} resolved={len(resolved_rows)}"
                )
                if dropped:
                    msg += f" dropped={dropped}"
                print(msg)
                if args.throttle and workers <= 1:
                    time.sleep(args.throttle)

            if pool:
                pool.shutdown(wait=True)

            llm_called = analyzed_n - skipped_routine
            print(
                f"\nSummary: analyzed={analyzed_n} (LLM={llm_called} + routine-skip={skipped_routine}) "
                f"errors={error_n} cross_stock_impacts rows written={rows_written}"
            )
        finally:
            conn.close()

        run_log.finish_run(
            run_id,
            # 有分析失敗就不是 success —— 比照 update_news，別讓故障躲在綠燈後面
            "success" if not error_n else "partial",
            returncode=0,
            rows_inserted=rows_written,
            error_msg=(
                None if not error_n
                else f"{error_n}/{analyzed_n + error_n} announcements failed analyze"
            ),
            codes_attempted=analyzed_n + error_n,
            codes_succeeded=analyzed_n,
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error",
            returncode=1,
            error_msg=str(e),
            rows_inserted=rows_written,
        )
        raise


if __name__ == "__main__":
    sys.exit(main())
