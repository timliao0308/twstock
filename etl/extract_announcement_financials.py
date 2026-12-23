"""ETL: 從「季合併財報董事會通過」公告 content 抽結構化財報快照 (preview)。

設計動機:
  - MOPS 此類公告（每家 13 欄位）格式高度標準化，純 regex 即可抽（無 LLM cost）
  - 公告**比 FinMind 入庫早 0.5-3 天** → 給 stock_detail 提早 surface「📋 法定公告快照」
  - canonical financials 仍以 FinMind 的 financials_quarterly 為準；preview 只是先看數字

不打 LLM、純 regex、deterministic、idempotent。失敗直接寫 prelim_extract_error。

第二階段 derive_prelim_quarters（2026-10）：把公告的「累計至本期」換算成單季值寫進
`financials_prelim`，經 `financials_effective` view 讓評分在 FinMind 入庫前就用上新季。
實測 Q2 2026（483 檔）：董事會通過 → FinMind 入庫 中位數 1 天、36% 要 ≥3 天、尾巴
到兩週 —— 慢的是公司把完整財報傳上 MOPS 的時間，不是 FinMind（FinMind 在上傳當天
就入庫，所以改抓 MOPS XBRL 沒有用；重訊是唯一更早的來源）。
上線前對帳（重訊推算 vs FinMind，Q1+Q2 2026 各 ~250/~480 檔）：
  Revenue / OperatingIncome / PreTaxIncome / IncomeAfterTaxes / TotalAssets / Liabilities
  99–100% 一致；Equity（= 總資產 − 總負債）766/767；GrossProfit 98%（少數公司公告的
  「營業毛利」未扣未實現銷貨損益）；EPS Q1 100%、Q2 92%（累計 EPS 用加權平均股數，
  期中增減資時「累計 − 前季」≠ 單季 EPS，誤差多在 ±0.1 元）。
  公告的「歸屬於母公司業主之權益」**不要**對到 FinMind 的
  `EquityAttributableToOwnersOfParent` —— 後者不是母公司權益（台積電 7,066 億 vs 實際 6.43 兆），
  對帳 0% 一致。

待辦判定（2026-10 改）：認 **content 的 MOPS 標準格式**，不認 subject。
  原本用 subject LIKE '%合併財務報告%董事會%通過%' 之類的白名單，實測漏掉約一半：
  「董事會通過115年第二季財務報告」（沒寫合併）、「…合併財務報表」、「…個別財務報告」
  （無子公司的公司申報個別報告，如 5236 凌陽創新）、「…業經提報董事會」等 —— 標題是各家
  自由填寫，列舉不完。而內文是 MOPS 制式表單，「1月1日累計至本期止」這行每則都有。
  subject 只拿來**排除**兩種內文格式相同、但數字不是這家公司合併數的公告：
  - 「代子公司…公告」：數字是子公司的，卻掛在母公司代號下（3717 聯嘉 / 3712 森崴
    曾因此被子公司財報蓋掉）。
  - 只有「個體」的財報：母公司個體數字 ≠ 合併數（「個體及合併」並列的仍收）。

跳過已抽過 (prelim_extracted_at NOT NULL) 的列。

Run:
  python -m etl.extract_announcement_financials                 # 預設：全市場所有尚未抽過的列
  python -m etl.extract_announcement_financials --days 7
  python -m etl.extract_announcement_financials --codes 2330
  python -m etl.extract_announcement_financials --dry-run       # 不寫 DB，只 print
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date, datetime, timedelta

from etl import run_log
from etl.db import connect

# MOPS 季報董事會通過公告 regex（仟元單位的數字 + EPS / 日期）
# 數字格式：1,134,103,440 或 -1,234 或 0
NUM_RE = r"([\-\(\)\d,]+)"   # 加 ()：會計慣例括號表負數 e.g. (67,659) = -67659
DATE_RE = r"(\d{2,3}/\d{1,2}/\d{1,2})"   # ROC 民國年 e.g. 115/03/31

# 抽完後 _parse_int / _parse_eps 過濾掉「(損失)」「(損)」標記、千分號
# 各 pattern 用 \s* 兼容「:」與 value 之間的換行 / 空白
# DOTALL 確保 [^:]* 也跨行
_F = re.DOTALL
PATTERNS: dict[str, re.Pattern] = {
    # 起訖分隔符可能是 ~ 或 -（部分公司用 -）
    "period_end": re.compile(rf"起訖日期[^:]*:\s*{DATE_RE}\s*[~\-]\s*{DATE_RE}", _F),
    # 工業「營業收入」/ 金融「淨收益」/ 貿易「收入」(無前綴)
    "revenue": re.compile(rf"累計至本期止(?:營業收入|淨收益|收入)[^:]*:\s*{NUM_RE}", _F),
    "gross_profit": re.compile(rf"累計至本期止營業毛利[^:]*:\s*{NUM_RE}", _F),
    "op_income": re.compile(rf"累計至本期止營業利益[^:]*:\s*{NUM_RE}", _F),
    "pretax_income": re.compile(rf"累計至本期止稅前淨利[^:]*:\s*{NUM_RE}", _F),
    "net_income": re.compile(rf"累計至本期止本期淨利[^:]*:\s*{NUM_RE}", _F),
    "parent_net_income": re.compile(rf"累計至本期止歸屬於母公司業主淨利[^:]*:\s*{NUM_RE}", _F),
    "eps": re.compile(rf"累計至本期止基本每股盈餘[^:]*:\s*([\-\d.,]+)", _F),
    "total_assets": re.compile(rf"期末總資產[^:]*:\s*{NUM_RE}", _F),
    "total_liabilities": re.compile(rf"期末總負債[^:]*:\s*{NUM_RE}", _F),
    "parent_equity": re.compile(rf"期末歸屬於母公司業主之權益[^:]*:\s*{NUM_RE}", _F),
}

# 待辦 / 推算共用的公告篩選（理由見模組 docstring「待辦判定」）。
# derive 也套同一條：它是全量重建，這樣既有被誤抽的列不必另外清。
FINANCIALS_ANN_SQL = (
    "content LIKE '%累計至本期止%'"
    " AND subject NOT LIKE '%代%子公司%'"
    " AND NOT (subject LIKE '%個體%' AND subject NOT LIKE '%合併%')"
)


def _parse_num(s: str) -> float | None:
    """'1,134,103,440' / '-1,234' / '0' / '(67,659)'(會計負數) → float；無效回 None。"""
    if not s:
        return None
    cleaned = s.replace(",", "").strip()
    if cleaned in ("", "-", "—"):
        return None
    # 會計慣例：括號 = 負數，e.g. (67659) → -67659
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    try:
        return float(cleaned)
    except ValueError:
        return None


def _roc_to_iso(roc: str) -> str | None:
    """'115/03/31' → '2026-03-31'；'114/12/31' → '2025-12-31'。無效回 None。"""
    try:
        y, m, d = roc.split("/")
        return f"{int(y) + 1911:04d}-{int(m):02d}-{int(d):02d}"
    except (ValueError, AttributeError):
        return None


def extract_financials(content: str) -> dict[str, float | str | None]:
    """Pure function：從 announcement content 抽 13 欄位。

    回傳 dict（缺項為 None）；caller 用 dict.get() 安全 access。
    """
    if not content:
        return {}
    out: dict[str, float | str | None] = {}
    for key, pat in PATTERNS.items():
        m = pat.search(content)
        if not m:
            out[key] = None
            continue
        if key == "period_end":
            # 取後半段 (起 ~ 訖) 的訖
            out[key] = _roc_to_iso(m.group(2))
        else:
            out[key] = _parse_num(m.group(1))
    return out


def _list_targets(conn, args) -> list[tuple]:
    # 待辦 = 「有內文、還沒抽過」，預設不設日期下限：純 regex 成本可忽略，而日期視窗
    # 會讓晚到的列永遠輪不到 —— backfill_announcements 補回的舊公告就是這樣漏掉的
    # （2026-09-07 回補的 473 筆 8 月季報公告，因排程是 --days 7 而從未被抽）。
    where = ["content IS NOT NULL", "prelim_extracted_at IS NULL"]
    params: list = []
    if args.days is not None:
        where.append("announce_date >= ?")
        params.append((date.today() - timedelta(days=args.days)).isoformat())
    where.append("(" + FINANCIALS_ANN_SQL + ")")
    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        qm = ",".join("?" * len(codes))
        where.append(f"stock_id IN ({qm})")
        params.extend(codes)
    sql = (
        "SELECT announce_date, stock_id, serial_number, subject, content "
        "FROM announcements WHERE " + " AND ".join(where) +
        " ORDER BY announce_date DESC, announce_time DESC"
    )
    return conn.execute(sql, params).fetchall()


# 公告欄位 → financials_quarterly 的 metric 名稱。對帳結論見模組 docstring。
_FLOW_METRICS = [
    ("prelim_revenue", "Revenue"),
    ("prelim_gross_profit", "GrossProfit"),
    ("prelim_op_income", "OperatingIncome"),
    ("prelim_pretax_income", "PreTaxIncome"),
    ("prelim_net_income", "IncomeAfterTaxes"),
    ("prelim_eps", "EPS"),
]
_STOCK_METRICS = [
    ("prelim_total_assets", "TotalAssets"),
    ("prelim_total_liabilities", "Liabilities"),
]
# FinMind 金融股的稅後淨利叫 IncomeAfterTax（單數），services 端同樣當 fallback
_FINMIND_ALIASES = {"IncomeAfterTaxes": ("IncomeAfterTaxes", "IncomeAfterTax")}
_PERIOD_START_RE = re.compile(rf"起訖日期[^:]*:\s*{DATE_RE}", _F)


def _quarters_covered(start: str, end: str) -> list[str] | None:
    """'2026-01-01','2026-06-30' → ['2026-03-31','2026-06-30']。

    起日必須是季初、迄日必須是季末，否則回 None（非曆年制也適用，只要對齊季）。
    """
    sy, sm, sd = map(int, start.split("-"))
    ey, em, ed = map(int, end.split("-"))
    if sd != 1 or sm not in (1, 4, 7, 10) or em not in (3, 6, 9, 12):
        return None
    out: list[str] = []
    y, m = sy, sm + 2
    while (y, m) <= (ey, em):
        last = {3: 31, 6: 30, 9: 30, 12: 31}[m]
        out.append(f"{y:04d}-{m:02d}-{last:02d}")
        m += 3
        if m > 12:
            y, m = y + 1, m - 12
    if not out or out[-1] != end or len(out) > 4:
        return None
    return out


def _prev_quarter(q: str) -> str:
    y, m = int(q[:4]), int(q[5:7])
    m -= 3
    if m <= 0:
        y, m = y - 1, m + 12
    return f"{y:04d}-{m:02d}-{ {3: 31, 6: 30, 9: 30, 12: 31}[m]:02d}"


def derive_prelim_quarters(conn) -> tuple[int, int]:
    """全量重建 `financials_prelim`。回傳 (寫入列數, 涵蓋 (code, 季) 數)。

    規則：
    * 同一 (code, 季) 有多則公告（更正重發）時取最晚那則。
    * 流量科目：單季 = 公告累計 − 同期間內前幾季的單季值（FinMind 優先，其次本表
      先前推出的值）；缺任何一季就不推那個科目。
    * **序列連續性**：只在該公司「上一季」本來就有這個 metric 時才寫 —— 例如銀行
      在 FinMind 沒有 Revenue 序列，公告的「淨收益」就不該憑空長出一季 Revenue。
    * 資產負債表科目直接取期末值；Equity = 總資產 − 總負債（公告只給母公司權益，
      而 FinMind 的 Equity 是含非控制權益的總額）。
    * 單位：金額 千元 → 元（× 1000）；EPS 原樣（元）。
    純計算、無外部呼叫，幾千則公告秒級完成，所以每次都全量重建，不做增量。
    """
    cols = [c for c, _ in _FLOW_METRICS + _STOCK_METRICS]
    ann_rows = conn.execute(
        f"""SELECT stock_id, prelim_period_end, announce_date, serial_number, content,
                   {', '.join(cols)}
            FROM announcements
            WHERE prelim_extract_error IS NULL AND prelim_period_end IS NOT NULL
              AND prelim_revenue IS NOT NULL AND content IS NOT NULL
              AND ({FINANCIALS_ANN_SQL})
            ORDER BY stock_id, prelim_period_end, announce_date, announce_time, serial_number"""
    ).fetchall()
    latest: dict[tuple[str, str], tuple] = {}
    for r in ann_rows:
        latest[(r[0], r[1])] = r  # ORDER BY 保證最後寫入的是最晚那則

    codes = sorted({c for c, _ in latest})
    fm: dict[tuple[str, str], dict[str, float]] = {}
    want = sorted({m for _, m in _FLOW_METRICS + _STOCK_METRICS} | {"Equity", "IncomeAfterTax"})
    for i in range(0, len(codes), 500):
        chunk = codes[i:i + 500]
        for code, q, m, v in conn.execute(
            f"""SELECT code, quarter_end, metric, value FROM financials_quarterly
                WHERE code IN ({','.join('?' * len(chunk))})
                  AND metric IN ({','.join('?' * len(want))})""",
            (*chunk, *want),
        ):
            fm.setdefault((code, q), {})[m] = v

    derived: dict[tuple[str, str], dict[str, float]] = {}

    def _get(code: str, q: str, metric: str) -> float | None:
        bag = fm.get((code, q), {})
        for alias in _FINMIND_ALIASES.get(metric, (metric,)):
            if bag.get(alias) is not None:
                return bag[alias]
        return derived.get((code, q), {}).get(metric)

    out_rows: list[tuple] = []
    now_iso = datetime.now().isoformat(timespec="seconds")
    for (code, q_end), r in sorted(latest.items()):
        _, _, ann_date, serial, content = r[:5]
        vals = dict(zip(cols, r[5:]))
        m = _PERIOD_START_RE.search(content)
        start = _roc_to_iso(m.group(1)) if m else None
        quarters = _quarters_covered(start, q_end) if start else None
        if not quarters:
            continue
        prev_q = _prev_quarter(q_end)
        bag: dict[str, float] = {}
        for col, metric in _FLOW_METRICS:
            ytd = vals[col]
            if ytd is None or _get(code, prev_q, metric) is None:
                continue
            priors = [_get(code, pq, metric) for pq in quarters[:-1]]
            if any(p is None for p in priors):
                continue
            ytd_units = ytd if metric == "EPS" else ytd * 1000
            single = ytd_units - sum(priors)
            bag[metric] = round(single, 2) if metric == "EPS" else single
        for col, metric in _STOCK_METRICS:
            if vals[col] is not None and _get(code, prev_q, metric) is not None:
                bag[metric] = vals[col] * 1000
        if ("TotalAssets" in bag and "Liabilities" in bag
                and _get(code, prev_q, "Equity") is not None):
            bag["Equity"] = bag["TotalAssets"] - bag["Liabilities"]
        if not bag:
            continue
        derived[(code, q_end)] = bag
        out_rows.extend(
            (code, q_end, metric, v, ann_date, serial, now_iso) for metric, v in bag.items()
        )

    with conn:  # 單一 transaction：讀者永遠看到完整的舊版或完整的新版
        conn.execute("DELETE FROM financials_prelim")
        conn.executemany(
            """INSERT INTO financials_prelim
               (code, quarter_end, metric, value, announce_date, serial_number, derived_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            out_rows,
        )
    return len(out_rows), len(derived)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--codes", help="逗號分隔 codes 限定 scope")
    p.add_argument("--days", type=int, default=None,
                   help="只看最近 N 天的公告（預設不限：所有尚未抽過的列）")
    p.add_argument("--dry-run", action="store_true", help="不寫 DB 只 print")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    run_id = run_log.start_run("extract_announcement_financials", source="mops")
    inserted = 0
    errors = 0
    try:
        conn = connect()
        try:
            targets = _list_targets(conn, args)
            print(f"Target announcements: {len(targets)} 篇 (季報通過公告，content 已抓但未 extract)")
            now_iso = datetime.now().isoformat(timespec="seconds")
            for i, (ad, sid, serial, subj, content) in enumerate(targets, 1):
                extracted = extract_financials(content)
                period_end = extracted.get("period_end")
                if not period_end or extracted.get("revenue") is None:
                    err = "no_period_end" if not period_end else "no_revenue_field"
                    if args.dry_run:
                        print(f"  [{i}/{len(targets)}] {ad} {sid}#{serial} ERROR: {err} | {subj[:40]}")
                    else:
                        conn.execute(
                            """UPDATE announcements
                               SET prelim_extract_error = ?, prelim_extracted_at = ?
                               WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                            (err, now_iso, ad, sid, serial),
                        )
                        conn.commit()
                    errors += 1
                    continue

                if args.dry_run:
                    rev_b = (extracted["revenue"] or 0) / 1e6  # 千元 → 十億
                    eps = extracted.get("eps")
                    print(f"  [{i}/{len(targets)}] {ad} {sid}#{serial} period={period_end} "
                          f"rev={rev_b:.1f}B eps={eps}")
                else:
                    conn.execute(
                        """UPDATE announcements SET
                             prelim_period_end = ?,
                             prelim_revenue = ?,
                             prelim_gross_profit = ?,
                             prelim_op_income = ?,
                             prelim_pretax_income = ?,
                             prelim_net_income = ?,
                             prelim_parent_net_income = ?,
                             prelim_eps = ?,
                             prelim_total_assets = ?,
                             prelim_total_liabilities = ?,
                             prelim_parent_equity = ?,
                             prelim_extracted_at = ?,
                             prelim_extract_error = NULL
                           WHERE announce_date = ? AND stock_id = ? AND serial_number = ?""",
                        (
                            extracted["period_end"],
                            extracted.get("revenue"),
                            extracted.get("gross_profit"),
                            extracted.get("op_income"),
                            extracted.get("pretax_income"),
                            extracted.get("net_income"),
                            extracted.get("parent_net_income"),
                            extracted.get("eps"),
                            extracted.get("total_assets"),
                            extracted.get("total_liabilities"),
                            extracted.get("parent_equity"),
                            now_iso, ad, sid, serial,
                        ),
                    )
                    conn.commit()
                    inserted += 1

            print(f"\nSummary: extracted={inserted}  errors={errors}  total_targets={len(targets)}")
            # 每次都重建（即使今天沒有新公告）：前一季 FinMind 晚到時，原本推不出來
            # 的單季值這時才推得出來。
            if not args.dry_run:
                n_rows, n_q = derive_prelim_quarters(conn)
                print(f"financials_prelim rebuilt: {n_rows} rows / {n_q} (code, quarter)")
        finally:
            conn.close()
        run_log.finish_run(
            run_id,
            # 2026-08：原本無條件 "success"，errors 只印在 stdout（不進 DB）
            "success" if not errors else "partial",
            returncode=0,
            error_msg=(None if not errors
                       else f"{errors}/{len(targets)} announcements failed extract"),
            rows_inserted=inserted,
            codes_attempted=len(targets), codes_succeeded=inserted,
        )
        return 0
    except Exception as e:
        run_log.finish_run(run_id, "error", returncode=1, error_msg=str(e), rows_inserted=inserted)
        raise


if __name__ == "__main__":
    sys.exit(main())
