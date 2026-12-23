"""ETL: 補抓 MOPS 重大訊息「說明」全文回填到 announcements.content。

Source: `https://mopsov.twse.com.tw/mops/web/ajax_t05st01`（兩階段）
  step=1 → 月份 listing（HTML 表格，含 onclick handler 透露 seq_no + spoke_time HHMMSS）
  step=2 → 單筆 detail（HTML 表格，「說明」cell 為主文）

註：MOPS 新版 `mops.twse.com.tw/mops/web/ajax_t05st02` 有 WAF 擋；舊版
`mopsov.twse.com.tw` 沒擋。endpoint 是 mopsov，但對外仍是同一份 MOPS 資料。

工作流程：
  1. 依 scope（**預設全市場**；--codes / --watchlist-only 可縮）+ 月份回溯，
     並跳過結構性抓不到內文的列（見 _SKIP_UNFETCHABLE_SQL）
  2. 對每個 (code, ROC-year, month) 打 listing → 解析 rows
  3. 跟 DB announcements 對齊（announce_date + HH:MM + subject）
  4. 對未抓內文的列 → 打 detail → 抓「說明」cell → 寫入 content
  5. throttle 預設 1.2 s/篇（避免觸發 WAF / 過熱）

Run:
  python -m etl.update_announcement_content                 # 預設：全市場最近 N 天，content NULL 的補抓
  python -m etl.update_announcement_content --days 30        # 回溯 30 天
  python -m etl.update_announcement_content --codes 2330,5347
  python -m etl.update_announcement_content --watchlist-only # 只跑 watchlist
  python -m etl.update_announcement_content --dry-run        # 只報告會抓多少篇
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import date, datetime, timedelta

import requests
from bs4 import BeautifulSoup

from etl import run_log
from etl.db import DB_PATH, connect, load_watchlist

LISTING_URL = "https://mopsov.twse.com.tw/mops/web/ajax_t05st01"
DETAIL_URL = LISTING_URL  # 同 URL，step 區分

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Referer": "https://mopsov.twse.com.tw/mops/web/ajax_t05st01",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}

DEFAULT_THROTTLE_SEC = 1.2
DEFAULT_DAYS = 30
TIMEOUT = 20


# ====== utils ======

def _iso_to_roc(d: date) -> tuple[int, int]:
    """('2026-05-18') → (115, 5)."""
    return d.year - 1911, d.month


def _market_to_typek(market: str | None) -> str:
    """stock_universe.market ('twse'/'tpex') → MOPS TYPEK ('sii'/'otc')."""
    if market == "tpex":
        return "otc"
    return "sii"  # twse + 未知都當上市


def _months_between(start: date, end: date) -> list[tuple[int, int]]:
    """回傳 [(ROC_year, month)] inclusive，舊到新。"""
    out: list[tuple[int, int]] = []
    cur = date(start.year, start.month, 1)
    last = date(end.year, end.month, 1)
    while cur <= last:
        out.append((cur.year - 1911, cur.month))
        # next month
        if cur.month == 12:
            cur = date(cur.year + 1, 1, 1)
        else:
            cur = date(cur.year, cur.month + 1, 1)
    return out


# ====== HTTP ======

def _fetch_listing(session: requests.Session, co_id: str, roc_year: int, month: int, typek: str) -> str:
    """打 step=1 月份 listing → HTML。"""
    data = {
        "step": "1",
        "firstin": "true",
        "off": "1",
        "queryName": "co_id",
        "inpuType": "co_id",
        "TYPEK": "all",
        "co_id": co_id,
        "year": str(roc_year),
        "month": f"{month:02d}",
    }
    r = session.post(LISTING_URL, data=data, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    r.encoding = "utf-8"  # mopsov 預設 latin-1，需強制
    return r.text


def _fetch_detail(
    session: requests.Session,
    co_id: str,
    roc_year: int,
    month: int,
    seq_no: str,
    spoke_date: str,
    spoke_time: str,
    typek: str,
) -> str:
    """打 step=2 detail → HTML。"""
    data = {
        "firstin": "true",
        "TYPEK": typek,
        "year": str(roc_year),
        "month": f"{month:02d}",
        "co_id": co_id,
        "spoke_date": spoke_date,      # YYYYMMDD
        "spoke_time": spoke_time,      # HHMMSS
        "seq_no": seq_no,
        "step": "2",
        "off": "1",
    }
    r = session.post(DETAIL_URL, data=data, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text


# ====== Parsers ======

# onclick 的 JS 變數設定型態，例：
#   document.t05st01_fm.seq_no.value='3';
_ONCLICK_RE = re.compile(
    r"document\.t05st01_fm\.(\w+)\.value\s*=\s*'([^']*)'"
)


def parse_listing_rows(html: str) -> list[dict]:
    """從 listing HTML 抽每一筆公告。

    回傳每筆: {announce_date, announce_time, subject, seq_no, spoke_date, spoke_time, typek}
    announce_date 為 ISO 西元，announce_time 為 'HH:MM'（DB 存的格式）。
    typek 為 MOPS onclick 帶的 TYPEK（sii/otc/pub/rotc...），detail fetch 必須照用，
    不能自己用 market 猜 — 公開發行(pub)公司用 sii 去打 detail 會回「查無需求資料」。
    """
    soup = BeautifulSoup(html, "html.parser")
    rows: list[dict] = []
    for btn in soup.find_all("input", {"type": "button", "value": "詳細資料"}):
        oc = btn.get("onclick") or ""
        if "t05st01_fm" not in oc:
            continue
        vars_ = dict(_ONCLICK_RE.findall(oc))
        if not {"seq_no", "spoke_time", "spoke_date"}.issubset(vars_):
            continue
        # row = button 所在 <tr>
        tr = btn.find_parent("tr")
        if tr is None:
            continue
        tds = tr.find_all("td")
        # 預期欄位序: 代號 簡稱 發言日(ROC) 發言時間 主旨 [button]
        # 但有些 row 上面還有 colspan / 合併欄位，做防呆。
        if len(tds) < 5:
            continue
        date_roc = tds[2].get_text(strip=True).replace("\xa0", "").strip()
        time_str = tds[3].get_text(strip=True).replace("\xa0", "").strip()
        subject = tds[4].get_text(" ", strip=True).replace("\xa0", " ").strip()
        try:
            yroc, m, d = date_roc.split("/")
            iso = f"{int(yroc) + 1911:04d}-{int(m):02d}-{int(d):02d}"
        except ValueError:
            continue
        # time_str 格式 '19:12:13' → 取前 5 碼跟 announcements.announce_time ('HH:MM') 對齊
        hhmm = time_str[:5]
        rows.append({
            "announce_date": iso,
            "announce_time": hhmm,
            "subject": subject,
            "seq_no": vars_["seq_no"],
            "spoke_date": vars_["spoke_date"],
            "spoke_time": vars_["spoke_time"],
            "typek": vars_.get("TYPEK"),
        })
    return rows


def parse_detail_content(html: str) -> str | None:
    """從 detail HTML 抽「說明」cell 文字。

    HTML 結構: <td>說明</td><td colspan=5>內容</td>。
    找不到回 None。
    """
    soup = BeautifulSoup(html, "html.parser")
    for td in soup.find_all(["td", "th"]):
        text = td.get_text(strip=True).replace("\xa0", "")
        if text == "說明":
            # 同 row 的下一個 td 是說明內容
            tr = td.find_parent("tr")
            if tr is None:
                continue
            tds = tr.find_all(["td", "th"])
            # 找到 "說明" 的 index，下一個就是內容
            idx = tds.index(td)
            if idx + 1 < len(tds):
                body = tds[idx + 1].get_text("\n", strip=True)
                body = body.replace("\xa0", " ").strip()
                return body or None
    return None


# ====== ETL ======

# ====== 永久抓不到內文的兩類列（2026-09）======
# 這兩類每天重新進 target、每天回 no_match_in_listing，把本 ETL 的收尾狀態推成
# `partial`（實測 2026-09-07 是 9/12 codes had fetch errors）。**真的壞掉時就分不
# 出來了** —— 跟 2026-08 那批「無條件 success」是同一個病的鏡像：那次是永遠綠燈，
# 這次是永遠黃燈，兩者都讓狀態欄失去資訊量。
#
# (1) **DR 存託憑證**（`stock_universe.category='dr'`）：公告來自海外發行人，
#     `ajax_t05st01`（本國重大訊息 listing）根本不收錄。實證全表 118 筆、
#     成功 0 筆。
# (2) **「公告期間」型常設公告**（更名 / 面額變更）：MOPS 即時重大訊息 snapshot 在
#     公告期間內**每天重發**、每天配一個新 serial，但 listing 每月只出現一次（月初）。
#     首發那筆抓得到內文，之後的重發列永遠 no_match。實證 383 筆重發列成功 0 筆。
#     條件必須帶「已存在更早的同 (stock_id, subject) 列」，才只跳過重發、不誤殺首發。
#
# 為什麼不用單純的「同 subject 重複就跳過」：實測 90 天內同 (stock_id, subject) 重複
# 的列有 1,961 筆，其中 1,532 筆**是抓得到內文的真公告**（「澄清媒體報導」「公告本公司
# 取得機器設備」這種主旨本來就會重複），一律跳過會誤殺。「公告期間」是常設公告的
# 判別特徵，不能省。
_SKIP_UNFETCHABLE_SQL = """
          AND a.stock_id NOT IN (
                SELECT stock_id FROM stock_universe WHERE category = 'dr'
              )
          AND NOT (
                a.subject LIKE '%公告期間%'
            AND EXISTS (
                  SELECT 1 FROM announcements p
                  WHERE p.stock_id = a.stock_id
                    AND p.subject = a.subject
                    AND p.announce_date < a.announce_date
                )
              )
"""


def count_skipped_unfetchable(conn, days_back: int) -> int:
    """回溯窗口內被上述規則跳過的列數 —— 印出來，別讓跳過變成靜默行為。"""
    cutoff = (date.today() - timedelta(days=days_back)).isoformat()
    return conn.execute(
        f"""
        SELECT COUNT(*) FROM announcements a
        WHERE a.announce_date >= ?
          AND a.content IS NULL
          AND NOT (1=1 {_SKIP_UNFETCHABLE_SQL})
        """,
        (cutoff,),
    ).fetchone()[0]


def _get_scope(args, conn) -> list[str]:
    """回傳要處理的 stock_id list。

    優先順序：--codes > --watchlist-only > default (全市場最近 N 天有公告但 content 未抓)
    """
    if args.codes:
        return [c.strip() for c in args.codes.split(",") if c.strip()]
    if args.watchlist_only:
        return load_watchlist(conn)
    # 預設 (含已 deprecate 的 --all-recent flag)：全市場最近 N 天有公告且 content 未抓
    # content IS NULL 即視為待抓 — **不排除 content_error 非空的列**：MOPS listing/detail
    # 偶有暫時性失敗（listing 當晚還沒生出該筆、502、WAF），舊版排除 error 列 + 只跑 --days 1
    # → 失敗列永遠不再重試、永久卡「待抓」。改成只看 content IS NULL，下次 run 自動重試，
    # 失敗列隨窗口自然 age out（不會無限重試）。
    rows = conn.execute(
        f"""
        SELECT DISTINCT a.stock_id FROM announcements a
        WHERE a.announce_date >= ?
          AND a.content IS NULL
          {_SKIP_UNFETCHABLE_SQL}
        ORDER BY a.stock_id
        """,
        ((date.today() - timedelta(days=args.days)).isoformat(),),
    ).fetchall()
    return [r[0] for r in rows]


def _get_market_map(conn, codes: list[str]) -> dict[str, str]:
    """code → 'sii' / 'otc'。從 stock_universe 查；查不到默認 sii。"""
    if not codes:
        return {}
    qmarks = ",".join("?" * len(codes))
    rows = conn.execute(
        f"SELECT stock_id, market FROM stock_universe WHERE stock_id IN ({qmarks})",
        codes,
    ).fetchall()
    found = {r[0]: _market_to_typek(r[1]) for r in rows}
    # 沒在 universe 表的（多半是新股 / ETF / 已下市）默認 sii
    for c in codes:
        found.setdefault(c, "sii")
    return found


def _list_targets(conn, code: str, days_back: int) -> list[tuple[str, str, int, str]]:
    """回傳該 code 範圍內尚未抓內文的公告 PK + subject。

    Returns: [(announce_date, announce_time, serial_number, subject), ...]
    """
    cutoff = (date.today() - timedelta(days=days_back)).isoformat()
    rows = conn.execute(
        f"""
        SELECT a.announce_date, a.announce_time, a.serial_number, a.subject
        FROM announcements a
        WHERE a.stock_id = ?
          AND a.announce_date >= ?
          AND a.content IS NULL
          {_SKIP_UNFETCHABLE_SQL}
        ORDER BY a.announce_date, a.announce_time
        """,
        (code, cutoff),
    ).fetchall()
    return rows


def _normalize_subject(s: str) -> str:
    """subject 比對前 normalize：去全/半形空白、開頭 '本公司' 等都不動，只去多餘空格。"""
    return re.sub(r"\s+", "", s or "")


def _match_row(
    target: tuple[str, str, int, str],
    listing_rows: list[dict],
) -> dict | None:
    """從一個月的 listing 找對應的 announcement。

    Match key: announce_date + announce_time (HH:MM) + subject (normalized)。
    serial_number 跟 seq_no 不對齊，所以不用 serial 比。
    """
    ad, at, _serial, subj = target
    subj_norm = _normalize_subject(subj)
    candidates = [
        r for r in listing_rows
        if r["announce_date"] == ad and r["announce_time"] == at
    ]
    # 完全 subject 比中（normalized）
    for r in candidates:
        if _normalize_subject(r["subject"]) == subj_norm:
            return r
    # 同分秒只有一筆 → 直接用（容忍 MOPS 偶爾改字）
    if len(candidates) == 1:
        return candidates[0]
    return None


def process_code(
    conn,
    session: requests.Session,
    code: str,
    typek: str,
    days_back: int,
    throttle: float,
    dry_run: bool,
) -> dict:
    """處理單檔股票：列出 targets → 跨月份 listing fetch → 對齊 → fetch detail → update。"""
    targets = _list_targets(conn, code, days_back)
    if not targets:
        return {"code": code, "targets": 0, "matched": 0, "filled": 0, "errors": 0}

    # 算需要哪些月份
    dates = {t[0] for t in targets}
    start = date.fromisoformat(min(dates))
    end = date.fromisoformat(max(dates))
    months = _months_between(start, end)

    if dry_run:
        return {
            "code": code, "targets": len(targets), "matched": 0,
            "filled": 0, "errors": 0, "months": len(months),
        }

    # 一次抓完所有月份 listing
    listing_rows: list[dict] = []
    for roc_y, m in months:
        try:
            html = _fetch_listing(session, code, roc_y, m, typek)
            listing_rows.extend(parse_listing_rows(html))
        except Exception as e:
            print(f"  [{code}] listing {roc_y}/{m:02d} failed: {e}", file=sys.stderr)
        time.sleep(throttle)

    matched = 0
    filled = 0
    errors = 0
    now_iso = datetime.now().isoformat(timespec="seconds")

    for target in targets:
        ad, at, serial, subj = target
        hit = _match_row(target, listing_rows)
        if hit is None:
            # 對不到：可能 listing 沒拿到、subject 改字、或 MOPS 已下架
            conn.execute(
                """UPDATE announcements
                   SET content_error = ?, content_fetched_at = ?
                   WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                ("no_match_in_listing", now_iso, ad, code, serial),
            )
            errors += 1
            continue
        matched += 1
        # detail fetch
        try:
            ad_d = date.fromisoformat(ad)
            # TYPEK 必須用 listing onclick 帶的（pub/sii/otc/rotc），不能用 market 猜的 typek
            # — 否則公開發行公司會被當上市股送錯 TYPEK → MOPS 回「查無需求資料」(no_content_cell)。
            d_html = _fetch_detail(
                session, code, ad_d.year - 1911, ad_d.month,
                hit["seq_no"], hit["spoke_date"], hit["spoke_time"],
                hit.get("typek") or typek,
            )
            content = parse_detail_content(d_html)
            if content:
                # 順手寫 mops_seq_no + mops_spoke_time 給「直接 deep link 到 MOPS detail」用
                # （我們的 serial_number 是 listing API 的編號，跟 detail URL 的 seq_no 不一樣）
                conn.execute(
                    """UPDATE announcements
                       SET content = ?, content_fetched_at = ?, content_error = NULL,
                           mops_seq_no = ?, mops_spoke_time = ?
                       WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                    (
                        content, now_iso,
                        int(hit["seq_no"]), hit["spoke_time"],
                        ad, code, serial,
                    ),
                )
                filled += 1
            else:
                conn.execute(
                    """UPDATE announcements
                       SET content_error = ?, content_fetched_at = ?,
                           mops_seq_no = ?, mops_spoke_time = ?
                       WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                    (
                        "no_content_cell", now_iso,
                        int(hit["seq_no"]), hit["spoke_time"],
                        ad, code, serial,
                    ),
                )
                errors += 1
        except Exception as e:
            conn.execute(
                """UPDATE announcements
                   SET content_error = ?, content_fetched_at = ?
                   WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                (f"fetch_error: {e}"[:200], now_iso, ad, code, serial),
            )
            errors += 1
        conn.commit()
        time.sleep(throttle)

    return {
        "code": code, "targets": len(targets), "matched": matched,
        "filled": filled, "errors": errors,
    }


# ====== CLI ======

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--codes", help="逗號分隔 codes，取代預設全市場 scope")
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
    p.add_argument(
        "--throttle",
        type=float,
        default=DEFAULT_THROTTLE_SEC,
        help=f"每次 HTTP 之間 sleep 秒數，預設 {DEFAULT_THROTTLE_SEC}",
    )
    p.add_argument("--dry-run", action="store_true", help="只估算會抓多少篇")
    p.add_argument("--limit", type=int, help="最多處理 N 檔股票（debug 用）")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    run_id = run_log.start_run("update_announcement_content", source="mops")
    total_filled = 0
    try:
        conn = connect()
        try:
            codes = _get_scope(args, conn)
            if args.limit:
                codes = codes[: args.limit]
            skipped = count_skipped_unfetchable(conn, args.days)
            print(f"Scope: {len(codes)} 檔 / 回溯 {args.days} 天 / throttle {args.throttle}s")
            if skipped:
                print(f"  （跳過 {skipped} 筆結構性抓不到內文的列：DR 存託憑證 / 「公告期間」常設公告重發）")

            market_map = _get_market_map(conn, codes)
            session = requests.Session()

            stats = []
            for i, code in enumerate(codes, 1):
                typek = market_map.get(code, "sii")
                try:
                    s = process_code(
                        conn, session, code, typek,
                        days_back=args.days,
                        throttle=args.throttle,
                        dry_run=args.dry_run,
                    )
                except Exception as e:
                    print(f"  [{code}] FAILED: {e}", file=sys.stderr)
                    s = {"code": code, "targets": 0, "matched": 0, "filled": 0, "errors": 1}
                stats.append(s)
                if s["targets"]:
                    print(
                        f"  [{i}/{len(codes)}] {code} ({typek}): "
                        f"targets={s['targets']} matched={s['matched']} "
                        f"filled={s['filled']} errors={s['errors']}"
                    )

            total_targets = sum(s["targets"] for s in stats)
            total_matched = sum(s["matched"] for s in stats)
            total_filled = sum(s["filled"] for s in stats)
            total_errors = sum(s["errors"] for s in stats)
            print(
                f"\nSummary: targets={total_targets} matched={total_matched} "
                f"filled={total_filled} errors={total_errors}"
            )
        finally:
            conn.close()

        _failed = [s["code"] for s in stats if s["errors"] > 0]
        run_log.finish_run(
            run_id,
            # 2026-08：原本無條件 "success"。實測近 90 天有 127 次執行帶著失敗
            # 卻全是綠燈（累計 1,149 次抓取失敗）。多數是 no_match_in_listing
            # 這種合理的永久失敗，但仍該看得見 —— 內文抓不到，下游的 LLM 分析
            # 與 cross_stock_impacts 就整篇沒有。
            "success" if not _failed else "partial",
            returncode=0,
            error_msg=(None if not _failed
                       else f"{len(_failed)}/{len(codes)} codes had fetch errors"),
            rows_inserted=total_filled,
            codes_attempted=len(codes),
            codes_succeeded=sum(1 for s in stats if s["errors"] == 0 and s["filled"] > 0),
            failed_codes=_failed,
        )
        return 0
    except Exception as e:
        run_log.finish_run(
            run_id, "error",
            returncode=1,
            error_msg=str(e),
            rows_inserted=total_filled,
        )
        raise


if __name__ == "__main__":
    sys.exit(main())
