"""歷史股本序列 → `shares_history`。

`shares_outstanding` 只有最新一季，回測算「當時的市值」不能用它：實測 24 檔
抽樣中 **38% 的股本五年內變動超過 10%**（7792 +470%、2597 +130%、4123 +67%），
用現值回推會把這些公司當年的市值灌大、錯誤納入高市值 universe —— 等於拿未來
的增資決定過去的選股池。

Source 同 `shares_outstanding`：FinMind `taiwan_stock_balance_sheet` 的
`OrdinaryShare`（fallback `CapitalStock`），shares = value / par_value。
**一次呼叫可取回整段期間的所有季別**，所以成本是 1 call/檔。

Run:
    python -m etl.init.shares_history --start 2020-01-01
    python -m etl.init.shares_history --codes 2330,2317
    python -m etl.init.shares_history --skip-existing      # 續跑
"""
from __future__ import annotations

import sys
import time
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from etl import finmind_throttle, run_log
from etl.cli import parse_int_arg
from etl.db import connect

PAR_VALUE_DEFAULT = 10.0


def _arg(argv, name, default=None):
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return default


def main() -> int:
    argv = sys.argv
    start = _arg(argv, "--start", "2020-01-01")
    date.fromisoformat(start)
    codes_arg = _arg(argv, "--codes")
    limit = parse_int_arg(argv, "--limit", 0)
    skip_existing = "--skip-existing" in argv

    run_id = run_log.start_run("shares_history", source="finmind")
    conn = connect()
    if codes_arg:
        codes = [c.strip() for c in codes_arg.split(",") if c.strip()]
    else:
        # scope = price_daily 現有代號（回測 universe 就是這一份）
        codes = [r[0] for r in conn.execute(
            "SELECT DISTINCT code FROM price_daily ORDER BY code")]
    if skip_existing:
        have = {r[0] for r in conn.execute(
            "SELECT DISTINCT stock_id FROM shares_history")}
        codes = [c for c in codes if c not in have]
    if limit:
        codes = codes[:limit]

    print(f"{len(codes)} codes；start={start}")
    print("-" * 78)
    dl = finmind_throttle.make_loader()

    end = date.today().isoformat()
    total = ok = 0
    failed: list[str] = []
    t0 = time.time()
    try:
        for i, code in enumerate(codes, 1):
            try:
                df = finmind_throttle.fetch(
                    dl.taiwan_stock_balance_sheet, stock_id=code,
                    start_date=start, end_date=end)
            except Exception as exc:                               # noqa: BLE001
                failed.append(code)
                print(f"[{i}/{len(codes)}] {code:<7} ERROR {type(exc).__name__}: {exc}")
                continue
            if df is None or df.empty:
                ok += 1
                print(f"[{i}/{len(codes)}] {code:<7} 無資料")
                continue
            rows_by_q: dict[str, float] = {}
            for metric in ("OrdinaryShare", "CapitalStock"):
                sub = df[df["type"] == metric]
                for _, r in sub.iterrows():
                    q = str(r["date"])
                    # OrdinaryShare 優先；只有缺的季別才用 CapitalStock 補
                    if q not in rows_by_q and r["value"]:
                        rows_by_q[q] = float(r["value"])
            now = datetime.now().isoformat(timespec="seconds")
            payload = [
                (code, q, int(v / PAR_VALUE_DEFAULT), v, PAR_VALUE_DEFAULT, now)
                for q, v in rows_by_q.items() if v and v > 0
            ]
            if payload:
                conn.executemany(
                    "INSERT OR REPLACE INTO shares_history (stock_id, quarter_end, "
                    "shares, common_stock, par_value, updated_at) VALUES (?,?,?,?,?,?)",
                    payload)
                conn.commit()
                total += len(payload)
            ok += 1
            qs = sorted(rows_by_q)
            print(f"[{i}/{len(codes)}] {code:<7} {len(payload):>3} 季  "
                  f"{qs[0] if qs else '—'} ~ {qs[-1] if qs else '—'}")
            if i % 50 == 0:
                el = time.time() - t0
                print(f"    … {i}/{len(codes)} 已耗時 {el/60:.1f} 分"
                      f"（預估 {el/i*len(codes)/60:.1f} 分）")
    finally:
        conn.close()

    print("-" * 78)
    print(f"寫入 {total} 列；成功 {ok}、失敗 {len(failed)}")
    if failed:
        print("失敗：" + ",".join(failed))
    run_log.finish_run(
        run_id, "success" if not failed else "partial", rows_inserted=total,
        codes_attempted=len(codes), codes_succeeded=ok, failed_codes=failed, finmind_calls=finmind_throttle.session_calls(),
        finmind_waits=finmind_throttle.session_wait_sec())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
