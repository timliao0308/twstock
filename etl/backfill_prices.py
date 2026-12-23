"""歷史價格補抓（FinMind）→ `price_daily`。

**為什麼不用 `update_prices --backfill-gap`（twstock）**：twstock 是逐月請求，
補 40 個月要 40 次 HTTP，而且 `twstock.Stock()` 建構時還會多打一次。實測 781 檔
跑起來 TWSE 立刻擋流量（56/58 檔回 HTML 而非 JSON）；放慢到 TWSE 能接受的
~3 秒/請求要跑 27 小時。FinMind 的 `taiwan_stock_daily` **一次呼叫就能取回整段
日期區間**（2330 抓 2020-11~2024-04 共 849 筆只花 0.7 秒），781 檔就是 781 次
呼叫，用既有的 `finmind_throttle`（400/hr）約 2 小時完成。

已驗證兩個來源的 OHLCV **完全一致**（含 volume 單位皆為股數），可安全混用：
FinMind 的 `max`/`min`/`Trading_Volume` 對應 `high`/`low`/`volume`。

動機見 `docs/BACKTEST.md`：`price_daily` 原本起於 2024-04，而技術面評分需要
252 個交易日歷史 → 2025-04 前的技術分全是壞的，導致回測前 35% 樣本不可用。

Run:
    python -m etl.backfill_prices --start 2020-11-01              # 全部 price_daily 代號
    python -m etl.backfill_prices --start 2020-11-01 --codes 2330,2317
    python -m etl.backfill_prices --start 2020-11-01 --retry-failed
    python -m etl.backfill_prices --recent            # 補「近期缺口」而非歷史

`--recent`（2026-08）：反過來補**最新側**的缺口。動機是 TWSE 開始對 twstock
速率封鎖後，`update_prices` 每日只抓得到 1/3 的檔（8/18 起 679 檔剩 ~240），
價格停在一週前。FinMind 一次呼叫取回整段區間、且不吃 TWSE 的流量限制，用來
把落後的檔補回來遠比等 TWSE 解封實際。scope = `MAX(date) < 最近交易日` 的代號，
各自從自己的 `MAX(date)` 抓到今天；`INSERT OR IGNORE` 保證冪等。
"""
from __future__ import annotations

import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from etl import finmind_throttle, run_log
from etl.cli import parse_int_arg
from etl.db import connect


def _arg(argv: list[str], name: str, default=None):
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return default


def _loader():
    # 走共用 token pool（2026-09）：多帳號時 quota 自動輪替，這支逐檔抓價最吃額度。
    return finmind_throttle.make_loader()


def main() -> int:
    argv = sys.argv
    start = _arg(argv, "--start", "2020-11-01")
    date.fromisoformat(start)
    codes_arg = _arg(argv, "--codes")
    limit = parse_int_arg(argv, "--limit", 0)
    recent = "--recent" in argv

    run_id = run_log.start_run("price_backfill", source="finmind")
    conn = connect()

    if codes_arg:
        codes = [c.strip() for c in codes_arg.split(",") if c.strip()]
    else:
        codes = [r[0] for r in conn.execute(
            "SELECT DISTINCT code FROM price_daily ORDER BY code")]

    if recent:
        # 近期缺口模式：target = 系統最近交易日（price_daily 的 MAX，跟其他 ETL
        # 的 pre-scan 同一個判準）。每檔從自己的 MAX(date) 抓到今天。
        target = conn.execute("SELECT MAX(date) FROM price_daily").fetchone()[0]
        latest = dict(conn.execute(
            "SELECT code, MAX(date) FROM price_daily GROUP BY code"))
        todo = [(c, latest.get(c)) for c in codes
                if latest.get(c) is None or latest[c] < target]
        skipped = len(codes) - len(todo)
    else:
        # pre-scan：只挑「現有最早日期還晚於 target」的代碼。用「月」granularity 比對
        # ——補完後 earliest 通常是該月第一個交易日，用日比會永遠判定成沒補完。
        earliest = dict(conn.execute(
            "SELECT code, MIN(date) FROM price_daily GROUP BY code"))
        todo = []
        for c in codes:
            e = earliest.get(c)
            if e is None or e[:7] > start[:7]:
                todo.append((c, e))
        skipped = len(codes) - len(todo)
    if limit:
        todo = todo[:limit]

    print(f"scope {len(codes)} codes；需補 {len(todo)}，已達標跳過 {skipped}")
    print(f"mode = {'recent（補最新側缺口）' if recent else 'history（補最早日之前）'}"
          f"；target start = {start}")
    print("-" * 78)
    if not todo:
        run_log.finish_run(run_id, "success", codes_skipped=skipped)
        conn.close()
        return 0

    dl = _loader()
    total = 0
    failed: list[str] = []
    ok = 0
    t0 = time.time()
    try:
        for i, (code, e) in enumerate(todo, 1):
            if recent:
                # 從該檔自己的最新日抓到今天（含當天重抓，INSERT OR IGNORE 去重）
                s_date = e or start
                end = date.today().isoformat()
            else:
                # 抓到現有最早日為止（含當天，INSERT OR IGNORE 處理重複）
                s_date = start
                end = e or date.today().isoformat()
            try:
                df = finmind_throttle.fetch(
                    dl.taiwan_stock_daily, stock_id=code,
                    start_date=s_date, end_date=end)
            except Exception as exc:                                # noqa: BLE001
                failed.append(code)
                print(f"[{i}/{len(todo)}] {code:<7} ERROR: {type(exc).__name__}: {exc}")
                continue
            if df is None or df.empty:
                ok += 1
                print(f"[{i}/{len(todo)}] {code:<7} "
                      + ("無新資料（可能停牌/下市）" if recent
                         else f"無更早資料（可能 {e} 就是上市日）"))
                continue
            rows = [
                (code, r["date"], r["open"], r["max"], r["min"], r["close"],
                 int(r["Trading_Volume"]))
                for _, r in df.iterrows()
                if r["close"] is not None and r["close"] > 0
            ]
            cur = conn.executemany(
                "INSERT OR IGNORE INTO price_daily "
                "(code, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
                rows)
            conn.commit()
            total += cur.rowcount
            ok += 1
            print(f"[{i}/{len(todo)}] {code:<7} +{cur.rowcount:>5} rows  "
                  f"{df['date'].min()} ~ {df['date'].max()}")
            if i % 50 == 0:
                el = time.time() - t0
                print(f"    … {i}/{len(todo)}  已耗時 {el/60:.1f} 分"
                      f"（預估總計 {el/i*len(todo)/60:.1f} 分）"
                      f"  FinMind calls={finmind_throttle.session_calls()}")
    finally:
        conn.close()

    print("-" * 78)
    print(f"新增 {total} 列；成功 {ok}、失敗 {len(failed)}、跳過 {skipped}")
    if failed:
        print(f"失敗代號：{','.join(failed)}")
    run_log.finish_run(
        run_id, "success" if not failed else "partial",
        rows_inserted=total, codes_attempted=len(todo), codes_succeeded=ok,
        codes_skipped=skipped, failed_codes=failed,
        finmind_calls=finmind_throttle.session_calls(),
        finmind_waits=finmind_throttle.session_wait_sec())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
