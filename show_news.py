"""List MOPS 重大訊息, filtered by market cap.

Defaults to the most recent date in the announcements table and only shows
companies whose latest market_cap_snapshot is ≥ 100億 (1e10 TWD).

Usage:
  python show_news.py                      # today, ≥100億
  python show_news.py --date 2026-05-06    # specific date
  python show_news.py --min-cap 500        # ≥500億
  python show_news.py --code 2330          # specific stock
  python show_news.py --industry 半導體業
  python show_news.py --all                # no market_cap filter
"""
from __future__ import annotations

import sys
import textwrap

from etl.db import connect


def fmt_cap(n: int | float | None) -> str:
    if n is None:
        return "       -"
    if n >= 1e12:
        return f"{n / 1e12:>5.2f}兆"
    return f"{n / 1e8:>5.0f}億"


def get_arg(argv: list[str], name: str, default: str | None = None) -> str | None:
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return default


def main() -> int:
    argv = sys.argv
    date_arg = get_arg(argv, "--date")
    min_cap_arg = get_arg(argv, "--min-cap", "100")  # 億
    code_arg = get_arg(argv, "--code")
    industry_arg = get_arg(argv, "--industry")
    no_filter = "--all" in argv

    min_cap = 0 if no_filter else float(min_cap_arg) * 1e8

    conn = connect()
    if date_arg is None:
        row = conn.execute(
            "SELECT MAX(announce_date) FROM announcements"
        ).fetchone()
        date_arg = row[0]
        if date_arg is None:
            print("No announcements in DB. Run `python -m etl.update_announcements` first.")
            return 1

    where = ["a.announce_date = ?"]
    params: list = [date_arg]
    if code_arg:
        where.append("a.stock_id = ?")
        params.append(code_arg)
    if industry_arg:
        where.append("u.industry = ?")
        params.append(industry_arg)
    if not no_filter and not code_arg:
        where.append("m.market_cap >= ?")
        params.append(min_cap)

    sql = f"""
        SELECT a.announce_time, a.stock_id, a.company_name,
               u.industry, m.market_cap, a.subject
        FROM announcements a
        LEFT JOIN market_cap_snapshot m
          ON a.stock_id = m.stock_id
         AND m.snapshot_date = (SELECT MAX(snapshot_date) FROM market_cap_snapshot)
        LEFT JOIN stock_universe u USING (stock_id)
        WHERE {' AND '.join(where)}
        ORDER BY a.announce_time DESC, a.stock_id
    """
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    label = "全部" if no_filter else (
        f"代號={code_arg}" if code_arg else f"市值 ≥ {min_cap_arg}億"
    )
    if industry_arg:
        label += f"｜產業={industry_arg}"
    print(f"📢 {date_arg} 重大訊息  ({label})  共 {len(rows)} 則")
    print("=" * 100)
    if not rows:
        print("（查無資料）")
        return 0

    print(f"{'時間':<6}  {'代號':<6} {'簡稱':<10} {'產業':<8}  {'市值':<8}  主旨")
    print("-" * 100)
    for time_, code, name, industry, mcap, subject in rows:
        # Wrap long subjects across lines, indented under the subject column.
        prefix = f"{time_:<6}  {code:<6} {(name or ''):<10} {(industry or '-'):<8}  {fmt_cap(mcap):<8}  "
        wrapped = textwrap.wrap(subject, width=60) or [""]
        print(f"{prefix}{wrapped[0]}")
        for cont in wrapped[1:]:
            print(f"{' ' * len(prefix)}{cont}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
