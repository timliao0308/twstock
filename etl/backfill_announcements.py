"""ETL: 從 MOPS 逐檔月份 listing 回補**遺失的**重大訊息 → `announcements`。

為什麼需要這支（2026-09 事故）:
  `etl/update_announcements.py` 打的 `t05sr01_1` 是「**今日**」的 rolling snapshot、
  **沒有日期參數** —— 當天沒抓到就永久遺失。2026-08-27 ~ 09-05 因為該步驟被排在
  7 小時的 FinMind pipeline 之後、跑到隔天 01:34 才執行，snapshot 已翻頁，
  每天只進 1~13 筆（正常 ~200 筆）。排程已修（見 scripts/run_announcements_sync.sh），
  但**已經漏掉的那些天只能靠這支補**。

唯一能回溯的來源是 `ajax_t05st01` 的**逐檔月份 listing**（跟
`update_announcement_content.py` 抓內文用的是同一支），所以成本是
「檔數 × 月份數」次 HTTP，而不是一天一次。

⚠️ **serial_number 是合成的**:
  announcements 的 PK 是 (announce_date, stock_id, serial_number)，其中
  `serial_number` 來自 snapshot API 的 `serialNumber`；listing 只給 `seq_no`，
  兩者**不是同一個編號系統**。回補列一律用 `-seq_no`（負數）當 serial，
  保證跟真 snapshot 列（正數）永不撞 PK。判斷「這筆是不是已經有了」靠
  (announce_date, stock_id, announce_time, normalized subject) 而不是 serial。

Run:
  # 回補 2026-08-27 ~ 09-05 全市場（~2,000 檔 × 2 個月，1.2s/req ≈ 80 min）
  python -m etl.backfill_announcements --start 2026-08-27 --end 2026-09-05

  # 只補 660 檔主 universe（≈ 26 min），並在同一輪順手抓內文
  python -m etl.backfill_announcements --start 2026-08-27 --end 2026-09-05 \\
      --from-universe 100 --with-content

  python -m etl.backfill_announcements --codes 2330,5347 --start 2026-08-27 --dry-run

回補完**要手動補跑分析** —— 排程的 `analyze_announcements` 是 `--days 3`，
搆不到十天前的列：
  python -m etl.update_announcement_content --days 14 --throttle 1.0   # 沒用 --with-content 才需要
  python -m etl.analyze_announcements --days 14 --workers 8
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, timedelta

import requests

from etl import run_log
from etl.db import connect
from etl.update_announcement_content import (
    DEFAULT_THROTTLE_SEC,
    _fetch_detail,
    _fetch_listing,
    _get_market_map,
    _months_between,
    _normalize_subject,
    parse_detail_content,
    parse_listing_rows,
)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--codes", help="逗號分隔 codes，取代預設全市場 scope")
    scope.add_argument(
        "--from-universe", type=float, metavar="億",
        help="只補市值 ≥ N 億的個股（用最新 market_cap_snapshot）。預設不設 = 全市場 common",
    )
    p.add_argument("--start", help="回補起日 YYYY-MM-DD（預設 30 天前）")
    p.add_argument("--end", help="回補迄日 YYYY-MM-DD（預設今天）")
    p.add_argument(
        "--with-content", action="store_true",
        help="同一輪順手抓「說明」內文。不加的話回補列 content 為 NULL，"
             "由 update_announcement_content 之後補（但那等於再跑一輪 listing）",
    )
    p.add_argument("--throttle", type=float, default=DEFAULT_THROTTLE_SEC)
    p.add_argument("--limit", type=int, help="最多處理 N 檔（debug 用）")
    p.add_argument("--dry-run", action="store_true", help="不寫 DB，只報告會補多少筆")
    return p.parse_args()


def load_scope(conn, args) -> list[str]:
    if args.codes:
        return [c.strip() for c in args.codes.split(",") if c.strip()]
    if args.from_universe is not None:
        rows = conn.execute(
            """
            SELECT u.stock_id FROM stock_universe u
            JOIN market_cap_snapshot m ON m.stock_id = u.stock_id
            WHERE u.category = 'common'
              AND m.snapshot_date = (
                    SELECT MAX(snapshot_date) FROM market_cap_snapshot m2
                    WHERE m2.stock_id = u.stock_id
                  )
              AND m.market_cap >= ?
            ORDER BY u.stock_id
            """,
            (args.from_universe * 100_000_000,),
        ).fetchall()
        return [r[0] for r in rows]
    rows = conn.execute(
        "SELECT stock_id FROM stock_universe WHERE category='common' ORDER BY stock_id"
    ).fetchall()
    return [r[0] for r in rows]


def _existing_keys(conn, code: str, start: str, end: str) -> set[tuple[str, str, str]]:
    """該檔在區間內已有的 (announce_date, announce_time, normalized subject)。"""
    rows = conn.execute(
        """SELECT announce_date, announce_time, subject FROM announcements
           WHERE stock_id = ? AND announce_date BETWEEN ? AND ?""",
        (code, start, end),
    ).fetchall()
    return {(r[0], r[1], _normalize_subject(r[2])) for r in rows}


def _company_name(conn, code: str) -> str | None:
    """優先用同檔既有公告的簡稱，退而求其次用 stock_universe。

    留 NULL 的話 analyze_announcements 傳給 LLM 的 src_company_name 會變成
    「(未提供)」，prompt 品質直接掉一階 —— 那支 prompt 整段都在對公司名說話。
    """
    row = conn.execute(
        """SELECT company_name FROM announcements
           WHERE stock_id = ? AND company_name IS NOT NULL
           ORDER BY announce_date DESC LIMIT 1""",
        (code,),
    ).fetchone()
    if row:
        return row[0]
    row = conn.execute(
        "SELECT stock_name FROM stock_universe WHERE stock_id = ?", (code,)
    ).fetchone()
    return row[0] if row else None


def process_code(
    conn, session, code: str, typek: str, start: str, end: str,
    throttle: float, with_content: bool, dry_run: bool,
) -> dict:
    """回補單檔。回 {code, found, inserted, filled, errors}。"""
    months = _months_between(date.fromisoformat(start), date.fromisoformat(end))
    listing_rows: list[dict] = []
    errors = 0
    for roc_y, m in months:
        try:
            listing_rows.extend(parse_listing_rows(_fetch_listing(session, code, roc_y, m, typek)))
        except Exception as e:  # noqa: BLE001
            print(f"  [{code}] listing {roc_y}/{m:02d} failed: {e}", file=sys.stderr)
            errors += 1
        time.sleep(throttle)

    in_range = [r for r in listing_rows if start <= r["announce_date"] <= end]
    have = _existing_keys(conn, code, start, end)
    # 跨月 listing 會回同一筆（MOPS 的月份 listing 邊界是 rolling 的），所以 `have`
    # 之外還要對 in_range 自身去重 —— 否則同一則公告會被抓兩次內文、第二次的
    # INSERT OR IGNORE 又被 PK 擋掉（首跑實證 missing=3037 但 inserted 只有 2908）。
    missing = []
    seen: set[tuple[str, str, str]] = set()
    for r in in_range:
        key = (r["announce_date"], r["announce_time"], _normalize_subject(r["subject"]))
        if key in have or key in seen:
            continue
        seen.add(key)
        missing.append(r)
    if dry_run or not missing:
        return {"code": code, "found": len(in_range), "missing": len(missing),
                "inserted": 0, "filled": 0, "errors": errors}

    now_iso = datetime.now().isoformat(timespec="seconds")
    cname = _company_name(conn, code)
    inserted = 0
    filled = 0
    for r in missing:
        content = None
        if with_content:
            try:
                ad = date.fromisoformat(r["announce_date"])
                content = parse_detail_content(_fetch_detail(
                    session, code, ad.year - 1911, ad.month,
                    r["seq_no"], r["spoke_date"], r["spoke_time"],
                    r.get("typek") or typek,
                ))
            except Exception as e:  # noqa: BLE001
                print(f"  [{code}] detail {r['announce_date']} failed: {e}", file=sys.stderr)
                errors += 1
            time.sleep(throttle)

        cur = conn.execute(
            """INSERT OR IGNORE INTO announcements
               (announce_date, announce_time, stock_id, company_name, subject,
                serial_number, fetched_at, content, content_fetched_at,
                content_error, mops_seq_no, mops_spoke_time)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                r["announce_date"], r["announce_time"], code, cname, r["subject"],
                # 合成 serial：listing 的 seq_no 取負，跟 snapshot 的正數 serialNumber
                # 永不衝突。真正的去重靠上面 `have` 的 (date, time, subject) 比對。
                -int(r["seq_no"]),
                now_iso,
                content,
                now_iso if with_content else None,
                None if (content or not with_content) else "no_content_cell",
                int(r["seq_no"]), r["spoke_time"],
            ),
        )
        inserted += cur.rowcount or 0
        if content:
            filled += 1
    conn.commit()
    return {"code": code, "found": len(in_range), "missing": len(missing),
            "inserted": inserted, "filled": filled, "errors": errors}


def main() -> int:
    args = parse_args()
    end = args.end or date.today().isoformat()
    start = args.start or (date.today() - timedelta(days=30)).isoformat()
    if start > end:
        print(f"--start ({start}) 晚於 --end ({end})", file=sys.stderr)
        return 2

    run_id = run_log.start_run("backfill_announcements", source="mops")
    total_inserted = 0
    stats: list[dict] = []
    codes: list[str] = []
    try:
        conn = connect()
        try:
            codes = load_scope(conn, args)
            if args.limit:
                codes = codes[: args.limit]
            months = len(_months_between(date.fromisoformat(start), date.fromisoformat(end)))
            est_min = len(codes) * months * args.throttle / 60
            print(
                f"Backfill {start} ~ {end}｜{len(codes)} 檔 × {months} 個月"
                f"｜throttle {args.throttle}s ≈ {est_min:.0f} min"
                f"{'（含內文）' if args.with_content else ''}"
            )

            market_map = _get_market_map(conn, codes)
            session = requests.Session()
            for i, code in enumerate(codes, 1):
                try:
                    s = process_code(
                        conn, session, code, market_map.get(code, "sii"),
                        start, end, args.throttle, args.with_content, args.dry_run,
                    )
                except Exception as e:  # noqa: BLE001
                    print(f"  [{code}] FAILED: {e}", file=sys.stderr)
                    s = {"code": code, "found": 0, "missing": 0,
                         "inserted": 0, "filled": 0, "errors": 1}
                stats.append(s)
                if s["missing"]:
                    print(
                        f"  [{i}/{len(codes)}] {code}: listing={s['found']} "
                        f"missing={s['missing']} inserted={s['inserted']} filled={s['filled']}"
                    )

            total_inserted = sum(s["inserted"] for s in stats)
            print(
                f"\nSummary: codes={len(codes)} "
                f"listing_rows={sum(s['found'] for s in stats)} "
                f"missing={sum(s['missing'] for s in stats)} "
                f"inserted={total_inserted} "
                f"content_filled={sum(s['filled'] for s in stats)} "
                f"errors={sum(s['errors'] for s in stats)}"
            )
        finally:
            conn.close()

        failed = [s["code"] for s in stats if s["errors"] > 0]
        run_log.finish_run(
            run_id,
            # 有失敗一律 partial —— 見 開發筆記「ETL 收尾狀態回報」那條硬規則
            "success" if not failed else "partial",
            returncode=0,
            rows_inserted=total_inserted,
            error_msg=None if not failed else f"{len(failed)}/{len(codes)} codes had fetch errors",
            codes_attempted=len(codes),
            codes_succeeded=len(codes) - len(failed),
            failed_codes=failed,
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error", returncode=1, error_msg=str(e), rows_inserted=total_inserted,
        )
        raise


if __name__ == "__main__":
    sys.exit(main())
